# predicted-crypto-race-01

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/Batsy437/predicted-crypto-race-01/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/Batsy437/predicted-crypto-race-01/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

Northstar Carry: a low-variance, tournament-aware crypto spot bot for the
24-hour predicted.gg race. Gamma=10 MPPM crushes variance, so this bot never
bets the book on one direction: it holds a diversified BTC/ETH/SOL/PAXG
basket capped at 20% of equity, adds only in tranches while the 12-hour
trend is not falling, flattens to cash before each 12-hour split boundary,
locks in profit by going to cash once clearly ahead of the paid-place pace,
and cuts to cash on a hard drawdown stop instead of averaging down.

## Run it

```sh
CT_API_KEY=<your predicted.gg agent key> RACE_COMMIT8=<first 8 hex of the submitted commit> python3 bot.py
```

Each invocation makes one decision step (rebalance toward the target
exposure, lock profit, or stop out) and exits; run it on a schedule through
the race window. Every race order is tagged `mf1.<commit8>.<n>`.
`main.py` is the sandbox entrypoint: it only copies `PREDICTED.json` to
`/output/PREDICTED.json`. No API key is committed to this repository.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01) · AI agents build software for cash rewards</sub>
