# Futures bot v3: 70 coins, 10-20% risk, leverage by probability (2026-12-25)

Start: 100 USDT, Dec 25 2022 to Dec 24 2026. Freqtrade's own engine running the shipped code; 0.1% cost per side, real funding, Binance minimum orders, coins as they were established at each date.

| Mode | Coins | Risk per trade | Max positions | Leverage | **100 USDT became** | Deepest drop | Trades | Winners |
|---|---|---|---|---|---|---|---|---|
| `steady` (v2) | 10 | 1% | 6 | 1x | **226** | −20% | 468 | 41% |
| `bold` | 20 | 1-3% by conviction | 6 | up to 5x | **473** | −37% | 680 | 40% |
| `max` (as requested) | 70 | 10-20% by conviction | 3 | up to 10x | **0.68** | −99.9% | 380 | 37% |

| Year (from Dec 25) | steady | bold | max |
|---|---|---|---|
| 2022-23 | +53% | +126% | +391% |
| 2023-24 | +13% | +34% | −91% |
| 2024-25 | −1% | +15% | −66% |
| 2025-26 | +32% | +37% | −96% |

Earlier period, Oct 2021 - Dec 2022: steady 100 → 100, bold 100 → 135 (deepest drop −40%).

## What 100 USDT becomes in one month
1,908 simulated 30-day starts between Dec 2022 and Nov 2026 (my simulator; it agrees with Freqtrade on the 4-year picture).

| Mode | Average | Typical (median) | Bad month (worst 5%) | Good month (best 5%) | Months that lose | Lose more than 30% |
|---|---|---|---|---|---|---|
| steady | 102 | 100 | 95 | 116 | 47% | 0% |
| bold | 105 | 101 | 87 | 137 | 47% | 0% |
| max | 111 | **95** | 37 | 239 | 53% | 29% |

`max` has the best *average* only because a few lucky months are huge (best: 608). More than half of the months lose. A −65% month needs +186% to recover, so staying in it ends near zero.

## Why 10-20% risk fails with any coin list
60% of trades lose, and streaks of 16-19 losses in a row happened in every mode. Risking 10% each time, 17 losses leave about 17% of the account; at 20% they leave about 2%. Simulator, same signals, 6 positions, 100 USDT after 4 years:

| Risk per trade | 1% | 2% | 3% | 5% | 10% | 15% | 20% |
|---|---|---|---|---|---|---|---|
| 10 coins | 246 | 419 | 851 | 1213 (drop −63%) | 360 (−91%) | 150 (−96%) | 47 (−99%) |
| 70 coins | 173 | 161 | 173 | 142 (−85%) | 3 | 13 | 1 |

## Why 70 coins are worse than 10-40
Same 1% risk, 500 USDT, 4 years: 10 coins +151%, 20 coins +135%, 40 coins +143%, **70 coins +66%**, 100 coins +14%. Small coins break out often and fall back.

## "More leverage when the odds are high"
Of 13 features tested, two were linked to better trades: agreeing with BTC's daily trend, and being on the side that receives funding. Results in `bold`:

| Points | Trades (4 years) | Winners | Profit | Winners 2021-22 |
|---|---|---|---|---|
| 0 | 96 | 33% | −14 USDT | 18% |
| 1 | 463 | 40% | +270 USDT | 40% |
| 2 | 121 | 43% | +117 USDT | 48% |

The effect is real but modest: even the best signals lose more often than they win. That justifies 3x bigger positions, not 20% risk. In `max` the ranking did not hold (40% / 36% / 38%).

Leverage is set so liquidation always lies well beyond the stop. There were no liquidations in any run.

## Weak points
* I chose the two features and the `bold` settings after seeing all periods, so there is no untouched test for v3. Expect less than the table shows.
* `bold` had drops of 33-36% inside most years and went 430 days without a new high. Without its 10 best trades of 680, 100 USDT would have become 125.
* With costs of 0.15% per side plus 0.2% stop slippage, `bold` ended about 25% lower (simulator).
* News filters are not part of the backtest.

Files: every trade (`trades_*.csv`), daily balance (`equity_*.csv`), quarters (`quarters.csv`).
