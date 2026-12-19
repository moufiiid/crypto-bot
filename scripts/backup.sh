#!/usr/bin/env bash
# Daily backup of the trade database (keeps 14 days). Added to cron by README step 10.
cd "$(dirname "$0")/.."
mkdir -p backups
for db in user_data/tradesv3*.sqlite; do
  [ -f "$db" ] && cp "$db" "backups/$(basename "$db" .sqlite)-$(date +%F).sqlite"
done
find backups -name '*.sqlite' -mtime +14 -delete
