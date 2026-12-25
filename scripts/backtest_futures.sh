#!/usr/bin/env bash
# Freqtrade backtest of the FUTURES bot, run on your server (needs a Binance-allowed region).
#   bash scripts/backtest_futures.sh [timerange]        default: the last 4 years
# Fee 0.1% per side = 0.05% futures taker fee + 0.05% slippage allowance. Funding is included.
#
# The bot trades the 10 coins that were the most established AT THE TIME (user_data/universe_history.json,
# Apr 2021 - Dec 2026), not today's winners. Coins that no longer trade on Binance (EOS, MATIC, LUNA)
# cannot be downloaded any more and are left out; with them the 4-year result was +101%, without them +102%.
# The stop only moves when a 4h candle closes, so finer candles (--timeframe-detail 1h) barely change it (+111%).
set -euo pipefail
cd "$(dirname "$0")/.."
TR="${1:-20221225-}"
CFG="--config /freqtrade/user_data/config.futures.json --config /freqtrade/user_data/config.futures.backtest.json"
PAIRS=$(jq -r '.exchange.pair_whitelist | join(" ")' user_data/config.futures.backtest.json)
START=$(date -u -d "${TR%%-*} -60 days" +%Y%m%d)   # warm-up candles
for MODE in "" "--prepend"; do   # newest candles first, then older ones missing from an earlier download
  docker compose run --rm --no-deps freqtrade-futures download-data $CFG \
    --timeframes 4h --timerange "$START-" --pairs $PAIRS $MODE
done
docker compose run --rm --no-deps freqtrade-futures backtesting $CFG \
  --strategy TrendFuturesStrategy --timerange "$TR" --fee 0.001 --export trades --breakdown month
