#!/usr/bin/env bash
# Freqtrade backtest of the FUTURES bot, run on your server (needs a Binance-allowed region).
#   bash scripts/backtest_futures.sh [timerange] [steady|bold|max]
# Default: the last 4 years, with the risk mode the bot uses now, starting with 100 USDT.
# Fee 0.1% per side = 0.05% futures taker fee + 0.05% slippage allowance. Funding is included.
#
# Each date trades the coins that were the most established AT THAT TIME (user_data/universe_history_*.json,
# Apr 2021 - Dec 2026), not today's winners. Coins Binance has delisted since cannot be downloaded any more
# and are skipped, so results differ a little from the README.
set -euo pipefail
cd "$(dirname "$0")/.."
TR="${1:-20221225-}"
MODE="${2:-$(grep '^PROFILE=' .env 2>/dev/null | cut -d= -f2)}"; MODE="${MODE:-steady}"
UD=/freqtrade/user_data
CFG="--config $UD/config.futures.json --config $UD/config.profile-$MODE.json --config $UD/config.futures.backtest.json"
FROM="${TR%%-*}"
# every coin that was in this mode's list during the period, plus BTC (needed for its trend)
PAIRS=$(jq -r --arg from "${FROM:0:4}-${FROM:4:2}-${FROM:6:2}" '
  to_entries | ([.[] | select(.key <= $from)] | .[-1:]) + [.[] | select(.key > $from)]
  | [.[].value[]] + ["BTC"] | unique[] | . + "/USDT:USDT"' "user_data/$(jq -r .futures_bot.universe_history "user_data/config.profile-$MODE.json")")
START=$(date -u -d "$FROM -60 days" +%Y%m%d)      # warm-up candles
START_BTC=$(date -u -d "$FROM -300 days" +%Y%m%d)
echo "mode $MODE, $(echo "$PAIRS" | wc -l) coins, from $FROM"
for OLDER in "" "--prepend"; do   # newest candles first, then older ones missing from an earlier download
  docker compose run --rm --no-deps freqtrade-futures download-data $CFG \
    --timeframes 4h --timerange "$START-" --pairs $PAIRS $OLDER
  docker compose run --rm --no-deps freqtrade-futures download-data $CFG \
    --timeframes 1d --timerange "$START_BTC-" --pairs BTC/USDT:USDT $OLDER
done
docker compose run --rm --no-deps freqtrade-futures backtesting $CFG \
  --strategy TrendFuturesStrategy --timerange "$TR" --fee 0.001 --pairs $PAIRS --export trades --breakdown month
