# Strategy

The score is final BTC multiplied by (1 - worst drawdown) over a 288-step
window of 15-minute candles (ETH, SOL, RAY quoted in BTC), with a 0.3% fee on
every fill and fills at the next candle's open. That shape rewards two
things: being invested when alts rise against BTC, and never letting the
equity curve draw down far, because drawdown multiplies the whole final
balance. This bot holds one full-size position at a time, buys the best
qualifying dip ranked by depth per unit of volatility, banks positions that
start giving back their gains, trims exposure when the equity curve sags,
and defends the equity curve with brakes.

## Ledger replica

The bot mirrors the replay's accounting exactly, in integers: BTC balance,
quantity per asset, orders waiting to fill, and equity marked at the latest
closes. An order decided on a candle fills at the next candle's open only
when that candle is the very next step; a later line means the asset had no
candle at the next step and the order was rejected, so the replica drops it.
Equity and its running peak update on every line, which makes the drawdown
the brakes see the same drawdown the scorer computes.

Sell-all orders are floored by the ledger and can leave a dust remainder
worth at most 2 pBTC. The bot treats a remainder that small as flat and
sells it on the next candle so it can never block a later entry. Selling
the dust would by itself move entry timing, so the bot also keeps a
virtual copy of the position it just sold: new entries stay closed until
that virtual position's own exit conditions fire (brake, peak-lock,
trailing stop, fail-stop, trend break, or 192 steps at most). The real
ledger is clean, and the entry timing the dust position used to impose is
preserved by rule instead of by accident.

## Signals

Per asset, from BTC-quoted closes: SMA28 (7 hours), SMA48 (12 hours) and
SMA192 (48 hours); dip depth below the 224-step rolling high; 48-step
return volatility; a stabilization check (close above the close 2 steps
ago); and 12-step and 24-step momentum. Moving averages use at least 24
closes and expand to their full window as history grows, so the bot can
act early in the window without warmup data from before it.

## Entries

The main position is a single 100%-of-equity holding in whichever asset
shows the best qualifying dip, where "best" ranks dip depth divided by
the square root of 48-step volatility: a deep dip in a calm asset beats
an equally deep dip in a wild one, because the wild one's dip is more
often noise. An asset qualifies when:

- its dip from the 224-step rolling high is at least 0.4%,
- its close is still above SMA192 less a 1.5% buffer (a pullback inside a
  longer uptrend, not a breakdown),
- the dip has stopped falling (close above the close 2 steps ago).

Entries are blocked while the equity drawdown from the re-armed peak
exceeds 2.2%, while the all-time equity drawdown exceeds 3.5%, during
cooldowns, on the step right after a sale, or while a virtual dust
position is still alive. The drawdown cap tightens where entries are
weakest: 1.3% inside the re-entry window (unless 48-step cross-asset
breadth — mean 48-step momentum across the three assets — is above
+0.5%) and 1.1% whenever breadth is negative. While breadth is
negative, entries into an asset whose 48-step volatility exceeds 0.5%
are sized at 55% instead of full size, and the gain-gated trailing stop
arms at 3% instead of 4%. Buying weakness inside an intact trend, at
full size, is what lets the bot be invested for the rises that drive the
final balance, while the drawdown caps keep it out of entries made
while the equity curve is already damaged.

A first-episode dip entry in a non-trend regime becomes a chop leg
instead of a trend leg: it exits on a 3.5% take-profit, an armed
trailing stop, a 1.5% stop, a trend-break, or a 96-step maximum hold,
and after a losing chop leg a 12-step streak rule pauses chop entries.
Chop legs are forbidden while cross-asset breadth is falling (mean
24-step momentum below -1.2% or 48-step below -2.0%), because buying
chop into a falling tape is how the entry drawdown cap gets spent
before the real rise. Inside the re-entry window, a rally-ride entry
buys the strongest-momentum asset whose 48-step dip is between 1.0%
and 2.0% with 48-step momentum at least 2.5%, and rides it with a 2.8%
trailing stop and no peak-lock or de-risk trims, so a resumed rise is
held instead of trimmed.

An episode cap allows at most 3 position episodes per window, micro
trades included. Past the cap, only stronger evidence opens a new
episode: a re-entry after a lock exit, a momentum burst, 24-step
momentum above 3%, or a trend-confirmed entry (fast trend up with
48-step momentum above 0.5%). The cap stops the bot from spending the
window re-entering chop one fee at a time.

After a peak-lock or trailing exit (below), a 96-step re-entry window
opens. Inside it the bot buys back on a fresh dip, or, if price runs
away instead of dipping, on momentum: 12-step momentum above 2% with the
trend up, in the asset with the strongest momentum. Outside the window
the same burst entry exists with a stricter 3% momentum bar. Banking a
position that is giving back gains only pays if the bot can get back in
when the rise resumes; the re-entry window is that second half.

While completely flat with the mid trend up (close and SMA28 above
SMA48) and 48-step momentum non-negative, a micro overlay trades small
dips: buy 96% of equity on a 0.5% dip from the 48-step high with a
stabilizing close, in the asset with the deepest micro dip. The overlay
only runs in a confirmed mid uptrend and never alongside the main
position, so idle cash earns something in trending windows without
adding exposure in chop.

## Exits

Main position:

- Equity brake: if equity falls more than 3.5% below its peak, sell at
  once and cool down 24 steps. After the cooldown, with no position held,
  the brake peak re-arms from current equity: the scorer's worst drawdown
  is already locked in by then, so re-arming caps further incremental
  drawdown instead of locking the bot in cash for the rest of the window.
- Peak-lock: while the position is still at least 3% in profit, sell once
  equity has given back 1.2% from its peak (once per position). This
  banks most of a rise before a pullback can deepen the worst drawdown,
  and the re-entry window can buy the resumption.
- De-risk: once equity drawdown passes 2.8% while the position is not
  losing, sell 40% of it (once per position), and a second 40% tier once
  drawdown passes 3.0%. Trimming into a sagging curve cuts the drawdown
  multiplier's bite without giving up the trend.
- Take-profit: once the position is up 12%, sell it whole and reopen the
  re-entry window. A parabolic leg is sold into strength near its peak
  and bought back on the next dip, instead of round-tripping through the
  1.8% trailing stop.
- Gain-gated trailing stop: once the position is up 4%, exit on a 1.8%
  fall from the position's peak close. Winners below 4% are not trailed,
  so ordinary noise does not shake the bot out early.
- Fail-stop: a position still down 1.2% after 8 steps is wrong; exit.
  Re-entry legs get a faster verdict: down 1.0% after 7 steps exits.
- Trend break, fast: a close more than 3.5% below SMA192 sells at once.
- Rollover: a position up more than 5% that closes below SMA28 sells.
- Trend break, slow: 16 consecutive closes with the fast trend broken
  (SMA28 at or below SMA192, or close at or below SMA192) sell. The
  16-step hysteresis rides out brief dips below the mean that recover,
  and exits trends that stay broken.

Micro position: exit on a 1.0% stop, a 0.7% trailing stop from its peak
close, a 1.1% take-profit, 7 consecutive closes at or below SMA48, or the
equity brake. Micro exits cool down 4 steps. Chop legs exit on their
3.5% take-profit, armed trail, 1.5% stop, trend-break, or 96-step hold;
rally-ride legs exit on their 2.8% trailing stop or when 48-step
momentum ends.

Winners are held while the trend holds, with one exception: at +12% the
take-profit banks the whole position and the re-entry window buys the
next dip, which testing showed beats trailing a parabolic leg down
through its first pullback. Below that level the peak-lock, the de-risk
trims and the gain-gated trail are the middle path: they only act once a
position has real gains to protect, because exiting a continuing rise
early pays the 0.3% fee twice and gives up the rest of the move.

## Eligibility guard

An entry with no filled trade takes no prize. If no trade has filled by
step 240, the bot buys 20% of ETH once, bounding the cost of eligibility to
a small position over the last 48 steps.

## What it deliberately avoids

No rotation churn (switching assets pays the fee on both legs and the
three assets move together), no averaging down, no entries while the
equity curve is already drawn down, no entries past the episode cap
without stronger evidence, no micro trades outside a confirmed mid
uptrend, no hardcoded step schedule fitted to the practice window, and
no parameters that only work at one exact setting: thresholds were
chosen from wide plateaus that behaved consistently across the practice
window's sub-periods, parameter perturbations of plus/minus 20%, and
hundreds of synthetic resampled windows (neutral, trending, choppy, and
adverse regimes), because the final window is a different three days
that nobody has seen.
