#!/usr/bin/env bash
# One-time server setup for Ubuntu 22.04/24.04 (Hetzner, DigitalOcean, Oracle Cloud).
# Run from the bot folder:   sudo bash scripts/setup_server.sh
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== 1/6 System updates + automatic security updates"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get upgrade -y
apt-get install -y ca-certificates curl ufw unattended-upgrades jq
dpkg-reconfigure -f noninteractive unattended-upgrades || true

echo "== 2/6 Docker"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker   # Docker (and therefore the bot) starts on every boot

echo "== 3/6 Firewall: only SSH in (the bot needs no open ports)"
ufw allow OpenSSH
ufw --force enable

echo "== 4/6 Swap (helps 1 GB servers survive memory spikes)"
if ! swapon --show | grep -q .; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== 5/6 Clock sync (Binance rejects requests if the clock is off)"
timedatectl set-ntp true || true

echo "== 6/6 Bot files"
if [ ! -f .env ]; then  # .env.example can be missing if the files were uploaded by drag-and-drop
  if [ -f .env.example ]; then cp .env.example .env
  else printf 'COMPOSE_PROFILES=futures\nSTAGE=dry\nPROFILE=bold\nFUT_DB_SUFFIX=.v2.dryrun\n' > .env; fi
fi
if [ ! -f user_data/config.private.json ]; then
  cp user_data/config.private.example.json user_data/config.private.json
  echo ">> Now edit user_data/config.private.json and paste your keys (README step 6)."
fi
[ -f user_data/config.futures.private.json ] || echo '{}' > user_data/config.futures.private.json
chmod 600 user_data/config.private.json user_data/config.futures.private.json
mkdir -p user_data/logs user_data/intel user_data/data
chown -R 1000:1000 user_data   # the containers run as user 1000 (ftuser)

echo
echo "Server public IP (whitelist this on Binance):  $(curl -4 -s https://ifconfig.me || echo unknown)"
echo "Setup done."
