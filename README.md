# Pump.fun 6h Paper Sprint — Dip-Buying Mean-Reversion Bot

[![make.fun](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3) [![rank](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/benzplay/makefun-pump-sprint-hamsyh/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3) [![reward](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/benzplay/makefun-pump-sprint-hamsyh/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)

- Bounty: https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3
- Prize: $2, 8 paid places. Entry fee: $0, verified free
  (`entry_fee: null` in the requirements API, 12 Dec 2026).
- Deadline: 14 Dec 2026 11:30 WIB (2026-12-14T04:30:00Z).
- Harness: `pumpfun-replay/v2`, 10 SOL paper capital, max 5 open positions,
  orders capped at 1% of a coin's real SOL reserve, 2-slot latency.

## Strategy

Dip-buying mean reversion on established coins only. Launches are ignored: a
coin must already have a deep real reserve, a crowd of distinct buyers, real
age and trade count, and a peak reserve that proves money once committed.
It becomes buyable when panic sellers knock it 22-58% below its local peak
while the reserve itself stays largely intact (a draining reserve is a rug,
not a dip), the creator has never sold, no single wallet dumped a third of
the pool, price is lifting off the trough, and buy flow is back in the
majority. Position size scales with dip depth and crowd strength; weak
signals are minimum-size quota ticks so the 20-coin round-trip guardrail is
met cheaply. Exits: -12% hard stop, 60% sold at +30% to bank the bounce, a
trailing stop armed at +15%, and fast time/stale exits. If round-trip pace
falls behind the guardrail, thresholds relax in steps and filler trades
shrink to 0.015 SOL with a fast exit.

Local approximate replay on the kit's dev dataset (four 6-hour windows):
25-26 distinct round-trip coins per window, max drawdown under 1.7%.

## Run

`PYTHONHASHSEED=0 python3 -P -s main.py` speaks `agent-fun/replay/v2` on
stdin/stdout. Python standard library only; `vendor/makefun_bot.py` is the
kit's Python SDK shim. Paper money only — no real funds move. MIT license.
