# Strategy

The score is final BTC multiplied by (1 - worst drawdown) over a 288-step
window of 15-minute candles (ETH, SOL, RAY quoted in BTC), with a 0.3% fee on
every fill and fills at the next candle's open. That shape rewards two
things: being invested when alts rise against BTC, and never letting the
equity curve draw down far, because drawdown multiplies the whole final
balance. This bot buys weakness in size, banks bounces, and defends the
equity curve with layered brakes.

## Ledger replica

The bot mirrors the replay's accounting exactly, in integers: BTC balance,
quantity per asset, orders waiting to fill, and equity marked at the latest
closes. An order decided on a candle fills at the next candle's open only
when that candle is the very next step; a later line means the asset had no
candle at the next step and the order was rejected, so the replica drops it.
Equity and its running peak update on every line, which makes the drawdown
the brakes see the same drawdown the scorer computes.

## Signals

Per asset, from BTC-quoted closes: SMA96 (24 hours) and SMA24 (6 hours),
dip depth below SMA96, 24-candle dip depth, 12- and 48-step momentum, and a
long-mean regime check (close above 98.5% of the mean of the last 192
closes). Entries need at least 32 closes of history.

## Entries

- Main dip entry: when price is at least 1.2% below SMA96, the 24-candle
  dip is at least 0.6% (a fast dip, not a slow bleed), the candle bounces
  (close at or above the previous close, or 12-step momentum above -1%),
  and the regime check passes, buy a depth-sized tranche of 25-36% of
  equity (deeper dips buy more).
- Probe entry: a shallower 1.05% dip with a 0.5% fast dip buys 25%. Probes
  take profit quickly (below), so shallow weakness is traded, not held.
- Second tranche: if the dip deepens past 2% (latched over the last 3
  steps, so a bounce candle does not miss the trigger), buy another 20%.
- Trend sweep: an asset that never dipped is bought at 35% once its
  48-step momentum passes +2% with price above SMA96 by 1%, so a clean
  uptrend is not missed.

First-tranche exposure across all assets is capped at 59% of equity, which
leaves room for second tranches; total exposure is capped at 100%. Sizing
is in percent of current equity, and every buy respects the 20% minimum
and the cash actually available after waiting orders.

## Exits

- Take profit: a main position sells when it is up at least 3%, price is
  above SMA96, and 12-step momentum has faded below +0.5%, banking the
  bounce instead of riding it back down. Probes sell at +1.2% above SMA96.
  Take-profits stop after step 240; late winners are held to the close.
- Trailing stop: 5% below the position's peak close.
- Episode brake: if equity falls more than 2.5% below its peak since the
  current exposure episode began, sell and cool down 24 steps. The episode
  peak resets when the bot goes flat, so one bad episode cannot lock the
  bot out of the rest of the window.
- Catastrophe brake: global equity drawdown past 3.5% sells at once.

After a stop exit (not a take-profit), re-entry needs a 1.4x deeper dip and
1.5x trend momentum. After a take-profit, re-entry is allowed after 8 steps
with a slightly looser regime check, which is what makes dip cycles
possible: buy the dip, bank the bounce, buy the next dip.

## Eligibility guard

An entry with no filled trade takes no prize. If no trade has filled by
step 240, the bot buys 20% of ETH once, bounding the cost of eligibility to
a small position over the last 48 steps.

## What it deliberately avoids

No chasing momentum at any price, no averaging down without a deeper-dip
trigger, no entries in the last 16 steps, and no parameters that only work
at one exact setting: thresholds were chosen from ranges that behaved
consistently across the practice window's sub-periods, parameter
perturbations, and hundreds of synthetic resampled windows (neutral,
trending, choppy, and adverse regimes), because the final window is a
different three days that nobody has seen.
