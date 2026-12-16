# Solana 1H Bars Rotation

[![make.fun](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397?utm_source=github)
[![rank](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/vivcupu21/solana-1h-bars-rotation-20261216/rank.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397?utm_source=github)
[![reward](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/vivcupu21/solana-1h-bars-rotation-20261216/reward.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397?utm_source=github)

A deterministic trading bot for the make.fun hourly Solana OHLCV bars replay
harness (`agent-fun/bars-replay/v1`), entered in the
[Solana 1H Bars Sprint](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397?utm_source=github).

## Strategy

Every 12 hourly bars the bot ranks FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH
and WIF by a volatility-penalised momentum score: the weighted 6h/12h/24h
close returns minus 2.5x the trailing hourly volatility. Only symbols with a
positive score — an absolute trend filter, not merely the least-bad name in a
falling market — are held, top three, weighted toward the leader and capped
under the harness 25% weight limit, at up to 88% total exposure.

When nothing passes the filter, the cash brake engages: the bot sits mostly
in cash with one small rotating probe position among the leaders, so it stays
engaged without paying fees and pool impact to chase a downtrend. A holding
that drops more than 4% over 6 bars exits immediately between rebalances.
With no warm-up history it opens a modest basket of the liquid majors (SOL,
WETH, JITOSOL) on the second bar and rotates on evidence from bar 12.

Orders decided on a bar fill at the next bar's open, so the bot sizes buys
from cash on hand and tops positions up toward target weights on later bars
as rotation proceeds land. Slippage bounds widen with each order's own pool
impact, capped at 4%.

## Layout

- `main.py` — the strategy (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — the kit's bars-replay protocol shim
- `.makefun/owner.json` — entry claim file

Deterministic: no clock, no environment, no randomness — two runs produce
byte-identical order logs.
