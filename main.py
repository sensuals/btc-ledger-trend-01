"""BTC Ledger bot: dip-buy basket with take-profit cycles and drawdown brakes.

Protocol agent-fun/btc-ledger/v1: one JSON candle line in (ETH, SOL, RAY quoted
in BTC, 15-minute candles), exactly one JSON decision line out per candle, read
until EOF then exit. Deterministic, standard library only, no network.

Strategy in one paragraph: the score is final BTC times (1 - worst drawdown),
so the bot buys weakness in size, banks bounces, and defends the equity curve.
It keeps an exact integer replica of its own ledger (BTC balance, quantities,
pending fills at the next open, equity marked at the latest closes, peak
equity) so its brakes measure the same curve the scorer measures. Per asset it
tracks closes, SMA96/SMA24, dip depth versus SMA96, and momentum. A main entry
buys a depth-sized tranche (25-36% of equity) when price dips at least 1.2%
below SMA96 with a fast 24-candle dip, a bounce, and a long-mean regime check;
a shallower 1.05% dip buys a 25% probe that takes profit at +1.2%. A second
20% tranche follows when the dip deepens past 2% (latched over 3 steps). A
trend sweep buys 35% of an asset that never dipped once 48-step momentum
passes +2% above SMA96. Positions take profit at +3% when momentum fades,
exit on a 5% trailing stop, on an episode drawdown brake of 2.5% from the
equity peak since entry, or on a global 3.5% drawdown catastrophe stop, then
wait out a cooldown with a stricter re-entry dip. Total first-tranche exposure
is capped at 59% of equity so second tranches always have room. A late-window
guard buys 20% of ETH if no trade has filled by step 240, so the entry always
meets the one-filled-trade bar.
"""

import json
import sys

STEP_MS = 900_000
QTY_PER_UNIT = 10**12
START_PBTC = 10**12
UNIVERSE = ("ETH", "SOL", "RAY")

DIP = 0.012
DIP2 = 0.02
LATCH = 3
MEAN_N = 96
SIZE_BASE = 25
SIZE_SCALE = 900
SIZE_LO = 25
SIZE_HI = 36
FIRST_CAP = 59
SECOND_CAP = 100
SECOND_PCT = 20
TREND_CAP = 100
TREND_SIZE = 35
TREND_STEP = 64
TREND_MOM = 0.02
DEPTH24_MIN = 0.006
REGIME_MULT = 0.985
TP_GAIN = 0.03
TP_FADE = 0.005
TP_SMA_MARGIN = 1.002
COOLDOWN_TP = 8
REGIME_MULT_TP = 0.975
TP_STEP_MAX = 240
ENTRY_STEP_MAX = 272
TP_TREND_BLOCK = 200
TRAIL = 0.05
BRAKE_EP = 0.025
BRAKE_GLOBAL = 0.035
COOLDOWN = 32
REENTRY_MULT = 1.4
MIN_HIST = 32
PROBE_DIP = 0.0105
PROBE_SIZE = 25
PROBE_TP = 0.012
GUARD_STEP = 240
GUARD_ASSET = "ETH"
GUARD_PCT = 20

HOLD = {"action": "hold"}


def after_fee(x):
    return x * 9970 // 10000


def value(qty, price):
    return qty * price // QTY_PER_UNIT


def sma(vals, n):
    if not vals:
        return None
    w = vals[-n:]
    return sum(w) / len(w)


class Asset:
    __slots__ = ("closes", "depth_hist", "latest_close", "qty", "pending",
                 "pos_peak", "entry_px", "stage", "entries", "exited",
                 "tp_done", "probe", "cool_until")

    def __init__(self):
        self.closes = []
        self.depth_hist = []
        self.latest_close = None
        self.qty = 0
        self.pending = None  # (side, amount, decided_t)
        self.pos_peak = 0.0
        self.entry_px = 0.0
        self.stage = 0
        self.entries = 0
        self.exited = False
        self.tp_done = False
        self.probe = False
        self.cool_until = -1

    def mom(self, lookback):
        c = self.closes
        if len(c) <= lookback:
            return c[-1] / c[0] - 1.0 if len(c) >= 2 else -1.0
        return c[-1] / c[-lookback - 1] - 1.0

    def regime_ok(self, mult):
        window = self.closes[-192:]
        m = sum(window) / len(window)
        return self.closes[-1] > m * mult


class Bot:
    def __init__(self):
        self.assets = {name: Asset() for name in UNIVERSE}
        self.btc = START_PBTC
        self.first_t = None
        self.peak_equity = START_PBTC
        self.ep_peak = None
        self.filled_trades = 0
        self.guard_done = False

    def equity(self):
        e = self.btc
        for a in self.assets.values():
            if a.qty > 0 and a.latest_close is not None:
                e += value(a.qty, a.latest_close)
        return e

    def _apply_fill(self, a, t, open_price):
        p = a.pending
        a.pending = None
        if p is None:
            return
        side, amount, decided_t = p
        if t != decided_t + STEP_MS:
            return
        if side == "buy":
            qty = after_fee(amount) * QTY_PER_UNIT // open_price
            if qty == 0:
                return
            self.btc -= amount
            a.qty += qty
            self.filled_trades += 1
        else:
            self.btc += after_fee(value(amount, open_price))
            a.qty -= amount
            self.filled_trades += 1

    def _waiting_buy_spend(self):
        return sum(a.pending[1] for a in self.assets.values()
                   if a.pending is not None and a.pending[0] == "buy")

    def _invested_pct(self, equity):
        if equity <= 0:
            return 100
        return (equity - self.btc + self._waiting_buy_spend()) * 100 // equity

    def _buy_pct(self, equity, want_pct, cap):
        avail_pct = (self.btc - self._waiting_buy_spend()) * 100 // equity if equity > 0 else 0
        room = cap - self._invested_pct(equity)
        pct = min(want_pct, avail_pct, room)
        return pct if pct >= 20 else 0

    def _do_buy(self, a, equity, pct, t):
        spend = equity * pct // 100
        if spend <= 0 or spend > self.btc - self._waiting_buy_spend():
            return HOLD
        a.pending = ("buy", spend, t)
        return {"action": "buy", "pct": pct}

    def _do_sell_all(self, a, equity, t):
        qty = equity * QTY_PER_UNIT // a.latest_close
        qty = min(qty, a.qty)
        if qty <= 0:
            return HOLD
        a.pending = ("sell", qty, t)
        return {"action": "sell", "pct": 100}

    def _exit(self, a, equity, t, step, tp):
        a.cool_until = step + (COOLDOWN_TP if tp else COOLDOWN)
        a.pos_peak = 0.0
        a.entry_px = 0.0
        a.stage = 0
        a.probe = False
        if tp:
            a.tp_done = True
        else:
            a.exited = True
        if not any(z.qty > 0 for z in self.assets.values() if z is not a):
            self.ep_peak = None
        return self._do_sell_all(a, equity, t)

    @staticmethod
    def _size(depth):
        pct = int(round(SIZE_BASE + depth * SIZE_SCALE))
        return max(SIZE_LO, min(SIZE_HI, pct))

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        name, t = c.get("asset"), c.get("t")
        o_s, c_s = c.get("open"), c.get("close")
        if name not in self.assets or type(t) is not int:
            return HOLD
        if not (isinstance(o_s, str) and o_s.isascii() and o_s.isdigit()
                and isinstance(c_s, str) and c_s.isascii() and c_s.isdigit()):
            return HOLD
        if len(o_s) > 20 or len(c_s) > 20:
            return HOLD
        open_price, close_price = int(o_s), int(c_s)
        if open_price <= 0 or close_price <= 0:
            return HOLD

        if self.first_t is None:
            self.first_t = t
        step = (t - self.first_t) // STEP_MS

        a = self.assets[name]
        self._apply_fill(a, t, open_price)
        a.latest_close = close_price
        a.closes.append(float(close_price))
        closes = a.closes

        equity = self.equity()
        if equity > self.peak_equity:
            self.peak_equity = equity
        if self.ep_peak is not None and equity > self.ep_peak:
            self.ep_peak = equity
        ep_dd = 1.0 - equity / self.ep_peak if self.ep_peak else 0.0
        global_dd = 1.0 - equity / self.peak_equity if self.peak_equity > 0 else 0.0

        s = sma(closes, MEAN_N) if len(closes) >= 2 else None
        s24 = sma(closes, 24) if len(closes) >= 2 else None
        depth = 1.0 - closes[-1] / s if s else 0.0
        depth24 = 1.0 - closes[-1] / s24 if s24 else 0.0
        a.depth_hist.append(depth)

        if a.qty > 0:
            a.pos_peak = max(a.pos_peak, closes[-1])
            if a.entry_px == 0.0:
                a.entry_px = closes[-1]

        # Exits.
        if a.qty > 0 and a.pending is None:
            if ep_dd > BRAKE_EP or global_dd > BRAKE_GLOBAL:
                return self._exit(a, equity, t, step, tp=False)
            if a.pos_peak > 0 and closes[-1] < a.pos_peak * (1.0 - TRAIL):
                return self._exit(a, equity, t, step, tp=False)
            gain = closes[-1] / a.entry_px - 1.0 if a.entry_px else 0.0
            if a.probe and step <= TP_STEP_MAX and s is not None and gain >= PROBE_TP and closes[-1] > s:
                return self._exit(a, equity, t, step, tp=True)
            if (step <= TP_STEP_MAX and s is not None and gain >= TP_GAIN
                    and closes[-1] > s * TP_SMA_MARGIN and a.mom(12) < TP_FADE):
                return self._exit(a, equity, t, step, tp=True)

        # Entries.
        if (step <= ENTRY_STEP_MAX and step > a.cool_until and len(closes) >= MIN_HIST
                and a.pending is None and a.entries < 5 and s is not None):
            bounce_ok = closes[-1] >= closes[-2] or a.mom(12) > -0.01
            dip_thr = DIP * (REENTRY_MULT if a.exited else 1.0)
            mult = REGIME_MULT_TP if a.tp_done else REGIME_MULT
            if (bounce_ok and a.stage == 0 and depth > dip_thr
                    and depth24 > DEPTH24_MIN and a.regime_ok(mult)):
                pct = self._buy_pct(equity, self._size(depth), FIRST_CAP)
                if pct:
                    a.stage = 1
                    a.entries += 1
                    a.pos_peak = closes[-1]
                    a.entry_px = closes[-1]
                    if self.ep_peak is None:
                        self.ep_peak = equity
                    return self._do_buy(a, equity, pct, t)
            if (bounce_ok and a.stage == 0 and depth > PROBE_DIP
                    and depth24 > 0.005 and a.regime_ok(mult)):
                pct = self._buy_pct(equity, PROBE_SIZE, FIRST_CAP)
                if pct:
                    a.stage = 1
                    a.entries += 1
                    a.probe = True
                    a.pos_peak = closes[-1]
                    a.entry_px = closes[-1]
                    if self.ep_peak is None:
                        self.ep_peak = equity
                    return self._do_buy(a, equity, pct, t)
            latched = max(a.depth_hist[-LATCH:]) if a.depth_hist else 0.0
            if bounce_ok and a.stage == 1 and latched > DIP2:
                pct = self._buy_pct(equity, SECOND_PCT, SECOND_CAP)
                if pct:
                    a.stage = 2
                    a.entries += 1
                    a.probe = False
                    return self._do_buy(a, equity, pct, t)
            tm = TREND_MOM * (1.5 if a.exited else 1.0)
            trend_blocked = a.tp_done and step < TP_TREND_BLOCK
            if (not trend_blocked and a.stage == 0 and step >= TREND_STEP
                    and closes[-1] > s * 1.01 and a.mom(48) > tm and a.regime_ok(mult)):
                pct = self._buy_pct(equity, TREND_SIZE, TREND_CAP)
                if pct:
                    a.stage = 1
                    a.entries += 1
                    a.pos_peak = closes[-1]
                    a.entry_px = closes[-1]
                    if self.ep_peak is None:
                        self.ep_peak = equity
                    return self._do_buy(a, equity, pct, t)

        # Eligibility guard: at least one filled trade must exist.
        if (step >= GUARD_STEP and self.filled_trades == 0 and not self.guard_done
                and name == GUARD_ASSET and a.pending is None):
            self.guard_done = True
            return self._do_buy(a, equity, GUARD_PCT, t)

        return HOLD


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
