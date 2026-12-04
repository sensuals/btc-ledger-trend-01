# Strategy

The score is final BTC multiplied by (1 - worst drawdown) over a 288-step
window of 15-minute candles (ETH, SOL, RAY quoted in BTC), with a 0.3% fee on
every fill and fills at the next candle's open. That shape rewards two
things: being invested when alts rise against BTC, and never letting the
equity curve draw down far, because drawdown multiplies the whole final
balance. This bot holds one full-size position at a time, buys the deepest
qualifying dip, and defends the equity curve with brakes.

## Ledger replica

The bot mirrors the replay's accounting exactly, in integers: BTC balance,
quantity per asset, orders waiting to fill, and equity marked at the latest
closes. An order decided on a candle fills at the next candle's open only
when that candle is the very next step; a later line means the asset had no
candle at the next step and the order was rejected, so the replica drops it.
Equity and its running peak update on every line, which makes the drawdown
the brakes see the same drawdown the scorer computes.

## Signals

Per asset, from BTC-quoted closes: SMA28 (7 hours) and SMA120 (30 hours),
dip depth below the 80-step (20-hour) rolling high, and a stabilization
check (close above the close 2 steps ago). Moving averages use at least 24
closes and expand to their full window as history grows, so the bot can act
early in the window without warmup data from before it.

## Entries

Only one position is held at a time, at 100% of equity, in whichever asset
shows the deepest qualifying dip. An asset qualifies when:

- its dip from the 80-step rolling high is at least 0.8%,
- its close is still above SMA120 less a 1.8% buffer (a pullback inside a
  longer uptrend, not a breakdown),
- the dip has stopped falling (close above the close 2 steps ago).

Entries are blocked while the equity drawdown from the re-armed peak
exceeds 2.5%, while the all-time equity drawdown exceeds 3.5%, or during
the 32-step cooldown after a brake exit. Buying weakness inside an intact
trend, at full size, is what lets the bot be invested for the rises that
drive the final balance, while the drawdown caps keep it out of entries
made while the equity curve is already damaged.

## Exits

- Equity brake: if equity falls more than 3.5% below its peak, sell at
  once and cool down 32 steps. After the cooldown, with no position held,
  the brake peak re-arms from current equity: the scorer's worst drawdown
  is already locked in by then, so re-arming caps further incremental
  drawdown instead of locking the bot in cash for the rest of the window.
- Trend break, fast: a close more than 2.0% below SMA120 sells at once.
- Trend break, slow: 16 consecutive closes with the fast trend broken
  (SMA28 at or below SMA120, or close at or below SMA120) sell. The
  16-step hysteresis rides out brief dips below the mean that recover,
  and exits trends that stay broken.

There is no fixed take-profit: winners are held while the trend holds,
because a take-profit that exits a continuing rise pays the 0.3% fee twice
and gives up the rest of the move.

## Eligibility guard

An entry with no filled trade takes no prize. If no trade has filled by
step 240, the bot buys 20% of ETH once, bounding the cost of eligibility to
a small position over the last 48 steps.

## What it deliberately avoids

No rotation churn (switching assets pays the fee on both legs and the
three assets move together), no averaging down, no entries while the
equity curve is already drawn down, and no parameters that only work at
one exact setting: thresholds were chosen from wide plateaus that behaved
consistently across the practice window's sub-periods, parameter
perturbations of plus/minus 20%, and hundreds of synthetic resampled
windows (neutral, trending, choppy, and adverse regimes), because the
final window is a different three days that nobody has seen.
