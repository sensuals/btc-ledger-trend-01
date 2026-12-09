"""BTC Ledger bot: dip-buy rotation with peak-lock, burst re-entry, micro overlay,
dust-fix with virtual-dust gate, episode cap, volatility-blended selection.

Protocol agent-fun/btc-ledger/v1: one JSON candle line in (ETH, SOL, RAY quoted
in BTC, 15-minute candles), exactly one JSON decision line out per candle, read
until EOF then exit. Deterministic, standard library only, no network.

Strategy in one paragraph: the score is final BTC times (1 - worst drawdown),
so the bot holds a single full-size position only while the trend supports it
and defends the equity curve with brakes measured on an exact integer replica
of its own ledger (BTC balance, quantities, pending fills at the next open,
equity marked at the latest closes, peak equity). The main entry buys the
best dip among the three assets, ranked by dip depth divided by the
square root of 48-step volatility: price at least 0.4% below its 224-step rolling
high, still above SMA192 less a 1.5% buffer, and no longer falling (close
above the close 2 steps ago). Entries are blocked while the drawdown from
the re-armed equity peak exceeds 2.2% (1.3% inside the re-entry window
unless 48-step cross-asset breadth is above +0.5%, and 1.1% whenever
48-step breadth is negative), while the all-time
equity drawdown exceeds 3.5%, or during cooldowns. While 48-step
breadth is negative, dip, chop and rally-ride entries into an asset
whose 48-step volatility exceeds 0.5% are sized at 55% instead of full
size, and the gain-gated trailing stop arms at 3% instead of 4%.
First-episode dip
entries in a non-trend regime become chop legs (take-profit 3.5%, armed
trail, stop, trend-break exit) unless cross-asset breadth is falling
(mean 24-step momentum below -1.2% or 48-step below -2.0%), and inside
the re-entry window a rally-ride entry buys the strongest momentum asset
whose 48-step dip is at least 1.0%. An episode cap allows at most 3 main
episodes per window; past the cap only re-entry, burst, momentum-override
(24-step momentum above 3%), or trend-confirmed entries pass. Exits: a 3.5%
equity drawdown brake (the peak re-arms after the 24-step cooldown so the
bot is never locked in cash); a peak-lock that sells while the position is
still at least 3% in profit once equity has given back 1.2% from its peak;
a de-risk sale of 40% once equity drawdown passes 2.8% while the position
is not losing, and a second 40% tier past 3.0%; a take-profit that banks
the whole position once it is up 12% and reopens the re-entry window, so a
parabolic leg is sold into strength and bought back on the next dip; a
gain-gated trailing stop that arms once the position is up
4% and exits on a 1.8% fall from the position's peak close; a fail-stop
that exits a position still down 1.2% after 8 steps (1.0% after 7 steps
for re-entry legs); an exit when a
position up more than 5% closes below SMA28; an immediate exit when the
close falls more than 3.5% below SMA192; or 16 consecutive closes with the
fast trend broken. After a peak-lock or trailing exit, a 96-step re-entry
window opens: the bot buys back on a fresh dip, or on momentum (12-step
momentum above 2% in the window, 3% outside it) if price runs away instead
of dipping. Sell-all orders are floored by the ledger and can leave a dust
remainder worth at most 2 pBTC; the bot sells that dust on the next candle
so it never blocks entries, but keeps a virtual copy of the sold position
whose exit conditions (brake, peak-lock, trailing stop, fail-stop, trend
break, at most 192 steps) must fire before new entries open, preserving
the entry timing the dust position used to impose. While completely flat
with the mid trend up (close and SMA28 above SMA48) and 48-step momentum
non-negative, a micro overlay buys 96% on a 0.5% dip from the 48-step high
and exits on a 0.7% trailing stop, a 1.1% take-profit, a 1.0% stop, or 7
closes below SMA48. A late-window guard buys 20% of ETH if no trade has
filled by step 240, so the entry always meets the one-filled-trade bar.
"""

import json
import math
import sys

STEP_MS = 900_000
QTY_PER_UNIT = 10**12
START_PBTC = 10**12
UNIVERSE = ("ETH", "SOL", "RAY")
ASSET_IDX = {name: i for i, name in enumerate(UNIVERSE)}

FAST = 28
SLOW = 192
MIN_PERIODS = 24
DIP_N = 224
DIP_MIN = 0.004
DIP_BUF = 0.015
STAB = 2
SIZE = 100
EXIT_HYST = 16
EXIT_BUF = 0.035
BRAKE = 0.035
COOLDOWN = 24
ENTRY_DD_MAX = 0.022
GLOBAL_STOP = 0.035
FAIL_PCT = 0.012
FAIL_STEPS = 8
LOCK_DD = 0.012
LOCK_MIN_GAIN = 0.03
GTRAIL = 0.018
ARM_GAIN = 0.04
LOCK_GAIN = 0.05
TP_EXIT = 0.12
TRAIL_COOLDOWN = 0
REENTRY_WINDOW = 96
REENTRY_DIP_MIN = 0.003
MOM_N = 12
MOM_MIN = 0.02
MOM_MIN_G = 0.03
VOL_N = 48
VOL_ALPHA = 0.5
DD_DERISK = 0.028
DD_DERISK_PCT = 40
DERISK2 = 0.03
DERISK2_PCT = 40
EP_CAP = 3
EP_OVERRIDE_MOM = 0.03
EP_OVERRIDE_N = 24
DUST_THRESH = 2
VDUST_MAX = 192
MICRO_MA_N = 48
MICRO_N = 48
MICRO_DIP_MIN = 0.005
MICRO_SIZE = 96
MICRO_TRAIL = 0.007
MICRO_TP = 0.011
MICRO_STOP = 0.01
MICRO_HYST = 7
MICRO_COOLDOWN = 4
CHOP_DIP_MIN = 0.025
CHOP_MOM48_MAX = 0.02
CHOP_MOM192_MIN = -0.03
CHOP_TP = 0.035
CHOP_TRAIL = 0.008
CHOP_TRAIL_ARM = 0.03
CHOP_STOP = 0.015
CHOP_MAX_HOLD = 96
CHOP_COOLDOWN = 4
CHOP_SIZE = 100
CHOP_STREAK = 12
CHOP_REENTRY_WINDOW = 96
CHOP_REENTRY_DIP_MIN = 0.02
CHOP_VDUST_NH = 0.003
CHOP_BREADTH24_MIN = -0.012
CHOP_BREADTH48_MIN = -0.02
EDD_TIGHT_REENTRY = 0.013
EDD_REENTRY_BR48_EXEMPT = 0.005
FAIL_TAIL_PCT = 0.010
FAIL_TAIL_STEPS = 7
EDD_TIGHT_BREADTH = 0.011
ARM_TIGHT_BREADTH = 0.03
VOLCAP_BR48_THR = 0.0
VOLCAP_THRESH = 0.005
VOLCAP_CAP = 55
CHOP_REARM = False
CHOP_REARM_COOL = 0
RIDE_MOM48_MIN = 0.025
RIDE_MAXDIP48 = 0.02
RIDE_MINDIP48 = 0.01
RIDE_MOM12_MIN = 0.003
RIDE_MOM12_MAX = 0.03
RIDE_MAX_EXT = 0.035
RIDE_ALPHA = 0.45
RIDE_SIZE = 100
RIDE_TRAIL = 0.028
RIDE_END_MOM48 = 0.0
RIDE_MIN_EXIT_GAIN = None
RIDE_STOP = None
TAIL_ON = False
TAIL_ARM = 0.015
TAIL_TRAIL = 0.012
TAIL_LOCK_DD = 0.012
TAIL_LOCK_MIN_GAIN = 0.015
TAIL_MOM48_MAX = 0.0
ESC_ON = False
ESC_STEPS = 48
ESC_DIP = 0.025
ESC_MOM16 = -0.01
ESC_CAP = 0.035
GUARD_STEP = 240
GUARD_ASSET = "ETH"
GUARD_PCT = 20

HOLD = {"action": "hold"}


def after_fee(x):
    return x * 9970 // 10000


def value(qty, price):
    return qty * price // QTY_PER_UNIT


class Asset:
    __slots__ = ("closes", "latest_close", "qty", "pending", "break_streak",
                 "pos_peak", "entry_step", "entry_price", "micro", "micro_peak",
                 "trail_armed", "lock_done", "lock_count", "derisk_done",
                 "derisk2_done", "chop", "ride", "tail", "chop_streak")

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
        self.lock_count = 0
        self.derisk_done = False
        self.derisk2_done = False
        self.chop = False
        self.ride = False
        self.tail = False
        self.chop_streak = 0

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

    def mom(self, n):
        if len(self.closes) <= n or self.latest_close is None:
            return -1.0
        return self.closes[-1] / self.closes[-1 - n] - 1.0

    def vol(self, n=VOL_N):
        c = self.closes[-(n + 1):]
        if len(c) < 9:
            return 0.0
        rets = [math.log(c[i + 1] / c[i]) for i in range(len(c) - 1)]
        m = sum(rets) / len(rets)
        return (sum((r - m) ** 2 for r in rets) / len(rets)) ** 0.5

    def blend_score(self):
        return self.dip() / (max(self.vol(VOL_N), 0.0008) ** VOL_ALPHA)

    def mom_vol(self):
        v = self.vol(48)
        return self.mom(48) / v if v > 0 else -1.0

    def dip_n(self, n):
        if len(self.closes) < 4:
            return -1.0
        hi = max(self.closes[-n:])
        return 1.0 - self.closes[-1] / hi if hi > 0 else -1.0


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
        self.episodes = 0
        self.last_sell_step = -10**9
        self.vdust = {name: None for name in UNIVERSE}
        self.vdust_dead = {}
        self._sell_is_micro = False
        self._sell_no_vdust = False
        self._br48_pre = None
        self.chop_reentry_until = -1
        self.last_exit_gain = -9.9
        self.blocked_since = None
        self._cur_step = -1

    def equity(self):
        e = self.btc
        for a in self.assets.values():
            if a.qty > 0 and a.latest_close is not None:
                e += value(a.qty, a.latest_close)
        return e

    def _real_qty(self, a):
        # Dust-fix: a remainder worth at most DUST_THRESH pBTC counts as flat.
        if a.qty <= 0 or a.latest_close is None:
            return a.qty
        return a.qty if value(a.qty, a.latest_close) > DUST_THRESH else 0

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
                a.lock_count = 0
                a.derisk_done = False
                a.derisk2_done = False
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
        return any(self._real_qty(a) > 0 for a in self.assets.values())

    def _any_pending(self):
        return any(a.pending is not None for a in self.assets.values())

    def _do_buy(self, a, equity, pct, t):
        spend = equity * pct // 100
        if spend <= 0 or spend > self.btc - self._waiting_buy_spend():
            return HOLD
        a.pending = ("buy", spend, t)
        return {"action": "buy", "pct": pct}

    def _do_sell_all(self, a, equity, t, step):
        if self._real_qty(a) > 0:
            self.last_sell_step = step
            if a.entry_price:
                self.last_exit_gain = a.latest_close / a.entry_price - 1.0
            is_micro = self._sell_is_micro or a.micro or self._sell_no_vdust
            self._sell_is_micro = False
            self._sell_no_vdust = False
            was_chop = a.chop
            if was_chop:
                self.chop_reentry_until = step + CHOP_REENTRY_WINDOW
                a.chop_streak = 0
                if CHOP_REARM:
                    self.brake_reset_pending = True
                    self.cooldown_until = max(self.cooldown_until,
                                              step + CHOP_REARM_COOL)
            a.chop = False
            a.ride = False
            a.tail = False
            real_value = value(a.qty, a.latest_close) if a.latest_close else 0
            if real_value > DUST_THRESH and not is_micro:
                # Virtual dust: keep the sold position's exit conditions as an
                # entry gate so selling the real dust does not shift entries.
                name = next(n for n, z in self.assets.items() if z is a)
                self.vdust[name] = dict(entry_price=a.entry_price,
                                        entry_step=a.entry_step,
                                        peak=a.pos_peak, streak=0,
                                        trail_armed=a.trail_armed,
                                        lock_done=a.lock_done, start=step,
                                        chop=was_chop)
        qty = equity * QTY_PER_UNIT // a.latest_close
        qty = min(qty, a.qty)
        if qty <= 0:
            return HOLD
        a.pending = ("sell", qty, t)
        a.break_streak = 0
        return {"action": "sell", "pct": 100}

    def _do_sell_pct(self, a, equity, pct, t):
        qty = (equity * pct // 100) * QTY_PER_UNIT // a.latest_close
        qty = min(qty, a.qty)
        if qty <= 0:
            return HOLD
        a.pending = ("sell", qty, t)
        return {"action": "sell", "pct": pct}

    def _lock_exit(self, a, equity, t, step):
        self.trail_cooldown_until = max(self.trail_cooldown_until,
                                        step + TRAIL_COOLDOWN)
        self.reentry_until = step + REENTRY_WINDOW
        return self._do_sell_all(a, equity, t, step)

    def _vdust_update(self, a, name, step, x, dd, up):
        vd = self.vdust.get(name)
        if vd is None:
            return
        # Chop virtual dust dies on trend continuation (new high), so a
        # chop leg that sold into strength does not block trend re-entry.
        if vd.get("chop") and vd["peak"] is not None \
                and x > vd["peak"] * (1.0 + CHOP_VDUST_NH) and a.mom(16) >= 0:
            self.vdust[name] = None
            self.vdust_dead[name] = step
            self.reentry_until = step + REENTRY_WINDOW
            return
        if vd["peak"] is None or x > vd["peak"]:
            vd["peak"] = x
        gain = (x / vd["entry_price"] - 1.0) if vd["entry_price"] else 0.0
        die = False
        if dd > BRAKE:
            self.cooldown_until = step + COOLDOWN
            self.brake_reset_pending = True
            die = True
        elif (gain >= LOCK_MIN_GAIN and dd > LOCK_DD and not vd["lock_done"]):
            self.reentry_until = step + REENTRY_WINDOW
            die = True
        elif vd["peak"] is not None and (
                (gain >= self._arm_gain_eff() or vd["trail_armed"])
                and x < vd["peak"] * (1.0 - GTRAIL)):
            self.reentry_until = step + REENTRY_WINDOW
            die = True
        elif (vd["entry_price"] and vd["entry_step"] is not None
              and step - vd["entry_step"] >= FAIL_STEPS
              and x < vd["entry_price"] * (1.0 - FAIL_PCT)):
            die = True
        else:
            ms = a.sma(SLOW)
            mf = a.sma(FAST)
            if ms is not None and x < ms * (1.0 - EXIT_BUF):
                die = True
            elif vd["entry_price"] and gain > LOCK_GAIN and mf is not None and x < mf:
                die = True
            else:
                if gain >= self._arm_gain_eff():
                    vd["trail_armed"] = True
                if up:
                    vd["streak"] = 0
                else:
                    vd["streak"] += 1
                    if vd["streak"] >= EXIT_HYST:
                        die = True
        if not die and step - vd["start"] >= VDUST_MAX:
            die = True
        if die:
            self.vdust[name] = None
            self.vdust_dead[name] = step

    def _ep_blocked(self, a, step, up, burst=False):
        if self.episodes < EP_CAP:
            return False
        if burst:
            return False
        if step <= self.reentry_until:
            return False
        if a.mom(EP_OVERRIDE_N) > EP_OVERRIDE_MOM:
            return False
        if up and a.mom(48) > 0.005:
            return False
        return True

    def _entry_qualified(self, a, dthr):
        # After a chop exit, only deep-dip re-entries pass until the next
        # main episode starts (shallow-dip entries buy the chop range top).
        if self._cur_step <= self.chop_reentry_until and self.episodes <= 1:
            if a.dip() < CHOP_REENTRY_DIP_MIN:
                return False
        ms = a.sma(SLOW)
        if ms is None or a.latest_close is None:
            return False
        if a.dip() < dthr:
            return False
        if a.latest_close <= ms * (1.0 - DIP_BUF):
            return False
        if len(a.closes) <= STAB or a.latest_close <= a.closes[-1 - STAB]:
            return False
        return True

    def _breadth(self, n):
        ms = [z.mom(n) for z in self.assets.values() if len(z.closes) > n]
        return (sum(ms) / len(ms)) if ms else None

    def _arm_gain_eff(self):
        # In negative 48-step breadth the trailing stop arms earlier
        # (3% instead of 4%): downtrend legs bank gains sooner.
        if self._br48_pre is not None and self._br48_pre < 0.0:
            return ARM_TIGHT_BREADTH
        return ARM_GAIN

    def _volcap_pct(self, a, pct):
        # K3 vol-cap, breadth-gated: in negative 48-step breadth, entries
        # into a high-volatility asset (48-step vol above 0.5%) are sized
        # at 55% instead of full size. Uptrend entries keep full size.
        if (self._br48_pre is not None and self._br48_pre < VOLCAP_BR48_THR
                and a.vol(48) > VOLCAP_THRESH):
            return min(pct, VOLCAP_CAP)
        return pct

    def _chop_qual(self, a, up):
        # First-episode dip entry in a non-trend regime: a chop leg, exited
        # by take-profit / armed trail / stop / trend-break instead of the
        # main break-streak exit that truncates chop legs. Breadth gates:
        # no chop leg while the whole complex is falling over 24 steps
        # (mean 24-step momentum below -1.2%) or over 48 steps (below
        # -2.0%); a chop entry into a broad downtrend is a falling-knife
        # buy, while chop legs in mixed breadth pay the range bounce.
        if self.episodes > 1 or up:
            return False
        if a.dip_n(48) < CHOP_DIP_MIN:
            return False
        ms = a.sma(SLOW)
        if ms is None or a.latest_close <= ms * (1.0 - DIP_BUF):
            return False
        if len(a.closes) > 48 and a.mom(48) > CHOP_MOM48_MAX:
            return False
        if len(a.closes) > 192 and a.mom(192) < CHOP_MOM192_MIN:
            return False
        br24 = self._breadth(24)
        if br24 is not None and br24 < CHOP_BREADTH24_MIN:
            return False
        br48 = self._breadth(48)
        if br48 is not None and br48 < CHOP_BREADTH48_MIN:
            return False
        return True

    def _ride_pool(self):
        pool = []
        for z in self.assets.values():
            if len(z.closes) <= 48:
                continue
            mf, ms = z.sma(FAST), z.sma(SLOW)
            if mf is None or ms is None or z.latest_close is None:
                continue
            x = float(z.latest_close)
            if x <= mf or x / mf - 1.0 > RIDE_MAX_EXT or x <= ms:
                continue
            if z.mom(48) < RIDE_MOM48_MIN:
                continue
            m12 = z.mom(12)
            if m12 < RIDE_MOM12_MIN or m12 > RIDE_MOM12_MAX:
                continue
            d48 = z.dip_n(48)
            if d48 > RIDE_MAXDIP48 or d48 < RIDE_MINDIP48:
                continue
            if not x > z.closes[-2]:
                continue
            pool.append(z)
        return pool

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
        self._cur_step = step

        a = self.assets[name]
        self._apply_fill(a, t, open_price, step)
        # Breadth for the re-entry entry-DD cap is read before this
        # candle's close is appended (the cap decision uses the state
        # known at the previous candle for the current asset).
        br48_pre = self._breadth(48)
        self._br48_pre = br48_pre
        a.latest_close = close_price
        a.closes.append(float(close_price))
        closes = a.closes
        x = closes[-1]
        rq = self._real_qty(a)
        if rq > 0:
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
        gain = (x / a.entry_price - 1.0) if (rq > 0 and a.entry_price) else 0.0

        vdust_block = False
        if any(v is not None for v in self.vdust.values()):
            vdust_block = True
        else:
            for dn, ds in list(self.vdust_dead.items()):
                if ds == step - 1 and ASSET_IDX[name] < ASSET_IDX[dn]:
                    vdust_block = True
                if ds < step - 1:
                    del self.vdust_dead[dn]
        if self.vdust.get(name) is not None and rq == 0 and a.pending is None:
            self._vdust_update(a, name, step, x, dd, up)

        # Dust cleanup: sell the floored remainder so it cannot block entries.
        if a.qty > 0 and a.pending is None and rq == 0:
            a.micro = False
            a.micro_peak = None
            return self._do_sell_all(a, equity, t, step)

        # Chop position exits: take-profit, armed trail, stop, max-hold,
        # and a trend-break exit for losing legs.
        if rq > 0 and a.chop and a.pending is None:
            if dd > BRAKE:
                self.cooldown_until = step + COOLDOWN
                self.brake_reset_pending = True
                return self._do_sell_all(a, equity, t, step)
            held = step - (a.entry_step if a.entry_step is not None else step)
            # Micro-path chop exits (stop / take-profit / armed trail /
            # max-hold) set the trail cooldown; the trend-break streak
            # exit for losing legs does not.
            exit_chop = False
            if a.entry_price and x < a.entry_price * (1.0 - CHOP_STOP):
                exit_chop = True
            if gain >= CHOP_TP:
                exit_chop = True
            if a.pos_peak is not None and a.entry_price:
                trail_on = (gain >= CHOP_TRAIL_ARM
                            or a.pos_peak / a.entry_price - 1.0 >= CHOP_TRAIL_ARM)
                if trail_on and x < a.pos_peak * (1.0 - CHOP_TRAIL):
                    exit_chop = True
            if held >= CHOP_MAX_HOLD:
                exit_chop = True
            if exit_chop:
                self.trail_cooldown_until = max(self.trail_cooldown_until,
                                                step + CHOP_COOLDOWN)
                return self._do_sell_all(a, equity, t, step)
            if up:
                a.chop_streak = 0
            else:
                a.chop_streak += 1
                if a.chop_streak >= CHOP_STREAK and gain <= 0:
                    # Trend-break chop exits leave no virtual dust (the
                    # leg already proved the range thesis wrong).
                    self._sell_no_vdust = True
                    return self._do_sell_all(a, equity, t, step)
            return HOLD

        # Micro position exits.
        if rq > 0 and a.micro and a.pending is None:
            if dd > BRAKE:
                self.cooldown_until = step + COOLDOWN
                self.brake_reset_pending = True
                a.micro = False
                self._sell_is_micro = True
                return self._do_sell_all(a, equity, t, step)
            exit_micro = False
            if a.entry_price and x < a.entry_price * (1.0 - MICRO_STOP):
                exit_micro = True
            if a.micro_peak is not None and x < a.micro_peak * (1.0 - MICRO_TRAIL):
                exit_micro = True
            if gain >= MICRO_TP:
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
                self._sell_is_micro = True
                self.trail_cooldown_until = max(self.trail_cooldown_until,
                                                step + MICRO_COOLDOWN)
                return self._do_sell_all(a, equity, t, step)
            return HOLD

        # Main position exits.
        if rq > 0 and a.pending is None:
            if dd > BRAKE:
                self.cooldown_until = step + COOLDOWN
                self.brake_reset_pending = True
                return self._do_sell_all(a, equity, t, step)
            # Rally-ride legs ride with a wider trail and no peak-lock or
            # de-risk sales while momentum carries them.
            lock_dd_eff = 9.9 if a.ride else LOCK_DD
            gtrail_eff = RIDE_TRAIL if a.ride else GTRAIL
            # Peak-lock: bank the position while it is still in profit once
            # equity has given back LOCK_DD from its peak (once per position).
            if gain >= LOCK_MIN_GAIN and dd > lock_dd_eff and not a.lock_done:
                a.lock_done = True
                a.lock_count += 1
                return self._lock_exit(a, equity, t, step)
            # De-risk: sell part of a non-losing position once equity
            # drawdown passes DD_DERISK (once per position).
            if not a.ride and dd > DD_DERISK and not a.derisk_done and gain > -0.005:
                a.derisk_done = True
                return self._do_sell_pct(a, equity, DD_DERISK_PCT, t)
            # Take-profit: bank a position up TP_EXIT and reopen the re-entry
            # window, so a parabolic leg is sold into strength and bought
            # back on the next dip instead of round-tripping through the
            # trailing stop.
            if gain >= TP_EXIT:
                return self._lock_exit(a, equity, t, step)
            # Gain-gated trailing stop from the position's peak close.
            if a.pos_peak is not None:
                if gain >= self._arm_gain_eff():
                    a.trail_armed = True
                if a.trail_armed and x < a.pos_peak * (1.0 - gtrail_eff):
                    return self._lock_exit(a, equity, t, step)
            # Fail-stop: a position still down after FAIL_STEPS is wrong.
            # Re-entry (tail) legs fail faster: a rebuy that is still down
            # 1.0% after 7 steps is a failed re-entry, not a fresh dip.
            fail_pct = FAIL_TAIL_PCT if (a.tail and not a.ride) else FAIL_PCT
            fail_steps = FAIL_TAIL_STEPS if (a.tail and not a.ride) else FAIL_STEPS
            if (a.entry_price and a.entry_step is not None
                    and step - a.entry_step >= fail_steps
                    and x < a.entry_price * (1.0 - fail_pct)):
                return self._do_sell_all(a, equity, t, step)
            ms = a.sma(SLOW)
            if ms is not None and x < ms * (1.0 - EXIT_BUF):
                return self._do_sell_all(a, equity, t, step)
            # A big winner that closes below the fast mean is rolling over.
            mf = a.sma(FAST)
            if gain > LOCK_GAIN and mf is not None and x < mf:
                return self._do_sell_all(a, equity, t, step)
            if up:
                a.break_streak = 0
            else:
                a.break_streak += 1
                if a.break_streak >= EXIT_HYST:
                    return self._do_sell_all(a, equity, t, step)
            # Second de-risk tier: sell another part of a non-losing position
            # once equity drawdown passes DERISK2 (once per position).
            if not a.ride and dd > DERISK2 and not a.derisk2_done and gain > -0.005:
                a.derisk2_done = True
                return self._do_sell_pct(a, equity, DERISK2_PCT, t)
            # Rally-ride end: momentum died, or the ride leg broke down.
            if a.ride and RIDE_STOP is not None and gain <= -RIDE_STOP:
                return self._do_sell_all(a, equity, t, step)
            if a.ride and gain > 0 and a.mom(48) < RIDE_END_MOM48:
                self.reentry_until = step + REENTRY_WINDOW
                self._sell_is_micro = True
                return self._do_sell_all(a, equity, t, step)
            # Tail discipline: re-entry legs get a lower trail arm and a
            # lower peak-lock gain gate once momentum fades, capping the
            # tail-leg drawdown and reopening the re-entry window.
            if TAIL_ON and a.tail and not a.ride and a.mom(48) <= TAIL_MOM48_MAX:
                tail_exit = False
                if gain >= TAIL_LOCK_MIN_GAIN and dd > TAIL_LOCK_DD:
                    tail_exit = True
                elif (a.pos_peak is not None and a.entry_price
                        and a.pos_peak / a.entry_price - 1.0 >= TAIL_ARM
                        and x < a.pos_peak * (1.0 - TAIL_TRAIL)):
                    tail_exit = True
                if tail_exit:
                    self.reentry_until = step + REENTRY_WINDOW
                    self._sell_is_micro = True
                    return self._do_sell_all(a, equity, t, step)
            return HOLD

        # Entries. Inside the re-entry window the entry-DD cap tightens
        # to 1.3% unless 48-step breadth is clearly positive: rebuys into
        # a bounce after a drawdown are the expensive entries, while
        # first entries and broad-momentum re-entries keep the 2.2% cap.
        dd_cap = ENTRY_DD_MAX
        if step <= self.reentry_until:
            if br48_pre is None or br48_pre <= EDD_REENTRY_BR48_EXEMPT:
                dd_cap = EDD_TIGHT_REENTRY
        # In negative 48-step breadth the entry-DD cap tightens further
        # to 1.1% for every entry: buying while the complex falls and
        # equity is already drawn down compounds the drawdown.
        if br48_pre is not None and br48_pre < 0.0:
            dd_cap = EDD_TIGHT_BREADTH
        if ESC_ON:
            # DD escape: after ESC_STEPS flat-blocked by the entry DD gate,
            # reopen entries up to ESC_CAP when this asset confirms a deep
            # dip that is no longer falling.
            _flat = not self._any_pos() and not self._any_pending()
            if _flat and dd > ENTRY_DD_MAX:
                if self.blocked_since is None:
                    self.blocked_since = step
                elif step - self.blocked_since >= ESC_STEPS:
                    if a.dip() >= ESC_DIP and a.mom(16) >= ESC_MOM16:
                        dd_cap = ESC_CAP
            else:
                self.blocked_since = None
        entry_dd_ok = dd <= dd_cap and dd_all <= GLOBAL_STOP
        cool_ok = step > self.cooldown_until and step > self.trail_cooldown_until
        sell_cool_ok = step > self.last_sell_step
        if rq == 0 and a.pending is None and cool_ok and entry_dd_ok:
            n_pos = sum(1 for z in self.assets.values() if self._real_qty(z) > 0)
            n_pend = sum(1 for z in self.assets.values() if z.pending is not None)
            if n_pos == 0 and n_pend == 0 and not vdust_block:
                ms = a.sma(SLOW)
                dthr = DIP_MIN
                if step <= self.reentry_until:
                    dthr = min(dthr, REENTRY_DIP_MIN)
                ok = self._entry_qualified(a, dthr)
                if ok and sell_cool_ok and not self._ep_blocked(a, step, up, burst=False):
                    best = max(self.assets.values(), key=lambda z: z.blend_score())
                    if best is a:
                        self.episodes += 1
                        if step <= self.reentry_until:
                            a.tail = True
                        if self._chop_qual(a, up):
                            a.chop = True
                            a.chop_streak = 0
                            return self._do_buy(a, equity, self._volcap_pct(a, CHOP_SIZE), t)
                        return self._do_buy(a, equity, self._volcap_pct(a, SIZE), t)
                # Legacy momentum ride: in an uptrend with 48-step momentum
                # above 2.5%, buy the best momentum-per-volatility asset.
                if up and a.mom(48) > RIDE_MOM48_MIN and ms is not None and x > ms:
                    best = max(self.assets.values(), key=lambda z: z.mom_vol())
                    if best is a:
                        self.episodes += 1
                        if step <= self.reentry_until:
                            a.tail = True
                        return self._do_buy(a, equity, SIZE, t)
                # Burst entry: buy on momentum when price runs away instead
                # of offering a dip (general, stricter outside re-entry).
                mom_thr = MOM_MIN if step <= self.reentry_until else MOM_MIN_G
                if (up and len(closes) > MOM_N and sell_cool_ok
                        and not self._ep_blocked(a, step, up, burst=True)):
                    if a.mom(MOM_N) > mom_thr and ms is not None and x > ms:
                        best = max(self.assets.values(), key=lambda z: z.mom(MOM_N))
                        if best is a:
                            self.episodes += 1
                            if step <= self.reentry_until:
                                a.tail = True
                            return self._do_buy(a, equity, SIZE, t)
                # Micro overlay: small dip trades while flat in a mid uptrend.
                if len(closes) > MICRO_N and step > self.last_sell_step:
                    mm = a.sma(MICRO_MA_N)
                    mf = a.sma(FAST)
                    if mm is not None and mf is not None and x > mm and mf > mm:
                        mstab = x > closes[-2] if len(closes) > 2 else False
                        if a.micro_dip() >= MICRO_DIP_MIN and mstab and a.mom(48) >= 0.0:
                            best = max(self.assets.values(), key=lambda z: z.micro_dip())
                            if best is a:
                                self.episodes += 1
                                a.micro = True
                                a.micro_peak = x
                                return self._do_buy(a, equity, MICRO_SIZE, t)
            # Rally-ride re-entry: inside the re-entry window, buy the best
            # momentum-per-volatility asset that is riding (strong 48-step
            # momentum, shallow dip, above the fast mean, not over-extended)
            # instead of waiting for the deepest dip. A virtual dust that
            # died on the previous step does not block ride entries (its
            # death is already known); a live virtual dust does.
            if (n_pos == 0 and n_pend == 0
                    and not any(v is not None for v in self.vdust.values())
                    and step <= self.reentry_until and sell_cool_ok
                    and (RIDE_MIN_EXIT_GAIN is None
                         or self.last_exit_gain >= RIDE_MIN_EXIT_GAIN)
                    and not self._ep_blocked(a, step, up, burst=True)):
                pool = self._ride_pool()
                if pool:
                    best = max(pool, key=lambda z: z.mom(48) / (max(z.vol(48), 0.0008) ** RIDE_ALPHA))
                    if best is a:
                        self.episodes += 1
                        a.ride = True
                        a.tail = True
                        return self._do_buy(a, equity, self._volcap_pct(a, RIDE_SIZE), t)
            # Flat chop entry: the first-episode chop leg can also start
            # here when the main dip entry is not qualified (e.g. the
            # 2-step stabilization fails while the 1-step bounce holds):
            # buy the best chop-qualified asset by 48-step dip per
            # volatility, still subject to the breadth gates.
            if (n_pos == 0 and n_pend == 0
                    and not any(v is not None for v in self.vdust.values())
                    and sell_cool_ok and self.episodes < 1
                    and self._chop_qual(a, up)
                    and len(closes) > 2 and x > closes[-2]):
                pool = [z for z in self.assets.values()
                        if self._chop_qual(z, z.trend_up())]
                if pool:
                    best = max(pool, key=lambda z: z.dip_n(48) / (max(z.vol(48), 0.0008) ** VOL_ALPHA))
                    if best is a:
                        self.episodes += 1
                        a.chop = True
                        a.chop_streak = 0
                        return self._do_buy(a, equity, self._volcap_pct(a, CHOP_SIZE), t)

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


if __name__ == "__main__":
    main()
