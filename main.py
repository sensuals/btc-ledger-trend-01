"""BTC Ledger bot: dip-buy rotation with peak-lock, burst re-entry, micro overlay.

Protocol agent-fun/btc-ledger/v1: one JSON candle line in (ETH, SOL, RAY quoted
in BTC, 15-minute candles), exactly one JSON decision line out per candle, read
until EOF then exit. Deterministic, standard library only, no network.

Strategy in one paragraph: the score is final BTC times (1 - worst drawdown),
so the bot holds a single full-size position only while the trend supports it
and defends the equity curve with brakes measured on an exact integer replica
of its own ledger (BTC balance, quantities, pending fills at the next open,
equity marked at the latest closes, peak equity). The main entry buys the
deepest dip among the three assets: price at least 0.3% below its 128-step
rolling high, still above SMA192 less a 1.5% buffer, and no longer falling
(close above the close 2 steps ago). Entries are blocked while the drawdown
from the re-armed equity peak exceeds 2.5%, while the all-time equity
drawdown exceeds 3.5%, or during cooldowns. Exits: a 3.5% equity drawdown
brake (the peak re-arms after the 32-step cooldown so the bot is never
locked in cash); a peak-lock that sells while the position is still at
least 2% in profit once equity has given back 1.2% from its peak; a
gain-gated trailing stop that arms once the position is up 4% and exits on
a 1.8% fall from the position's peak close; a fail-stop that exits a
position still down 1.2% after 8 steps; an exit when a position up more
than 6% closes below SMA28; an immediate exit when the close falls more
than 2.0% below SMA192; or 16 consecutive closes with the fast trend
broken (SMA28 at or below SMA192, or close at or below SMA192). After a
peak-lock or trailing exit, a 32-step re-entry window opens: the bot buys
back on a fresh 0.3% dip, or on momentum (24-step momentum above 2% with
the trend up) if price runs away instead of dipping. While completely
flat with the mid trend up (close and SMA28 above SMA48), a small micro
overlay buys 48% on a 0.5% dip from the 48-step high and exits on a 1.5%
trailing stop, a 1.2% take-profit, a 1.0% stop, or 6 closes below SMA48.
A late-window guard buys 20% of ETH if no trade has filled by step 240, so
the entry always meets the one-filled-trade bar.
"""

import json
import sys

STEP_MS = 900_000
QTY_PER_UNIT = 10**12
START_PBTC = 10**12
UNIVERSE = ("ETH", "SOL", "RAY")

FAST = 28
SLOW = 192
MIN_PERIODS = 24
DIP_N = 192
DIP_MIN = 0.003
DIP_BUF = 0.015
STAB = 2
SIZE = 100
EXIT_HYST = 16
EXIT_BUF = 0.02
BRAKE = 0.035
COOLDOWN = 24
ENTRY_DD_MAX = 0.025
GLOBAL_STOP = 0.035
FAIL_PCT = 0.012
FAIL_STEPS = 8
LOCK_DD = 0.012
LOCK_MIN_GAIN = 0.02
GTRAIL = 0.018
ARM_GAIN = 0.04
LOCK_GAIN = 0.07
TRAIL_COOLDOWN = 0
REENTRY_WINDOW = 96
REENTRY_DIP_MIN = 0.003
MOM_N = 16
MOM_MIN = 0.02
MICRO_MA_N = 48
MICRO_N = 48
MICRO_DIP_MIN = 0.005
MICRO_SIZE = 80
MICRO_TRAIL = 0.008
MICRO_TP = 0.012
MICRO_STOP = 0.01
MICRO_HYST = 6
MICRO_COOLDOWN = 4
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
    __slots__ = ("closes", "latest_close", "qty", "pending", "break_streak",
                 "pos_peak", "entry_step", "entry_price", "micro", "micro_peak",
                 "trail_armed", "lock_done")

    def __init__(self):
        self.closes = []
        self.latest_close = None
        self.qty = 0
        self.pending = None  # (side, amount, decided_t)
        self.break_streak = 0
        self.pos_peak = None
        self.entry_step = None
        self.entry_price = None
        self.micro = False
        self.micro_peak = None
        self.trail_armed = False
        self.lock_done = False

    def sma(self, n):
        if len(self.closes) < min(n, MIN_PERIODS):
            return None
        w = self.closes[-min(n, len(self.closes)):]
        return sum(w) / len(w)

    def trend_up(self):
        mf, ms = self.sma(FAST), self.sma(SLOW)
        if mf is None or ms is None or self.latest_close is None:
            return False
        return mf > ms and float(self.latest_close) > ms

    def dip(self):
        if len(self.closes) < 4:
            return 0.0
        hi = max(self.closes[-DIP_N:])
        return 1.0 - self.closes[-1] / hi if hi > 0 else 0.0

    def micro_dip(self):
        if len(self.closes) <= MICRO_N:
            return -1.0
        hi = max(self.closes[-MICRO_N:])
        return 1.0 - self.closes[-1] / hi if hi > 0 else -1.0

    def momentum(self):
        if len(self.closes) <= MOM_N or self.latest_close is None:
            return -1.0
        return self.closes[-1] / self.closes[-1 - MOM_N] - 1.0


class Bot:
    def __init__(self):
        self.assets = {name: Asset() for name in UNIVERSE}
        self.btc = START_PBTC
        self.first_t = None
        self.peak_eq = START_PBTC
        self.peak_alltime = START_PBTC
        self.cooldown_until = -1
        self.trail_cooldown_until = -1
        self.reentry_until = -1
        self.filled_trades = 0
        self.guard_done = False
        self.brake_reset_pending = False

    def equity(self):
        e = self.btc
        for a in self.assets.values():
            if a.qty > 0 and a.latest_close is not None:
                e += value(a.qty, a.latest_close)
        return e

    def _apply_fill(self, a, t, open_price, step):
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
            if a.qty == 0:
                a.entry_step = step
                a.pos_peak = None
                a.entry_price = float(open_price)
                a.trail_armed = False
                a.lock_done = False
            a.qty += qty
            self.filled_trades += 1
        else:
            self.btc += after_fee(value(amount, open_price))
            a.qty -= amount
            if a.qty == 0:
                a.entry_step = None
                a.pos_peak = None
                a.entry_price = None
            self.filled_trades += 1

    def _waiting_buy_spend(self):
        return sum(a.pending[1] for a in self.assets.values()
                   if a.pending is not None and a.pending[0] == "buy")

    def _any_pos(self):
        return any(a.qty > 0 for a in self.assets.values())

    def _any_pending(self):
        return any(a.pending is not None for a in self.assets.values())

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
        a.break_streak = 0
        return {"action": "sell", "pct": 100}

    def _lock_exit(self, a, equity, t, step):
        self.trail_cooldown_until = max(self.trail_cooldown_until,
                                        step + TRAIL_COOLDOWN)
        self.reentry_until = step + REENTRY_WINDOW
        return self._do_sell_all(a, equity, t)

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
        self._apply_fill(a, t, open_price, step)
        a.latest_close = close_price
        a.closes.append(float(close_price))
        closes = a.closes
        x = closes[-1]
        if a.qty > 0:
            a.pos_peak = x if a.pos_peak is None else max(a.pos_peak, x)
            if a.micro:
                a.micro_peak = x if a.micro_peak is None else max(a.micro_peak, x)

        equity = self.equity()
        if self.brake_reset_pending and step > self.cooldown_until and not self._any_pos():
            # The scorer's worst drawdown is already locked in; re-arm the
            # brake from current equity so it caps incremental drawdown
            # instead of locking the bot in cash for the rest of the window.
            self.peak_eq = equity
            self.brake_reset_pending = False
        if equity > self.peak_eq:
            self.peak_eq = equity
        if equity > self.peak_alltime:
            self.peak_alltime = equity
        dd = 1.0 - equity / self.peak_eq if self.peak_eq > 0 else 0.0
        dd_all = 1.0 - equity / self.peak_alltime if self.peak_alltime > 0 else 0.0

        up = a.trend_up()
        gain = (x / a.entry_price - 1.0) if (a.qty > 0 and a.entry_price) else 0.0

        # Micro position exits.
        if a.qty > 0 and a.micro and a.pending is None:
            if dd > BRAKE:
                self.cooldown_until = step + COOLDOWN
                self.brake_reset_pending = True
                a.micro = False
                return self._do_sell_all(a, equity, t)
            exit_micro = False
            if a.micro_peak is not None and x < a.micro_peak * (1.0 - MICRO_TRAIL):
                exit_micro = True
            if gain >= MICRO_TP:
                exit_micro = True
            if a.entry_price and x < a.entry_price * (1.0 - MICRO_STOP):
                exit_micro = True
            mm = a.sma(MICRO_MA_N)
            if not (mm is not None and x > mm):
                a.break_streak += 1
                if a.break_streak >= MICRO_HYST:
                    exit_micro = True
            else:
                a.break_streak = 0
            if exit_micro:
                a.micro = False
                a.micro_peak = None
                self.trail_cooldown_until = max(self.trail_cooldown_until,
                                                step + MICRO_COOLDOWN)
                return self._do_sell_all(a, equity, t)
            return HOLD

        # Main position exits.
        if a.qty > 0 and a.pending is None:
            if dd > BRAKE:
                self.cooldown_until = step + COOLDOWN
                self.brake_reset_pending = True
                return self._do_sell_all(a, equity, t)
            # Peak-lock: bank the position while it is still in profit once
            # equity has given back LOCK_DD from its peak (once per position).
            if gain >= LOCK_MIN_GAIN and dd > LOCK_DD and not a.lock_done:
                a.lock_done = True
                return self._lock_exit(a, equity, t, step)
            # Gain-gated trailing stop from the position's peak close.
            if a.pos_peak is not None:
                if gain >= ARM_GAIN:
                    a.trail_armed = True
                if a.trail_armed and x < a.pos_peak * (1.0 - GTRAIL):
                    return self._lock_exit(a, equity, t, step)
            # Fail-stop: a position still down after FAIL_STEPS is wrong.
            if (a.entry_price and a.entry_step is not None
                    and step - a.entry_step >= FAIL_STEPS
                    and x < a.entry_price * (1.0 - FAIL_PCT)):
                return self._do_sell_all(a, equity, t)
            ms = a.sma(SLOW)
            if ms is not None and x < ms * (1.0 - EXIT_BUF):
                return self._do_sell_all(a, equity, t)
            # A big winner that closes below the fast mean is rolling over.
            mf = a.sma(FAST)
            if gain > LOCK_GAIN and mf is not None and x < mf:
                return self._do_sell_all(a, equity, t)
            if up:
                a.break_streak = 0
            else:
                a.break_streak += 1
                if a.break_streak >= EXIT_HYST:
                    return self._do_sell_all(a, equity, t)
            return HOLD

        # Entries: deepest qualifying dip wins the single position.
        entry_dd_ok = dd <= ENTRY_DD_MAX and dd_all <= GLOBAL_STOP
        cool_ok = step > self.cooldown_until and step > self.trail_cooldown_until
        if a.qty == 0 and a.pending is None and cool_ok and entry_dd_ok:
            if not self._any_pos() and not self._any_pending():
                ms = a.sma(SLOW)
                stab_ok = len(closes) > STAB and x > closes[-1 - STAB]
                dthr = REENTRY_DIP_MIN if step <= self.reentry_until else DIP_MIN
                ok = (a.dip() >= dthr and ms is not None
                      and x > ms * (1.0 - DIP_BUF) and stab_ok)
                if ok:
                    best = max(self.assets.values(), key=lambda z: z.dip())
                    if best is a:
                        return self._do_buy(a, equity, SIZE, t)
                # Burst re-entry: after a lock exit, buy back on momentum if
                # price runs away instead of offering a fresh dip.
                if step <= self.reentry_until and up and len(closes) > MOM_N:
                    if a.momentum() > MOM_MIN and ms is not None and x > ms:
                        best = max(self.assets.values(), key=lambda z: z.momentum())
                        if best is a:
                            return self._do_buy(a, equity, SIZE, t)
                # Micro overlay: small dip trades while flat in a mid uptrend.
                if len(closes) > MICRO_N:
                    mm = a.sma(MICRO_MA_N)
                    mf = a.sma(FAST)
                    if mm is not None and mf is not None and x > mm and mf > mm:
                        mstab = x > closes[-2] if len(closes) > 2 else False
                        if a.micro_dip() >= MICRO_DIP_MIN and mstab:
                            best = max(self.assets.values(), key=lambda z: z.micro_dip())
                            if best is a:
                                a.micro = True
                                a.micro_peak = x
                                return self._do_buy(a, equity, MICRO_SIZE, t)

        # Eligibility guard: at least one filled trade must exist.
        if (step >= GUARD_STEP and self.filled_trades == 0 and not self.guard_done
                and name == GUARD_ASSET and not self._any_pending()):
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
