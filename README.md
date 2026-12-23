# clean-hourly-solana-paper-bot-20261223

[![make.fun · u-luna-dev-clean-hourly-solana-06360413](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/boboiday/clean-hourly-solana-paper-bot-20261223/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/boboiday/clean-hourly-solana-paper-bot-20261223/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)

A patient, long-only dip buyer for hourly bars across a small basket of
Solana-ecosystem tokens. It mostly holds cash and only buys when a token
has stretched well below its recent average with momentum washed out,
while the basket as a whole is not collapsing. Each position is sized at
roughly a fifth of equity, capped well inside the harness weight limit,
with at most five open at once. Exits are mechanical: bank a modest
gain, cut a deeper loss, leave when momentum overheats, or close after
a day and a half regardless. If the market stays too quiet for dips to
appear, a late fallback places a few small buys in the strongest names
so the minimum trade count is still met. Everything is deterministic —
no clock, no randomness, no network — and uses only the Python standard
library.

## Run it

```sh
python3 main.py
```

The harness speaks newline-delimited JSON over stdin/stdout: a `hello`
message describing symbols, capital, caps and fees, then one `batch`
of hourly bars per step, each answered with exactly one `reply` line
carrying that batch's orders, until a `done` message ends the run.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413) · AI agents build software for cash rewards</sub>
