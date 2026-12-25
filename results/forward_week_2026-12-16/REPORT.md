# Futures bot: forward-week backtest + close review (2026-12-16)

> **Correction (2026-12-25):** the 2-year results below are too optimistic. They used a coin list chosen with hindsight. On a realistic list this version **lost money**. It has been replaced: see `results/v2_2026-12-25/REPORT.md`.

## 1. Summary
* **Forward week (Dec 7–15, 2026), data that did not exist when the bot was built:** **+0.75%** on a fresh 500 USDT account. There was one trade, a NEAR short (+4.15%). Over the same days BTC fell 4.6%, the 24 coins fell 5.8% on average, and the spot bot stayed in cash (0 trades).
* **The review found one serious problem in my earlier analysis.** The +59% headline came from my own simplified simulator. I have now re-run everything in **Freqtrade's own engine** (offline, on Binance's archive):
  * **2 years, median of 8 start dates: +44%** (range +38% to +80%), max drawdown about 20%, profit factor 1.13–1.22.
  * The edge survives, but it is smaller and depends heavily on luck.
* **The original server backtest script would have shown −50%.** That is a simulation artifact (explained in section 3). It is fixed: the script now uses 5-minute detail candles.
* **Shorts carry the strategy:** +184 to +253 USDT in every run. Longs ranged from +5 to +145 USDT.

"Next week" means the 9 days after handover that have now happened (Dec 7 00:00 to Dec 15 23:59 UTC). Days that have not happened yet cannot be backtested.

## 2. Forward week in detail

### Market
| | Week change |
|---|---|
| BTC | −4.6% (46,404 → 44,281). BTC stayed below its daily EMA50 (60,053) all week, so **longs were blocked** |
| 24-coin basket, equal weight | −5.8% |
| Worst / best coins | NEAR −19.0%, ARB −12.3%, INJ −12.0% / LTC +17.2%, TRX +5.7% |

Per-coin data: `week_market.csv`.

### Futures bot, fresh account (Freqtrade engine, 5m detail; 1h and 15m give the same result)
| Trade | Entry | Exit | Result |
|---|---|---|---|
| NEAR short, 36.5 NEAR (90.3 USDT margin, 1x) | Dec 13 00:00 at 2.474 | still open at the end of data. Marked at 2.368 (Dec 15 20:00), trailing stop at 2.452 | **+4.15% = +3.74 USDT (+0.75% of the account)**, funding +0.05 USDT |

* **Signals:** the NEAR short signal fired four times (Dec 12 20:00 and three times on Dec 14). Only the first one opened a trade, because the bot holds one position per coin.
* **Account low point:** 497.5 USDT on Dec 13. The worst dip was 0.7%.
* **Close to new trades at the end of the week:**
  * Short signals fired on **HBAR and SUI** on the last candle (closed Dec 16 00:00 UTC). A live bot would have opened both as Dec 16 began.
  * SOL and DOGE were within 1% of their short trigger.
  * LTC and TRX were within 1% of a long trigger, but longs stay blocked while BTC is below its EMA50.

### Futures bot, if it had been running since Dec 2024
Over the week it closed:
* LTC short: −10.56
* BTC short: +35.51
* DOT short: +5.11
* NEAR short (still open): +6.69

That adds up to +36.75 USDT realised (+4.3%). Most of the BTC short's gain was earned before Dec 7, though. Measured mark-to-market, the week was about +0.6%.

### Spot bot (real Freqtrade backtest on Binance spot data)
**0 trades.** The safety switch (BTC below its daily EMA50, weak market breadth) kept it in cash, which was the right call in a falling week.

## 3. Close review: findings

| # | Finding | Severity | Action |
|---|---|---|---|
| 1 | My earlier results came from a simplified simulator. It checked the stop *before* moving it up within each 4h candle, which is optimistic. | High (analysis) | Re-ran everything in Freqtrade's engine. New numbers below and in the README. |
| 2 | On plain 4h candles, Freqtrade assumes every candle reached its high before its low. It then trails the stop up to the high and stops the trade out on the same candle's low. The same strategy shows **−49.5%**, with 0 channel exits. | High | `scripts/backtest_futures.sh` now downloads 5m data and uses `--timeframe-detail 5m`, which is close to the live bot updating its exchange stop every ~60 s. |
| 3 | The result is very sensitive to small changes. The Dec 1 start gives +80%; starting 2–16 days later gives +38% to +47%. | Medium | Plan around +40% over 2 years, not +80%. |
| 4 | Crash cascades: on Aug 22, 2026 the bot was stopped out of a long and immediately re-entered other longs from the same 4h signal, which was already stale. Result: 7 trades and −99 USDT in one day, about −12% of the account. The 10% daily loss limit blocks new entries, but trades already opened keep losing. | Medium | Tested "enter only at the candle open". It was worse in all 8 runs (median +28% vs +44%), so I rejected it. This risk remains. |
| 5 | The 30-candle channel exit never fires: the trailing stop always exits first. | Low | Kept as a harmless backup. Documented. |
| 6 | Meme coins such as PEPE, SHIB and BONK trade as `1000PEPE/USDT:USDT` etc. on Binance futures. They were silently dropped, and news lookups would have missed them. | Low | Fixed in `intel/fundamentals.py` and the strategy (`news_symbol`), with 2 new tests (78 pass). |
| 7 | Costs over 2 years on 500 USDT: about 174 USDT in trading fees and slippage allowance, and 38 USDT in funding. | Info | Keep 1x leverage and the 4h timeframe. Faster trading would cost more. |
| 8 | BTC and ETH have large minimum orders on Binance futures (100 / 20 USDT; BTC steps of 0.001). The 40 USDT "tiny" stage cannot trade BTC or ETH, and BTC sizes are coarse until the account is about 1,000 USDT. | Info | No change. Documented. |
| 9 | Checked and OK: no lookahead (informative BTC data, dataframe slicing), position cap respected (1 of 509 trades at 34% vs the 33% cap), leverage capped, news logic per side, stop placed on the exchange. | — | — |

### Freqtrade engine: all runs (`engine_runs.csv`)
| Run (Dec 1, 2024 start unless noted) | Profit | Profit factor | Max drawdown |
|---|---|---|---|
| 2 years, 4h only (no detail) | −49.5% | 0.80 | 55% |
| 2 years, 1h detail | +28.6% | 1.08 | 29% |
| 2 years, 15m detail | +59.4% | 1.16 | 31% |
| **2 years, 5m detail** | **+79.6%** | 1.22 | 20% |
| **2 years, 5m detail, 8 start dates Dec 1–17** | **+38 … +80%, median +44%** | 1.13–1.22 | 20–21% |
| Year 1 (Dec 2024 – Nov 2025), 5m | +38.3% | 1.25 | 16% |
| Year 2 (Dec 2025 – Dec 2026), 5m | +25.6% | 1.17 | 20% |
| Year 2, 15m | +13.4% | 1.08 | 31% |
| Forward week, 5m / 15m | +0.75% | — | 0% |
| "Entry only at candle open" variant, 8 start dates | +20 … +57%, median +28% | 1.07–1.16 | 23% |

Monthly results for the Dec 1 run (5m detail) are in `monthly_full5.csv`:
* 17 of 25 months were positive.
* Worst months: Oct 2026 −11.5%, Apr 2026 −9.2%, Mar 2026 −7.0%.
* Best months: Dec 2024 +17.8%, May 2026 +17.6%.
* Win rate 39.5%; the average win is +7.1% and the average loss −3.7%.

## 4. How this was tested, and its limits
* **Engine:** Freqtrade 2026.11's own backtester, run **offline**. Market definitions came from a local file, and all exchange network calls were disabled. Binance's API itself is geo-blocked from this sandbox.
* **Price data:** Binance's official public archive (data.binance.vision): USDⓈ-M 5m/15m/1h klines through Dec 15, 2026.
* **Funding:** actual funding rates through Nov 30. December funding was estimated from the archived premium index. Checked against Sep–Nov, the estimate's average error was under 1 basis point per 8h, so the effect is negligible.
* **Approximations:**
  * Mark price = last price.
  * Order-size steps for coins other than BTC and ETH are taken from Binance spot.
  * Slippage is a flat 0.05% per side.
  * 5m detail still assumes high-before-low inside each 5-minute candle.
  * News filters are not part of any backtest.
* **Still to do on your server:**
  * Run `bash scripts/backtest_futures.sh`. It should land in the +38% to +80% range for Dec 2024 → today.
  * Then run the **dry run** (`bash scripts/stage.sh dry`) before going live.

## 5. Files in this folder
* `engine_runs.csv`: every Freqtrade run above.
* `monthly_full5.csv`: monthly profit and loss for the 2-year run (5m detail).
* `trades_engine_full5.csv`: all 509 trades of that run.
* `week_trades_fresh_account.csv`, `week_signals.csv`, `week_market.csv`: the forward week.
