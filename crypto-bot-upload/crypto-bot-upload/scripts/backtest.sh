#!/usr/bin/env bash
# Re-run the backtest on the server (inside Docker):   bash scripts/backtest.sh [timerange]
# Fee 0.2% per side = 0.1% Binance fee + 0.1% slippage allowance (0.4% per round trip).
set -euo pipefail
cd "$(dirname "$0")/.."
TR="${1:-20241201-}"
PAIRS=$(jq -r '.exchange.pair_whitelist | join(" ")' user_data/config.backtest.json)
docker compose run --rm freqtrade download-data --config /freqtrade/user_data/config.json \
  --config /freqtrade/user_data/config.backtest.json --timeframes 1h 4h 1d --timerange 20240501- --pairs $PAIRS
docker compose run --rm freqtrade backtesting --config /freqtrade/user_data/config.json \
  --config /freqtrade/user_data/config.backtest.json --strategy HybridSpotStrategy \
  --timerange "$TR" --fee 0.002 --enable-protections --export trades --breakdown month
