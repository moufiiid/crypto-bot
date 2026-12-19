#!/usr/bin/env bash
# Switch the bot stage and (re)start it.   bash scripts/stage.sh dry|tiny|full
# Which bots run (spot / futures / both) is set by COMPOSE_PROFILES in .env.
set -euo pipefail
cd "$(dirname "$0")/.."
stage="${1:-}"
case "$stage" in
  dry|tiny|full) ;;
  *) echo "usage: $0 dry|tiny|full"; exit 1 ;;
esac
if grep -q "PASTE_" user_data/config.private.json; then
  echo "user_data/config.private.json still contains PASTE_... placeholders. Fill it in first."; exit 1
fi
[ -f user_data/config.futures.private.json ] || echo '{}' > user_data/config.futures.private.json
if grep -q "PASTE_" user_data/config.futures.private.json; then
  echo "user_data/config.futures.private.json still contains PASTE_... placeholders (or set it to {})."; exit 1
fi
if [ "$stage" = "full" ]; then
  read -r -p "FULL stage trades your whole balance with real money. Type YES to continue: " ok
  [ "$ok" = "YES" ] || exit 1
fi
set_env() {  # set_env KEY VALUE
  if grep -q "^$1=" .env 2>/dev/null; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi
}
set_env STAGE "$stage"
# paper money and real money never share a futures trade database;
# tiny and full share one, so open positions carry over when you go from tiny to full.
if [ "$stage" = "dry" ]; then set_env FUT_DB_SUFFIX ".dryrun"; else set_env FUT_DB_SUFFIX ""; fi
docker compose up -d --build --remove-orphans
echo "Stage: $stage   Bots: $(grep '^COMPOSE_PROFILES=' .env | cut -d= -f2)"
docker compose ps
