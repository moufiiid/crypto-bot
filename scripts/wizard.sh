#!/usr/bin/env bash
# Guided setup: installs everything, asks for your keys (typed here, on the server only),
# checks them, verifies the strategy with a backtest and starts the bot with paper money.
#   sudo bash /opt/crypto-bot/scripts/wizard.sh
# Safe to run again: it keeps what is already done and only asks what is missing.
set -uo pipefail
cd "$(dirname "$0")/.."
BOT_DIR=$(pwd)
PRIV=user_data/config.private.json

bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✔\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
fail() { printf '  \033[31m✘\033[0m %s\n' "$*"; }
ask()  { local a; read -r -p "  $1 " a </dev/tty; printf '%s' "$a"; }
secret() { local a; read -rs -p "  $1 " a </dev/tty; echo >&2; printf '%s' "$a"; }
pause() { read -r -p "  Press Enter to continue... " _ </dev/tty; }

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo:  sudo bash scripts/wizard.sh"; exit 1; }

# ------------------------------------------------------------------ Binance request signing
sign() { printf '%s' "$1" | openssl dgst -sha256 -hmac "$BSECRET" | sed 's/^.*= //'; }
bapi() {  # bapi GET|POST host path [query]
  local q ts; ts=$(date +%s%3N)
  q="${4:+$4&}recvWindow=10000&timestamp=$ts"
  curl -s -m 20 -X "$1" -H "X-MBX-APIKEY: $BKEY" "https://$2$3?$q&signature=$(sign "$q")"
}
bmsg() { jq -r 'if type=="object" and has("msg") then "Binance says: \(.msg) (code \(.code))" else empty end' 2>/dev/null; }

# ------------------------------------------------------------------ 1. server
bold "Step 1 of 7: installing the server (5-10 minutes, runs by itself)"
if command -v docker >/dev/null && [ -f "$PRIV" ] && [ -f .env ]; then
  ok "already installed"
else
  bash scripts/setup_server.sh > setup.log 2>&1 && ok "Docker, firewall, swap, clock sync, auto-start: done" \
    || { fail "setup failed. Last lines of setup.log:"; tail -n 15 setup.log; exit 1; }
fi
IP=$(curl -4 -s -m 10 https://ifconfig.me || echo "unknown")

# ------------------------------------------------------------------ 2. Binance reachable?
bold "Step 2 of 7: can this server reach Binance?"
spot=$(curl -s -o /dev/null -m 15 -w '%{http_code}' https://api.binance.com/api/v3/ping)
fut=$(curl -s -o /dev/null -m 15 -w '%{http_code}' https://fapi.binance.com/fapi/v1/ping)
if [ "$spot" = 200 ] && [ "$fut" = 200 ]; then
  ok "Binance spot and futures reachable"
else
  fail "Binance answered $spot (spot) / $fut (futures). 451 means this server's country is blocked."
  echo "  Delete this server and create a new one in Germany (Falkenstein/Nuremberg) or Finland (Helsinki)."
  exit 1
fi

# ------------------------------------------------------------------ 3. Telegram
bold "Step 3 of 7: Telegram (so the bot can talk to your phone)"
TG=""; CHAT=""
if [ -f "$PRIV" ] && ! grep -q 'PASTE_TELEGRAM' "$PRIV"; then
  TG=$(jq -r '.telegram.token' "$PRIV"); CHAT=$(jq -r '.telegram.chat_id' "$PRIV")
  [ "$(ask 'Telegram is already set up. Keep it? [Y/n]')" = n ] && TG=""
fi
while [ -z "$TG" ]; do
  cat <<'EOF'
  1. Open Telegram, search for  @BotFather  and open it.
  2. Send:  /newbot   then choose any name, then a username ending in "bot".
  3. BotFather replies with a token like  123456789:AAF...   Copy it.
EOF
  t=$(secret "Paste the token here (it stays hidden) and press Enter:")
  name=$(curl -s -m 15 "https://api.telegram.org/bot$t/getMe" | jq -r 'select(.ok) | .result.username')
  if [ -n "$name" ]; then
    ok "token works: your bot is @$name"; TG=$t
    echo "  Now open @$name in Telegram and press START (or send it any message)."
    pause
    for _ in 1 2 3 4 5 6; do
      CHAT=$(curl -s -m 15 "https://api.telegram.org/bot$TG/getUpdates" | jq -r '[.result[] | .message.chat.id // empty] | last // empty')
      [ -n "$CHAT" ] && break
      warn "no message yet. Send your bot a message, waiting 10 seconds..."; sleep 10
    done
    [ -n "$CHAT" ] || { fail "could not find your chat. Run the wizard again."; exit 1; }
    curl -s -m 15 "https://api.telegram.org/bot$TG/sendMessage" --data-urlencode "chat_id=$CHAT" \
      --data-urlencode "text=✅ Hello from your trading server. Setup is running." >/dev/null
    ok "test message sent. Check your phone."
  else
    fail "that token did not work. Copy it again from BotFather (the whole line)."
  fi
done

# ------------------------------------------------------------------ 4. Binance key
bold "Step 4 of 7: Binance API key"
BKEY=""; BSECRET=""
if [ -f "$PRIV" ] && ! grep -q 'PASTE_BINANCE' "$PRIV"; then
  BKEY=$(jq -r '.exchange.key' "$PRIV"); BSECRET=$(jq -r '.exchange.secret' "$PRIV")
  [ "$(ask 'A Binance key is already saved. Keep it? [Y/n]')" = n ] && BKEY=""
fi
while true; do
  if [ -z "$BKEY" ]; then
    cat <<EOF
  On binance.com (computer browser is easiest):
  1. Profile icon -> Account -> API Management -> Create API -> System generated -> name it "freqtrade".
  2. Click "Edit restrictions":
       - "Restrict access to trusted IPs only" -> paste this server's IP:   $IP
       - tick "Enable Reading" and "Enable Futures"
       - leave "Enable Withdrawals" OFF (and everything else OFF)
     Save. (No Futures option? Open a Futures account first: Binance app -> Futures -> Open.)
  3. Copy the API Key and the Secret Key.
EOF
    BKEY=$(secret "Paste the API Key (hidden) and press Enter:")
    BSECRET=$(secret "Paste the Secret Key (hidden) and press Enter:")
  fi
  r=$(bapi GET api.binance.com /sapi/v1/account/apiRestrictions)
  m=$(printf '%s' "$r" | bmsg)
  if [ -n "$m" ]; then
    fail "$m"
    echo "  Usual causes: key/secret copied wrong, or the server IP ($IP) is not in the key's IP list."
    BKEY=""; continue
  fi
  w=$(printf '%s' "$r" | jq -r '.enableWithdrawals'); f=$(printf '%s' "$r" | jq -r '.enableFutures')
  i=$(printf '%s' "$r" | jq -r '.ipRestrict')
  if [ "$w" != true ] && [ "$w" != false ]; then
    fail "no valid answer from Binance about this key's permissions, so I can't confirm that withdrawals are off."
    [ "$(ask 'Press Enter to try again, or type q to quit:')" = q ] && exit 1
    continue
  fi
  if [ "$w" = true ]; then
    fail "WITHDRAWALS ARE ENABLED on this key. That is dangerous. Turn it OFF on Binance, then press Enter."
    pause; continue
  fi
  ok "withdrawals are OFF"
  [ "$i" = true ] && ok "key is locked to trusted IPs" || warn "key is not IP-restricted (recommended: add $IP)"
  if [ "$f" != true ]; then
    fail "Futures is not enabled on this key. Tick 'Enable Futures' on Binance, then press Enter."
    pause; continue
  fi
  ok "futures trading enabled"
  break
done

# Futures account settings the bot needs
d=$(bapi GET fapi.binance.com /fapi/v1/positionSide/dual | jq -r '.dualSidePosition')
if [ "$d" = true ]; then
  bapi POST fapi.binance.com /fapi/v1/positionSide/dual "dualSidePosition=false" >/dev/null
  ok "position mode switched to One-way"
else ok "position mode: One-way"; fi
ma=$(bapi GET fapi.binance.com /fapi/v1/multiAssetsMargin | jq -r '.multiAssetsMargin')
if [ "$ma" = true ]; then
  bapi POST fapi.binance.com /fapi/v1/multiAssetsMargin "multiAssetsMargin=false" >/dev/null
  ok "Multi-Assets mode switched off"
else ok "Multi-Assets mode: off"; fi
bal=$(bapi GET fapi.binance.com /fapi/v2/balance | jq -r '.[] | select(.asset=="USDT") | .balance' 2>/dev/null)
bal=${bal:-0}
ok "USDT in your Futures wallet: $bal"
if awk "BEGIN{exit !($bal < 50)}"; then
  warn "That is very little. Before real trading, move USDT: Binance -> Wallet -> Transfer -> Spot -> USDⓈ-M Futures."
  warn "Paper trading (next steps) works without any money."
fi

# ------------------------------------------------------------------ save keys
CP=""; [ -f "$PRIV" ] && CP=$(jq -r '.intel.cryptopanic_token // ""' "$PRIV" 2>/dev/null)
jq -n --arg k "$BKEY" --arg s "$BSECRET" --arg t "$TG" --arg c "$CHAT" --arg cp "$CP" \
  '{exchange:{key:$k,secret:$s}, telegram:{enabled:true,token:$t,chat_id:$c},
    intel:{cryptopanic_token:$cp,coingecko_demo_key:""}}' > "$PRIV.tmp" && mv "$PRIV.tmp" "$PRIV"
[ -f user_data/config.futures.private.json ] || echo '{}' > user_data/config.futures.private.json
chmod 600 "$PRIV" user_data/config.futures.private.json
chown -R 1000:1000 user_data
sed -i 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=futures/' .env
ok "keys saved on this server only ($BOT_DIR/$PRIV, readable by its owner only)"

# ------------------------------------------------------------------ 5. risk mode
bold "Step 5 of 7: how much risk?"
cat <<'EOF'
  Backtest, Dec 2022 - Dec 2026, starting with 100 USDT (real past prices, fees included):

     mode         coins   risk per trade   after 4 years   deepest drop   typical month
     1) steady     10          1%             226 USDT         -20%        100 (95 to 116)
     2) bold       20        1 - 3%           473 USDT         -37%        101 (87 to 137)
     3) max        70       10 - 20%         0.70 USDT         -99%         95 (37 to 239)

  Past results are no promise. Change it any time:  sudo bash scripts/stage.sh dry bold
EOF
cur=$(grep '^PROFILE=' .env 2>/dev/null | cut -d= -f2)
case "$cur" in steady) def=1;; max) def=3;; *) def=2;; esac
while true; do
  case "$(ask "Type 1, 2 or 3 (Enter = $def):")" in
    1) MODE=steady;; 2) MODE=bold;; 3) MODE=max;; "") MODE=$(echo steady bold max | cut -d' ' -f$def);;
    *) continue;;
  esac
  break
done
ok "risk mode: $MODE"
[ "$MODE" = max ] && warn "MAX lost almost everything in the backtest. Watch it with paper money first."
case "$MODE" in steady) EXPECT="+80% to +160%";; bold) EXPECT="+200% to +500%";; max) EXPECT="around -99%";; esac

# ------------------------------------------------------------------ 6. verify strategy
bold "Step 6 of 7: verify the strategy on this server (4-year backtest, 10-40 minutes)"
if [ "$(ask 'Run it now? Recommended. [Y/n]')" != n ]; then
  echo "  Downloading 4 years of Binance data and testing. Go get a coffee..."
  mkdir -p user_data/logs
  if bash scripts/backtest_futures.sh 20221225- "$MODE" > user_data/logs/verify_backtest.log 2>&1; then
    res=$(grep -E "Total profit %|Max % of account underwater  " user_data/logs/verify_backtest.log | head -2 | sed 's/│//g;s/  */ /g')
    ok "backtest finished:"; echo "$res" | sed 's/^/     /'
    echo "  Expected for $MODE: total profit $EXPECT over 4 years."
    curl -s -m 15 "https://api.telegram.org/bot$TG/sendMessage" --data-urlencode "chat_id=$CHAT" \
      --data-urlencode "text=Backtest on your server:$(echo; echo "$res")" >/dev/null
  else
    warn "backtest failed (see user_data/logs/verify_backtest.log). The bot can still start; send me that file's last lines."
  fi
fi

# ------------------------------------------------------------------ 7. start paper trading
bold "Step 7 of 7: start the bot with PAPER money (no real orders)"
mkdir -p user_data/logs
bash scripts/stage.sh dry "$MODE" > user_data/logs/stage.log 2>&1 || { fail "start failed:"; tail -n 20 user_data/logs/stage.log; exit 1; }
echo "  Starting containers, waiting 90 seconds..."; sleep 90
docker compose ps --format '{{.Service}}: {{.Status}}' | sed 's/^/     /'
if docker compose ps --format '{{.Service}} {{.Status}}' | grep -q '^freqtrade-futures Up'; then
  ok "futures bot is running (paper money, 100 USDT pretend wallet)"
else
  fail "futures bot is not running. Last log lines:"; docker compose logs --tail 25 freqtrade-futures
  exit 1
fi

bold "All set."
cat <<EOF
  The bot now paper-trades by itself 24/7 and restarts automatically after crashes or reboots.
  On your phone, in Telegram, send your bot:  /status   /profit   /daily   /help

  NEXT (after 1-2 weeks of paper trading, if Telegram works and there were no errors):
    1. Move a small amount of USDT to your Futures wallet (Binance -> Transfer -> USDⓈ-M Futures).
    2. Log in again and run:   sudo bash $BOT_DIR/scripts/stage.sh tiny     (real orders, max 100 USDT)
    3. After 24h+ and at least one real trade with a Stop order visible on Binance:
                               sudo bash $BOT_DIR/scripts/stage.sh full

  Health check any time:       sudo bash $BOT_DIR/scripts/status.sh
  Emergency stop (Telegram):   /stop    and to close all trades:  /forceexit all
EOF
