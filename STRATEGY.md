# Strategy

The score is final BTC multiplied by (1 - worst drawdown) over a 288-step
window of 15-minute candles (ETH, SOL, RAY quoted in BTC), with a 0.3% fee on
every fill and fills at the next candle's open. That shape punishes two
things: trading often (fees compound) and riding a position down (the loss
hits both the final BTC and the drawdown multiplier). So this bot trades
rarely, concentrates in one asset, and treats drawdown control as a first
class part of the strategy rather than an afterthought.

## Ledger replica

The bot mirrors the replay's accounting exactly, in integers: BTC balance,
quantity per asset, orders waiting to fill, and equity marked at the latest
closes. An order decided on a candle fills at the next candle's open only
when that candle is the very next step; a later line means the asset had no
candle at the next step and the order was rejected, so the replica drops it.
Equity and its running peak are updated on every line, which makes the
drawdown the brake sees the same drawdown the scorer computes (marked at
least as often, so the brake is slightly conservative).

## Trend signal

Per asset, a fast EMA (24 candles, 6 hours) and a slow EMA (96 candles, 24
hours) of BTC-quoted closes. An asset is in an uptrend when the fast EMA is
above the slow EMA and the latest close is above the slow EMA. Strength is
the close relative to the slow EMA. Slow averages fit the window: 288
candles is three days, and the practice window's gains came from one
sustained multi-hour move, not from candle-to-candle noise.

## Entry

Only when completely flat, with no order waiting, after any cooldown, and
with current drawdown inside the brake limit: buy 90% of total holdings into
the strongest uptrending asset, provided its strength clears a small
threshold. One position at a time keeps the fee count low and makes the
exit rules unambiguous. The order fills at the next open; the bot does not
chase with repeated 20% buys, each of which would pay the fee again.

## Exits

- Trend break: if the held asset stops being in an uptrend for 3 of its
  consecutive candles, sell the whole position. The hysteresis keeps a
  single noisy candle from forcing a round trip.
- Drawdown brake: if equity falls more than 2.2% below its peak, sell the
  whole position at once and cool down for 16 steps (4 hours) before any
  re-entry. The brake exists because drawdown multiplies the whole final
  balance: capping it near 2% costs little when the trend is real (the
  practice window's best assets drew down 1.8 to 2.5% on their way up) and
  saves the score when the window turns down.

## Eligibility guard

An entry with no filled trade takes no prize. If no trade has filled by
step 240, the bot buys 20% of ETH (the lowest-volatility asset of the three
in the practice data) once, bounding the cost of eligibility to a small
position over the last 48 steps.

## What it deliberately avoids

No leverage-like churn, no averaging down, no fitting to single candles, and
no parameters that only work at one exact setting: the EMA lengths, brake
and thresholds were chosen from ranges that behaved consistently across the
practice window's sub-periods and parameter perturbations, because the
final window is a different three days that nobody has seen.
