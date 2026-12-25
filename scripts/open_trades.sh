#!/usr/bin/env bash
# Prints how many REAL-money positions the bots have open (0 if none, "unknown" if it cannot tell).
cd "$(dirname "$0")/.."
python3 - <<'EOF_PY'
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
