# Futures bot v2: re-analysis and 4-year test (2026-12-25)

## 1. The old version (v1) did not hold up
Its published result (+38% to +80% over 2 years) used a list of 24 coins picked in December 2026, i.e. coins already known to have survived, and only 2 years of data. Re-tested on the 20 most-traded coins **as they were at each date** (my simulator, which matched 444 of 481 Freqtrade trades):

| v1 on a realistic coin list | Result (pessimistic / optimistic fills) | Max drawdown |
|---|---|---|
| Last 4 years | **−65% / −37%** | −72% / −51% |
| Dec 2024 – Dec 2026 | −41% / −12% | −61% / −50% |

Limit of this check: the live bot also filters by market cap, which cannot be rebuilt for past dates for free.

## 2. What changed, and what each change was worth (4 years, simulator)
| Step | 4-year result |
|---|---|
| v1 | −37% |
| Stop moves only at candle close | −50% |
| Established coins (1-year median volume) instead of currently hyped ones | −19% |
| Wider stop: 5×ATR instead of 3×ATR | +98% |
| Simple 20-day breakout, no extra filters, 6 smaller positions | +116% |

With the wide stop in place, moving it only at candle close was worth a lot: the same setup trailing inside candles made +1% to +23% instead of +98%.

## 3. Results of v2 (Freqtrade's own engine, the shipped code)
500 USDT start, 0.1% cost per side, real funding, 1x leverage, coins as they were known at each date.

| Period | Bot | Max drawdown | BTC buy & hold |
|---|---|---|---|
| Dec 2022 – Dec 2023 | +36.6% | −14% | +156% |
| Dec 2023 – Dec 2024 | +10.1% | −20% | +130% |
| Dec 2024 – Dec 2025 | **+1.7%** | −17% | −11% |
| Dec 2025 – Dec 2026 | +31.2% | −16% | −46% |
| **All 4 years** | **+100%** (19% a year) | **−20%** | +192% (drawdown −67%) |
| Last 2 years | +33% | −17% | −50% |
| **Locked test, Apr 2021 – Dec 2022** (opened once, after the design was final) | **+21%** | −17% | −72% |

By market state (23 quarters, 2021–2026; bull / bear = BTC moved more than 15% up / down):

| State | Quarters | Average per quarter | Profitable quarters | Worst quarter |
|---|---|---|---|---|
| Bull | 7 | +7.4% | 6 of 7 | −0.8% |
| Bear | 5 | +5.8% | 4 of 5 | −1.4% |
| Sideways | 11 | +1.2% | 6 of 11 | −7.9% |

## 4. Robustness (simulator, 4 years)
Breakout 10–55 days, stop 3–8×ATR, 4h to 24h candles, all clock offsets, top 10–30 coins, higher costs (0.15% per side plus 0.2% stop slippage): **every variant was profitable** (+32% to +162%). 60 random selections of 60% of the coins: all profitable. Accounts of 100, 250, 500 and 2000 USDT: about the same percentage.

## 5. Weak points
* **2025 was flat (+1.7%).** The longest time below a previous peak was **499 days**.
* **Only 40% of trades win.** Longest losing streak: 17. Worst day: −11%.
* **A few big trends make all the money.** Without the best 20 of 498 trades the 4 years lose money. Skipping trades by hand will ruin it.
* **The entry signal adds little by itself.** Random entries with the same exits and coins made a median of +65%, and 20% of those runs beat the breakout signal (tested with 20 coins). Most of the edge is wide stops, many small positions and letting winners run.
* **Shorts add little profit** (+41 of 503 USDT); they mainly steady the bear markets.
* The design was picked by looking at the last 4 years, so +100% is flattering. The locked test (about 12% a year) is the more honest guide.
* News filters, the market-cap filter and the daily loss limit's effect on live fills are not in these numbers.

Files: `trades_*.csv` (every trade), `equity_4y.csv` (daily), `quarters.csv`.
