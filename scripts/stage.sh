#!/usr/bin/env bash
# Switch the bot stage and (re)start it.   bash scripts/stage.sh dry|tiny|full [steady|bold|max]
# The second word (futures bot risk mode) is optional; without it the mode stays as it is.
# Which bots run (spot / futures / both) is set by COMPOSE_PROFILES in .env.
set -euo pipefail
cd "$(dirname "$0")/.."
stage="${1:-}"
case "$stage" in
  dry|tiny|full) ;;
  *) echo "usage: $0 dry|tiny|full [steady|bold|max]"; exit 1 ;;
esac
profile="${2:-$(grep '^PROFILE=' .env 2>/dev/null | cut -d= -f2)}"
profile="${profile:-steady}"
[ -f "user_data/config.profile-$profile.json" ] || { echo "unknown risk mode '$profile' (use steady, bold or max)"; exit 1; }
if grep -q "PASTE_" user_data/config.private.json; then
  echo "user_data/config.private.json still contains PASTE_... placeholders. Fill it in first."; exit 1
fi
[ -f user_data/config.futures.private.json ] || echo '{}' > user_data/config.futures.private.json
if grep -q "PASTE_" user_data/config.futures.private.json; then
  echo "user_data/config.futures.private.json still contains PASTE_... placeholders (or set it to {})."; exit 1
fi
if [ "$stage" != "dry" ] && [ "$profile" = "max" ]; then
  echo "Mode MAX risks 10-20% of the account on every trade. In the 4-year backtest it lost almost everything."
  read -r -p "Type  I CAN LOSE IT ALL  to use it with real money: " ok
  [ "$ok" = "I CAN LOSE IT ALL" ] || { echo "Nothing was changed. Safer:  bash scripts/stage.sh $stage bold"; exit 1; }
fi
if [ "$stage" = "full" ]; then
  read -r -p "FULL stage trades your whole balance with real money. Type YES to continue: " ok
  [ "$ok" = "YES" ] || exit 1
fi
# Never abandon real positions: paper mode uses another database, so the bot would stop managing them.
if [ "$stage" = "dry" ]; then
  n=$(bash scripts/open_trades.sh)
  if [ "$n" != 0 ]; then
    echo "STOPPED, nothing was changed: the bot still has $n open position(s) with REAL money."
    echo "Switching to paper mode would leave them unmanaged. In Telegram send:  /forceexit all"
    echo "Wait until /status shows no open trades, then run this again."
    exit 1
  fi
fi
# First start, or an update from an older version: begin with a known-good coin list
# (the intel service replaces it with a fresh one within minutes).
mkdir -p user_data/intel
[ -f user_data/intel/pairlist.json ] || cp user_data/seed/pairlist.json user_data/intel/
grep -Eq '"source": *"(established|bootstrap)' user_data/intel/pairlist_futures.json 2>/dev/null \
  || cp user_data/seed/pairlist_futures.json user_data/intel/
chown -R 1000:1000 user_data/intel 2>/dev/null || true
set_env() {  # set_env KEY VALUE
  if grep -q "^$1=" .env 2>/dev/null; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi
}
set_env STAGE "$stage"
set_env PROFILE "$profile"
# paper money and real money never share a futures trade database;
# tiny and full share one, so open positions carry over when you go from tiny to full.
if [ "$stage" = "dry" ]; then set_env FUT_DB_SUFFIX ".v2.dryrun"; else set_env FUT_DB_SUFFIX ""; fi
# --force-recreate: strategy and config files are mounted, so Docker would not notice that they changed
docker compose up -d --build --force-recreate --remove-orphans
echo "Stage: $stage   Risk mode: $profile   Bots: $(grep '^COMPOSE_PROFILES=' .env | cut -d= -f2)"
docker compose ps
