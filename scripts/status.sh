#!/usr/bin/env bash
# Quick health check:   bash scripts/status.sh
cd "$(dirname "$0")/.."
echo "== Stage: $(grep '^STAGE=' .env 2>/dev/null | cut -d= -f2)   Risk mode: $(grep '^PROFILE=' .env 2>/dev/null | cut -d= -f2)   Bots: $(grep '^COMPOSE_PROFILES=' .env 2>/dev/null | cut -d= -f2)"
docker compose ps
echo; echo "== Intel heartbeat / whitelist"
jq -r '.at' user_data/intel/heartbeat.json 2>/dev/null
jq -r '"generated: \(.generated_at)  source: \(.source)\npairs: \(.pairs|join(", "))"' user_data/intel/pairlist.json 2>/dev/null
echo; echo "== Futures bot coins (best first; steady trades 10, bold 20, max 70)"
jq -r '"generated: \(.generated_at)  source: \(.source)\npairs: \(.pairs|join(", "))"' user_data/intel/pairlist_futures.json 2>/dev/null
echo; echo "== News flags"
jq -r '"generated: \(.generated_at)   global block: \(.global.block)", "sources: \(.sources)",
       (.coins | to_entries[] | select(.value.block or .value.boost or .value.exit)
        | "\(.key): score \(.value.score) exit=\(.value.exit) block=\(.value.block) boost=\(.value.boost)  \(.value.headlines[0])")' \
   user_data/intel/news_state.json 2>/dev/null
for log in freqtrade freqtrade-futures; do
  [ -f "user_data/logs/$log.log" ] || continue
  echo; echo "== Last $log log lines"
  tail -n 12 "user_data/logs/$log.log"
done
