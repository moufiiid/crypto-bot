#!/usr/bin/env bash
# Full Freqtrade backtest of the FUTURES bot, run on your server (needs a Binance-allowed region).
#   bash scripts/backtest_futures.sh [timerange]
# Fee 0.1% per side = 0.05% futures taker fee + 0.05% slippage allowance. Funding is included.
#
# IMPORTANT: --timeframe-detail 5m. The trailing stop moves inside each 4h candle. Without 5-minute
# detail Freqtrade assumes every 4h candle hit its high before its low, which stops trades out far too
# early (the same strategy shows about -50% instead of about +60-80% over 2 years). The live bot updates
# its stop on Binance about once a minute, so 5m detail is the closest simulation of real trading.
set -euo pipefail
cd "$(dirname "$0")/.."
TR="${1:-20241201-}"
PAIRS=$(jq -r '.exchange.pair_whitelist | join(" ")' user_data/config.futures.backtest.json)
docker compose run --rm --no-deps freqtrade-futures download-data \
  --config /freqtrade/user_data/config.futures.json --config /freqtrade/user_data/config.futures.backtest.json \
  --timeframes 5m 4h 1d --timerange 20240501- --pairs $PAIRS
docker compose run --rm --no-deps freqtrade-futures backtesting \
  --config /freqtrade/user_data/config.futures.json --config /freqtrade/user_data/config.futures.backtest.json \
  --strategy TrendFuturesStrategy --timerange "$TR" --fee 0.001 --enable-protections \
  --timeframe-detail 5m --export trades --breakdown month
