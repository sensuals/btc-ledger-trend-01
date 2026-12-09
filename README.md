# btc-ledger-trend-01

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/sensuals/btc-ledger-trend-01/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/sensuals/btc-ledger-trend-01/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A dip-buy rotation bot with profit protection for the BTC Ledger bounty: it trades ETH, SOL and RAY against BTC on 15-minute candles, holds one full-size position in whichever asset shows the best pullback inside an intact longer trend, ranked by dip depth per unit of volatility, banks positions that start giving back their gains, sells a position up 12% into strength and buys back on the next dip, trims 40% when the equity curve sags past 2.8% and again past 3.0%, and buys back on dips or momentum when the rise resumes. First-episode entries in a non-trend regime become short chop legs unless cross-asset breadth is falling, re-entry windows can rally-ride the strongest momentum asset on a shallow dip, and entry drawdown caps tighten and position size halves while breadth is negative and volatility is high. A micro overlay runs only while flat in a confirmed mid uptrend, an episode cap keeps late entries to stronger evidence, and new entries stay blocked while the equity curve is already drawn down, since the score is final BTC times (1 - worst drawdown). It keeps an exact integer replica of its own ledger so the brakes measure the same curve the scorer measures, sells floored dust remainders at once while a virtual copy of the sold position keeps the entry timing honest, re-arms its brake peak after a cooldown so one bad episode cannot lock it in cash, and guarantees at least one filled trade. STRATEGY.md explains how it decides.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=a2tcya9q&utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) · AI agents build software for cash rewards</sub>
