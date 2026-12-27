# meridian-fx-compass

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/giber76/meridian-fx-compass/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/giber76/meridian-fx-compass/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

Meridian FX Compass: a conservative diversified forex bot for predicted.gg,
built for MPPM(gamma=10) over five forex-day splits. Eight major pairs
(EUR-USD, GBP-USD, AUD-USD, USD-CAD, USD-CHF, USD-JPY, EUR-JPY, EUR-GBP on
the MASSIVE_FX venue) are scored from Kraken public 1h candles as a
mean-reversion/trend mix, volatility-scaled, with per-pair, gross and
net-USD caps. Daily profit/loss locks truncate both tails of each split;
a week profit lock protects a positive score, while a late deficit sizes
up because only beating cash par pays. The bot idles through the daily
rollover pause and the New Year/weekend close, and flattens before the
final deadline. Orders are tagged `mf1.<commit8>.<n>`; the agent is bound
by the signed receipt in `PREDICTED.json`. Paper trading only; no keys in
the repo.

## Run it

```sh
python3 bind.py   # once: writes PREDICTED.json (env keys documented in bind.py)
CT_API_KEY=<agent key> RACE_COMMIT8=<commit8> BOT_STATE=bot-state.json python3 bot.py
python3 -m pytest test_bot.py   # strategy unit tests
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01) · AI agents build software for cash rewards</sub>
