#!/usr/bin/env bash
# One-line install OR update (run as root on the Ubuntu server):
#   curl -fsSL https://raw.githubusercontent.com/moufiiid/crypto-bot/main/scripts/install.sh | sudo bash
# New server: downloads the bot to /opt/crypto-bot and starts the guided setup.
# Existing install: updates it, keeps your keys, and restarts in PAPER mode with the new version.
# It changes nothing while the bot still has real-money positions open.
set -euo pipefail
main() {
  local url="${REPO_URL:-https://github.com/moufiiid/crypto-bot.git}" dir="${BOT_DIR:-/opt/crypto-bot}" n old f
  export DEBIAN_FRONTEND=noninteractive
  command -v git >/dev/null || { apt-get update -y -q && apt-get install -y -q git; }
  if [ -d "$dir" ]; then
    n=$(count_open "$dir")
    if [ "$n" != 0 ]; then
      echo "STOPPED, nothing was changed: the bot has $n open position(s) with REAL money."
      echo "In Telegram send:  /forceexit all   Wait until /status shows no open trades, then run this again."
      exit 1
    fi
  fi
  if [ -d "$dir/.git" ]; then
    echo "Updating $dir (your keys and trade history stay)..."
    git -C "$dir" checkout -q -- user_data/intel 2>/dev/null || true   # rewritten by the bot every day
    if ! git -C "$dir" diff --quiet HEAD; then
      git -C "$dir" -c user.name=bot -c user.email=bot@localhost stash push -q -m "my edits before update"
      echo "You had edited some bot files. Your edits were set aside, not deleted (see: git -C $dir stash show -p)."
    fi
    git -C "$dir" pull -q --ff-only
  elif [ -d "$dir" ] && [ -n "$(ls -A "$dir")" ]; then
    old="$dir.old-$(date +%Y%m%d-%H%M%S)"
    echo "Found a copy that was not installed with git. Keeping it as $old and installing fresh..."
    mv "$dir" "$old"
    git clone -q --depth 1 "$url" "$dir"
    for f in .env user_data/config.private.json user_data/config.futures.private.json; do
      if [ -f "$old/$f" ]; then cp -p "$old/$f" "$dir/$f"; fi
    done
    for f in "$old"/user_data/*.sqlite*; do
      if [ -f "$f" ]; then cp -p "$f" "$dir/user_data/"; fi
    done
  else
    git clone -q --depth 1 "$url" "$dir"
  fi
  exec bash "$dir/scripts/wizard.sh" </dev/tty
}
count_open() {  # real-money positions still open in this install
  command -v python3 >/dev/null || { apt-get update -y -q && apt-get install -y -q python3; } >/dev/null
  (cd "$1" && python3 - ) <<'EOF_PY'
import glob, sqlite3
total = 0
try:
    for db in glob.glob("user_data/tradesv3*.sqlite") + glob.glob("tradesv3*.sqlite"):
        if "dryrun" in db:
            continue
        con = sqlite3.connect(db, timeout=10)
        if con.execute("select count(*) from sqlite_master where name='trades'").fetchone()[0]:
            total += con.execute("select count(*) from trades where is_open=1").fetchone()[0]
        con.close()
    print(total)
except sqlite3.Error:
    print("unknown")
EOF_PY
}
main "$@"   # everything is inside functions, so a half-finished download runs nothing
