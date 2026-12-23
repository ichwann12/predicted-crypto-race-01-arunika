# Arunika Crypto Steady — predicted-crypto-race-01

[![make.fun competition](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/c/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/ichwann12/predicted-crypto-race-01-arunika/rank.svg)](https://make.fun/c/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/ichwann12/predicted-crypto-race-01-arunika/reward.svg)](https://make.fun/c/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

A conservative live paper-trading bot for the make.fun
[predicted-crypto-race-01](https://make.fun/c/predicted-crypto-race-01)
race on predicted.gg ($100,000 simulated, no real funds).

## Strategy

MPPM(gamma=10) punishes variance hard, so the bot stays small:

- Spot-long only, at most ~5% of equity total
  (BTC-USD 2.5%, ETH-USD 1.5%, SOL-USD 1.0%).
- Buys in ten small tranches per symbol instead of one lump.
- Dip pause: no buying into a >0.6% slide from the recent peak.
- Per-symbol stop-loss (-1.8%) and take-profit (+2.2%) from average entry,
  with no re-entry after an exit.
- Equity circuit breaker: flatten everything on a 0.35% drawdown from peak.
- Hard flatten from 18:30 WIB, ahead of the 19:00 WIB deadline.
- Every race order tagged `mf1.<commit8>.<n>`; state and log kept outside
  the repo, secrets never committed.

## Files

- `bot.py` — the live bot (runs on the entrant's machine, `ONCE=1` for cron).
- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to the output dir.
- `PREDICTED.json` — bind-by-receipt file for the fresh predicted.gg agent.

MIT licensed.
