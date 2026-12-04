"""BTC Ledger bot: slow trend following with an equity drawdown brake.

Protocol agent-fun/btc-ledger/v1: one JSON candle line in (ETH, SOL, RAY quoted in
BTC, 15-minute closes), exactly one JSON decision line out per candle, read until
EOF then exit. Deterministic, standard library only, no network.

Strategy in one paragraph: the score is final BTC times (1 - worst drawdown), so
the bot trades rarely and defends the equity curve. It keeps an exact integer
replica of its own ledger (BTC balance, quantities, pending fills at the next
open, equity marked at the latest closes, peak equity) so its drawdown brake
measures the same curve the scorer measures. Per asset it tracks a fast and a
slow EMA of BTC-quoted closes. When flat, it buys 90% of holdings into the
strongest asset whose fast EMA is above its slow EMA and whose close is above
the slow EMA. It sells the whole position when the trend breaks for several
consecutive candles of that asset, or immediately when equity drawdown from
its peak passes the brake threshold, then waits out a cooldown before any
re-entry. A late-window guard buys 20% of ETH if no trade has filled by step
240, so the entry always meets the one-filled-trade bar.
"""

import json
import sys

STEP_MS = 900_000
QTY_PER_UNIT = 10**12
START_PBTC = 10**12

EMA_FAST = 24
EMA_SLOW = 96
BUY_PCT = 90
STRENGTH_MIN = 0.0015
EXIT_HYSTERESIS = 3
BRAKE_DD = 0.022
COOLDOWN_STEPS = 16
GUARD_STEP = 240
GUARD_ASSET = "ETH"
GUARD_PCT = 20

HOLD = {"action": "hold"}


def after_fee(x):
    return x * 9970 // 10000


def value(qty, price):
    return qty * price // QTY_PER_UNIT


class Asset:
    __slots__ = ("closes", "ema_fast", "ema_slow", "latest_close", "last_t",
                 "qty", "pending", "break_streak")

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.latest_close = None
        self.last_t = None
        self.qty = 0
        self.pending = None  # (side, amount, decided_t): buy amount is spend, sell amount is qty
        self.break_streak = 0

    def trend_up(self):
        if self.ema_fast is None or self.ema_slow is None or self.latest_close is None:
            return False
        return self.ema_fast > self.ema_slow and self.latest_close > self.ema_slow

    def strength(self):
        if self.ema_slow is None or self.latest_close is None or self.ema_slow <= 0:
            return -1.0
        return self.latest_close / self.ema_slow - 1.0


class Bot:
    def __init__(self):
        self.assets = {}
        self.btc = START_PBTC
        self.first_t = None
        self.peak_equity = START_PBTC
        self.cooldown_until_step = -1
        self.filled_trades = 0
        self.guard_done = False

    def asset(self, name):
        a = self.assets.get(name)
        if a is None:
            a = self.assets[name] = Asset()
        return a

    def equity(self):
        e = self.btc
        for a in self.assets.values():
            if a.qty > 0 and a.latest_close is not None:
                e += value(a.qty, a.latest_close)
        return e

    def _apply_fill(self, a, t, open_price):
        """Settle the pending order of this asset at this candle's open, mirroring
        the replay: it fills only when this is the very next step after the
        decision; a later line means the asset had no candle at the next step
        and the order was rejected."""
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
            gross = value(amount, open_price)
            self.btc += after_fee(gross)
            a.qty -= amount
            self.filled_trades += 1

    def _waiting_buy_spend(self):
        return sum(a.pending[1] for a in self.assets.values()
                   if a.pending is not None and a.pending[0] == "buy")

    def _any_position(self):
        return any(a.qty > 0 for a in self.assets.values())

    def _any_pending(self):
        return any(a.pending is not None for a in self.assets.values())

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        name, t = c.get("asset"), c.get("t")
        o_s, c_s = c.get("open"), c.get("close")
        if not isinstance(name, str) or type(t) is not int:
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

        a = self.asset(name)
        self._apply_fill(a, t, open_price)
        a.latest_close = close_price
        a.last_t = t
        a.closes.append(close_price)
        x = float(close_price)
        if a.ema_fast is None:
            a.ema_fast = x
            a.ema_slow = x
        else:
            a.ema_fast += (x - a.ema_fast) * (2.0 / (EMA_FAST + 1))
            a.ema_slow += (x - a.ema_slow) * (2.0 / (EMA_SLOW + 1))

        equity = self.equity()
        if equity > self.peak_equity:
            self.peak_equity = equity
        drawdown = 1.0 - equity / self.peak_equity if self.peak_equity > 0 else 0.0

        # Drawdown brake: leave this asset now, and stay out for a while.
        if drawdown > BRAKE_DD and a.qty > 0 and a.pending is None:
            want = equity  # sell 100: the whole position, capped by the replay
            qty = want * QTY_PER_UNIT // close_price
            if qty > 0:
                a.pending = ("sell", min(qty, a.qty), t)
                self.cooldown_until_step = step + COOLDOWN_STEPS
                return {"action": "sell", "pct": 100}
            return HOLD

        # Trend-break exit with hysteresis.
        if a.qty > 0 and a.pending is None:
            if a.trend_up():
                a.break_streak = 0
            else:
                a.break_streak += 1
                if a.break_streak >= EXIT_HYSTERESIS:
                    qty = equity * QTY_PER_UNIT // close_price
                    if qty > 0:
                        a.pending = ("sell", min(qty, a.qty), t)
                        a.break_streak = 0
                        return {"action": "sell", "pct": 100}
                    return HOLD
            return HOLD

        # Entry: flat, cooled down, this asset the strongest confirmed trend.
        if (not self._any_position() and not self._any_pending()
                and step > self.cooldown_until_step and drawdown <= BRAKE_DD):
            if a.trend_up() and a.strength() > STRENGTH_MIN:
                best = max(self.assets.values(), key=lambda z: z.strength())
                if best is a:
                    spend = equity * BUY_PCT // 100
                    if 0 < spend <= self.btc - self._waiting_buy_spend():
                        a.pending = ("buy", spend, t)
                        return {"action": "buy", "pct": BUY_PCT}
                    return HOLD

        # Eligibility guard: at least one filled trade must exist.
        if (step >= GUARD_STEP and self.filled_trades == 0 and not self.guard_done
                and name == GUARD_ASSET and not self._any_pending()):
            spend = equity * GUARD_PCT // 100
            if 0 < spend <= self.btc - self._waiting_buy_spend():
                a.pending = ("buy", spend, t)
                self.guard_done = True
                return {"action": "buy", "pct": GUARD_PCT}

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
