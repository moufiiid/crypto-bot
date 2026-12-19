#!/usr/bin/env bash
# One-line install on a fresh Ubuntu server (run as root):
#   curl -fsSL https://raw.githubusercontent.com/moufiiid/crypto-bot/main/scripts/install.sh | bash
# Downloads the bot to /opt/crypto-bot (or updates it) and starts the guided setup.
set -euo pipefail
REPO_URL="${REPO_URL:-https://github.com/moufiiid/crypto-bot.git}"
export DEBIAN_FRONTEND=noninteractive
command -v git >/dev/null || { apt-get update -y -q && apt-get install -y -q git; }
if [ -d /opt/crypto-bot/.git ]; then
  git -C /opt/crypto-bot pull --ff-only            # your keys/settings files are not in git and stay untouched
else
  git clone --depth 1 "$REPO_URL" /opt/crypto-bot
fi
exec bash /opt/crypto-bot/scripts/wizard.sh </dev/tty
