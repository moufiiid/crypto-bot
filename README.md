# Crypto bots: Freqtrade + news + fundamentals for Binance

Two fully automated bots that share one news/fundamentals service. They run on a ~€5/month cloud
server and are controlled from your phone via Telegram. They run on their own with no AI in the loop,
so they cost nothing per decision.

| Bot | Market | Direction | 2-year backtest (Dec 2024 – Dec 2026) | Recommended |
|---|---|---|---|---|
| **TrendFuturesStrategy** | Binance USDⓈ-M **futures**, isolated margin, **1× leverage** | **long + short** | **+38% to +80%** (median +44%) in Freqtrade's own engine, profitable in both test years, max drawdown ~20% | **yes** |
| HybridSpotStrategy | Binance **spot** | long only | −41% (coins −70%) | only if you can't use futures |

> ⚠️ **No strategy is profitable in every market.** The futures bot made money in both test years,
> but the result swings a lot with small changes (start date, fills), and it had losing stretches of
> −10% to −20%. Read section 10
> ("Futures bot") and section 2 before you put money in. Only trade money you can afford to lose.

**Choosing bots:** in `.env`, set `COMPOSE_PROFILES=futures` (default), `spot`, or `spot,futures`.

---

## 1. How it works

```
                  ┌──────────────── intel container (python -m intel.run) ───────────────┐
 CoinGecko ──────►│ fundamentals.py  daily: mcap ≥ $300M, volume, Binance liquidity,     │──► user_data/intel/pairlist.json
 Binance API ────►│                  supply-unlock risk, manual unlock calendar          │──► coins.json / fundamentals_report.json
 CryptoPanic ────►│ news.py          every 10 min: keyword scoring (no AI),               │
 CoinDesk RSS ───►│                  coin matching, time decay → block / exit / boost     │──► user_data/intel/news_state.json
 Cointelegraph ──►│                                                                       │
 Decrypt RSS ────►│                                                                       │
 Binance delist ─►└───────────────────────────────────────────────────────────────────────┘
 notices                                                    │ (JSON files on disk)
                  ┌──────────────── freqtrade container ─────▼───────────────────────────┐
 Binance candles ►│ Pairlist: intel whitelist → DelistFilter → AgeFilter(180d) →         │
                  │           Spread/Price filters → top 20 by volume                    │
                  │ HybridSpotStrategy (1h candles):                                     │
                  │   technicals  trend + breakout + volume + volatility + rel. strength │
                  │   safety      BTC crash / BTC volatility spike / BTC daily trend /   │◄─► Telegram (your phone)
                  │               market breadth  → pause new buys                       │
                  │   news        bad → no buys + sell; good → accept weaker breakout     │
                  │   risk        ATR stop, break-even, trailing, daily loss limit       │
                  └──────────────────────────────────────────────────────────────────────┘
```

The **futures bot** (`freqtrade-futures` container, `TrendFuturesStrategy`, 4h candles) reads the same intel files. It can go long *and* short; see section 10.

Spot bot details:

| Layer | What exactly | Where |
|---|---|---|
| **Trend** | 1h close > EMA200, EMA50 > EMA200, 4h close > 4h EMA50 and 4h EMA50 rising | strategy |
| **Breakout** | close above the highest high of the previous 24 hours | strategy |
| **Volume** | candle volume > 1.5× its 24h average (1.15× if there is good news) | strategy |
| **Volatility** | ATR% between 0.4% and 4%, and < 2.5× its own 14-day median | strategy |
| **Quality** | ADX > 20, RSI < 78, price < 3 ATR above EMA20, coin beat BTC over 7 days | strategy |
| **Market safety switch** | no new buys if BTC −5% in 24h, −3% in 4h, BTC volatility > 2.2× normal, BTC daily close < daily EMA50, or < 60% of coins above their EMA200 | strategy |
| **Fundamentals** | market cap ≥ $300M, 24h volume ≥ $20M, Binance volume ≥ 5M USDT, ≥ 50% of max supply circulating (a free stand-in for "big future unlocks"), manual unlock calendar, no stablecoins or wrapped tokens, ≥ 180 days on Binance, Binance delisting schedule | intel + pairlist |
| **News** | headlines scored by keyword rules. A coin is **blocked** if its time-decayed score ≤ −3. It is **sold** if a severe headline (hack, exploit, delisting, insolvency, SEC lawsuit, lawsuit, withdrawals halted, rug pull, depeg) scores ≤ −6 in the last 24h. It gets a **boost** at score ≥ +3. Bad news about Binance itself pauses all buys for 12h | intel + strategy |
| **Risk** | stop = 2.5×ATR (clamped 3–12%), placed **on Binance** (survives server outages). Break-even after +1R, trailing 3×ATR after +2R. Size = 10% risk ÷ stop distance, capped at 1/3 of the account. Daily loss limit 20%. Max 3 trades. After a stop-loss, that coin is paused for 12h | strategy |

### About the risk settings (please read)
* **"10% risk per trade"** is implemented as requested, but on spot without leverage it is
  almost always capped. With a typical 4–5% stop, risking 10% would need a position of
  200–250% of your account, and spot can't do that. The size is capped at 1/3 of the account
  (so 3 trades fit), so the **real risk per trade is about 1.5% of the account** (⅓ × ~4.5%).
  That is a good thing. If you raise `max_position_fraction`, you take bigger risks,
  not better ones.
* **20% daily loss limit** means a bad day can still cost a fifth of the account. Professionals
  use 2–5%. You can lower `daily_loss_limit` in `user_data/config.json` at any time.
* Stops on Binance are stop-limit orders. In a crash, the price can gap through them, so the loss can be larger than planned.

---

## 2. Backtest results (honest numbers)

**Setup:** Freqtrade 2026.11, 24 liquid Binance USDT pairs, 1h candles, 500 USDT start, max 3 trades,
protections on. **Costs: 0.2% per side = 0.1% Binance fee + 0.1% slippage allowance (0.4% per round trip).**
Data was split *before* any tuning: **dev year** Dec 2024–Nov 2025 (used for all design decisions),
**holdout year** Dec 2025–Dec 2026 (tested once at the end, never used for decisions).

### Final strategy (the one shipped)
| Period | Bot | Trades | Win % | Profit factor | Max drawdown | Coins (avg) | BTC buy & hold |
|---|---|---|---|---|---|---|---|
| Dev year (Dec 24 – Nov 25) | **−19.8%** | 194 | 45% | 0.83 | 34% | −44% | −7% |
| Holdout year (Dec 25 – Dec 26) | **−26.9%** | 122 | 41% | 0.58 | 27% | −48% | −46% |
| **Full 2 years** | **−41.4%** | 316 | 44% | 0.76 | 48% | −70% | −52% |
| Full 2 years, fee only (no slippage) | −32.4% | 316 | — | 0.81 | 41% | | |

How trades ended (full 2 years): 142 trailing stop (avg **+3.3%**), 122 stop-loss (avg **−4.3%**),
52 trend-break exit (avg −1.6%). The real risk per losing trade was about **1.4% of the account**.
The safety switch kept the bot **completely out** of the market in Mar 2025, Nov–Dec 2025, Feb 2026,
Jun 2026 and Nov 2026, and it is in cash today (BTC far below its daily EMA50; 0 of 24 coins in uptrends).

### What this means, plainly
* **The bot lost money in both years.** It lost much less than holding the coins (−41% vs −70%),
  because the safety switch kept it in cash during most crashes. But "losing less" is not an edge. Over these
  two years (a bear market for altcoins, with BTC −52%), a long-only breakout strategy had **no
  positive expectancy** after costs. In my research, breakout entries beat random entries in
  the same market conditions by only ~0.1% per trade, less than the 0.4% round-trip cost.
* It *can* make money in a sustained bull market (July 2025: +75 USDT in one month). Expect long
  stretches of no trades and slow bleeding in choppy markets.
* **Costs matter:** 316 trades × ~131 USDT × 0.4% ≈ **166 USDT** of fees + slippage over 2 years, a third
  of the starting balance. Paying fees in BNB (25% discount) is a free improvement.

### What I tried and rejected (so you don't have to)
| Variant | Result | Decision |
|---|---|---|
| First version (BTC 4h trend filter, no breadth filter) | −60.8% over 2y, 475 trades, 65% drawdown | replaced |
| + BTC **daily** trend filter + **market breadth ≥ 60%** | −41.4% over 2y | **kept** (fewer, better trades) |
| 4h candles instead of 1h; 3-day / 7-day breakouts; wider stops | worse on dev year | rejected |
| "Buy the dip in an uptrend" entries | ~break-even on dev year | not added (no edge) |
| Coin's own daily trend filter | worse on dev year | rejected |
| **Hyperopt** (200 epochs) on dev year | dev **+12.6%** → holdout **−33.2%** | **rejected: classic overfitting** |

### What the backtest cannot show
* **News and fundamentals layers are not in the backtest.** There is no free historical archive of headlines
  or daily CoinGecko snapshots. They are tested with unit tests and a live run, not a backtest. They
  mainly cut losses from hacks and delistings, which are rare but large.
* **Survivorship bias:** the backtest uses 24 coins that are still big today, which flatters the results.
* Stop-limit orders on Binance can be skipped in very fast crashes. That is not modelled beyond the 0.1% slippage allowance.

### Integrity checks run
* `freqtrade lookahead-analysis`: 0 biased entry signals, 0 biased exit signals. The only flagged
  indicator is market breadth, because that tool reloads each pair alone. A dedicated unit test
  (`test_breadth_is_causal`) proves breadth never uses future candles.
* `freqtrade recursive-analysis`: indicators stable with 400 startup candles (max 0.05% deviation).
* 63 unit tests (news scoring, coin matching, CryptoPanic/RSS/Binance parsing, fundamentals filters,
  fallbacks, position sizing, stops, daily loss limit, news block/exit, stale-feed handling).
* Live end-to-end: both Docker containers ran in dry-run against real Binance, CoinGecko and RSS data.
  The intel service built a 27-coin whitelist, Freqtrade's pairlist chain reduced it to 20, and the strategy
  analysed all pairs every loop with no errors.

### My recommendation
Follow the staged start (dry → tiny 24h). Then **stay small** (an amount you are fully prepared to lose)
until it shows a profit over at least a few months live. Lower `daily_loss_limit` to 0.05–0.10.
Re-run `scripts/backtest.sh` every few months and ask for a review.

---

## 3. What it costs

| Item | Cost |
|---|---|
| Server: Hetzner CX22 (2 vCPU, 4 GB) or CAX11 (ARM) | ~€4–6 / month |
| …or DigitalOcean Basic droplet 1 GB | ~$6 / month |
| …or Oracle Cloud "Always Free" ARM VM | free (but sign-up often fails, and idle VMs can be reclaimed) |
| CoinGecko, Binance market data, RSS feeds, Telegram | free |
| CryptoPanic | free "Developer" plan (optional, small monthly quota) |
| Binance spot trading fee | 0.1% per order (0.075% if you pay fees with BNB) |
| Binance futures trading fee | 0.05% taker / 0.02% maker per order, plus funding every 8h (paid or received) |

---

## 4. Step-by-step setup (≈ 45 minutes)

### Easy way (recommended): the setup assistant
You only do the parts that need *you*: accounts, money and keys. One command does everything else.
1. **Create a server:** Hetzner → New server → **Ubuntu 24.04**, location **Germany or Finland**, type CX22. Hetzner emails you the root password.
2. **Log in:** on Windows, open *PowerShell*; on Mac, open *Terminal*. Type `ssh root@YOUR_SERVER_IP` and enter the password.
3. **Paste this one line** (right-click pastes in PowerShell) and press Enter:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/moufiiid/crypto-bot/main/scripts/install.sh | bash
   ```
4. **Answer its questions.** It walks you through creating the Telegram bot and the Binance key, and checks the key is safe (it refuses keys with withdrawals enabled). It then verifies the strategy with a 2-year backtest and starts paper trading. Your keys are typed only on the server, hidden as you type.

You can run the assistant again any time with `sudo bash /opt/crypto-bot/scripts/wizard.sh`. The manual steps below do the same thing by hand.

### Step 1: choose a server region where Binance works
Binance blocks its API from some countries (USA, among others; you get HTTP **451**).
**Pick Germany or Finland** (Hetzner: Falkenstein / Nuremberg / Helsinki; DigitalOcean: Frankfurt;
Oracle: Frankfurt). Do **not** pick US regions.
You personally must also be allowed to use Binance.com where you live. The server location
does not change your account's terms.

### Step 2: create the server
1. Sign up at hetzner.com (or digitalocean.com).
2. Create a server: **Ubuntu 24.04**, location Germany or Finland, smallest type (CX22 / CAX11).
3. Under "SSH key", add your public key (on your computer: `ssh-keygen -t ed25519`, then paste the content of `~/.ssh/id_ed25519.pub`). This is safer than a password.
4. Note the server's **IPv4 address**.

### Step 3: copy the bot to the server
On your computer, in the folder that contains `crypto-bot/`:
```bash
scp -r crypto-bot root@YOUR_SERVER_IP:/opt/
```
(On Oracle Cloud the user is `ubuntu` instead of `root`. Use `sudo` in the commands below.)

### Step 4: install everything (one command)
```bash
ssh root@YOUR_SERVER_IP
```
```bash
cd /opt/crypto-bot && sudo bash scripts/setup_server.sh
```
This installs Docker, turns on automatic security updates and a firewall (no open ports except SSH),
adds swap and time sync, and **makes Docker start on every boot**. At the end it prints your server IP.

Check that Binance is reachable from the server (`200` = good, `451` = wrong region):
```bash
curl -s -o /dev/null -w "%{http_code}\n" https://api.binance.com/api/v3/ping
```

### Step 5: create the Binance API key (safe settings)
1. Binance website → profile icon → **Account → API Management → Create API → System generated**.
2. Label it `freqtrade`, then confirm with 2FA.
3. Click **Edit restrictions**. Set **IP access restrictions → "Restrict access to trusted IPs only"** →
   paste your server IP → Confirm (do this first; Binance unlocks some trading permissions only on IP-restricted keys). Then set:
   * ✅ **Enable Reading**
   * ✅ **Enable Futures**: only if you run the futures bot. You must first open a Futures account
     (Binance app → Futures → Open, short quiz). Futures is not available in every country; if you
     can't open it, run the spot bot only.
   * ✅ **Enable Spot & Margin Trading**: only if you run the spot bot (**never activate a Margin account**)
   * ❌ Enable Withdrawals: **OFF** (most important: even a stolen key cannot move your coins out)
   * ❌ Margin Loan / Repay / Transfer, Options, Universal Transfer, Symbol whitelist: all **OFF**
4. Copy the **API Key** and **Secret Key**. The secret is shown only once.
   **Never paste keys into a chat, email or screenshot**, including chats with Claude. They go only into the server file in step 7.

### Step 6: create your Telegram bot
1. In Telegram, open **@BotFather** → `/newbot` → choose a name → copy the **token**.
2. Open **@userinfobot** → it replies with your numeric **chat id**.
3. Send any message to your new bot once, so it is allowed to message you.
4. **Running both bots?** Telegram allows one bot program per token, so create a **second** bot in
   BotFather for the futures bot. Then copy `user_data/config.futures.private.example.json` to
   `config.futures.private.json` and paste the second token there. (Running only one bot: skip this.)

Optional free keys:
* **CryptoPanic**: sign up at cryptopanic.com → Developers → API → copy the auth token.
  Free plans have a small monthly quota. Check yours and set
  `intel.news.cryptopanic_interval_minutes` (default 60 = ~720 calls/month) to fit.
* **CoinGecko** demo key (coingecko.com → Developer dashboard) for a higher rate limit. Not required.

### Step 7: put the keys into the server file
```bash
nano /opt/crypto-bot/user_data/config.private.json
```
Replace every `PASTE_..._HERE` value. Leave optional keys as `""`. Save with `Ctrl+O`, `Enter`, `Ctrl+X`.
The setup script already made this file readable only by its owner (`chmod 600`). It is never part of a backup you share.

### Step 8: deposit USDT on Binance
* **Futures bot:** move the USDT you plan to trade into your **USDⓈ-M Futures** wallet
  (Binance → Wallet → Transfer → Spot → USDⓈ-M Futures). Keep the rest in Spot, where the bot can't touch it.
  Leave **Multi-Assets mode OFF** and the default **One-way** position mode (both are Binance defaults).
* **Spot bot:** USDT in your **Spot** wallet.

### Step 9: pick your bot(s), then start in three stages
```bash
cd /opt/crypto-bot
nano .env        # COMPOSE_PROFILES=futures  (or spot, or spot,futures)
```
| Stage | Command | What happens | How long |
|---|---|---|---|
| **A. Plumbing check** | `bash scripts/stage.sh dry` | Fake money with real prices. Checks that Telegram, the intel feeds and the whitelist work. | 30–60 minutes |
| **B. Tiny live** | `bash scripts/stage.sh tiny` | **Real orders**, but the bot uses at most **40 USDT**. Checks real fills and stop orders on Binance. | 24 hours |
| **C. Full size** | `bash scripts/stage.sh full` | Real orders with the whole USDT balance (type `YES` to confirm). | — |

During **A**, check with `bash scripts/status.sh`. You should see `intel` as *healthy*, a list of
pairs, `sources: coindesk ok …`, and the bot log saying `Whitelist with N pairs`. Telegram should
send you a startup message, and `/status` should answer.

During **B**, in the Binance app under *Orders → Open orders* (Spot or Futures), you should see a
**Stop** order for each open trade. That is the on-exchange stop protecting you even if the server dies.
Either bot may make zero trades in 24h; the futures bot trades 4h candles and averages about one trade every 1–2 days. That's normal.
Use `/daily` and `/status` on Telegram to watch it.

### Step 10: daily backup (optional, recommended)
```bash
(crontab -l 2>/dev/null; echo "15 3 * * * cd /opt/crypto-bot && bash scripts/backup.sh") | crontab -
```

---

## 5. Telegram commands (from your phone)
| Command | What it does |
|---|---|
| `/status` | open trades with profit, stop and duration (`/status table` for a compact view) |
| `/profit` | total profit since start · `/daily` · `/weekly` · `/monthly` |
| `/balance` | wallet balance |
| `/performance` | profit per coin |
| `/whitelist` | coins the bot is currently allowed to trade |
| `/locks` | paused coins (stop-loss cool-down, daily loss limit) |
| `/stopentry` | **stop opening new trades** (open ones keep being managed) |
| `/forceexit <id>` or `/forceexit all` | **sell a trade now** (market order) |
| `/stop` | stop the bot completely (stop orders already on Binance stay in place) · `/start` resumes |
| `/reload_config` | reload config after editing `config.json` |
| `/logs` | last log lines · `/help` lists all commands |

Emergency, e.g. phone lost or something looks wrong: on the Binance website, **delete the API key**. The bot can't trade any more,
your funds stay put, and existing stop orders remain on Binance.

---

## 6. Day-to-day
* **Health check:** `bash scripts/status.sh` (stage, containers, whitelist, news flags, last log lines).
* **Logs:** `docker compose logs -f freqtrade-futures` / `docker compose logs -f freqtrade` / `docker compose logs -f intel`
* **Change settings:** edit `user_data/config.json` (sections `hybrid` and `intel`), then
  `docker compose restart`.
* **Token unlocks:** once a week, check a free unlock calendar (tokenomist.ai or cryptorank.io → Token Unlock)
  and add big unlocks for your whitelist coins to `user_data/unlocks.json`. The coin is removed
  from trading 14 days before the unlock. (There is no free unlock API any more. DefiLlama's became paid.)
* **Why was coin X skipped?** `jq .coins user_data/intel/fundamentals_report.json`
* **Update the code:** copy the new files over, then `docker compose up -d --build`.
* **Stop everything:** `docker compose down` (stop orders on Binance stay; cancel them in the app if you want).
* **Auto-restart:** both containers restart after a crash (`restart: unless-stopped`), and Docker
  starts on boot, so a server reboot brings the bot back by itself.

### Asking Claude for a review (cheap)
Every few weeks, paste (no keys!) the output of `/profit`, `/performance` and
`bash scripts/status.sh`, or run `bash scripts/backtest.sh` and paste the summary table.

---

## 7. Settings reference (`user_data/config.json`)
| Key | Default | Meaning |
|---|---|---|
| `max_open_trades` | 3 | simultaneous positions |
| `hybrid.risk_per_trade` | 0.10 | risk budget per trade (see "About the risk settings") |
| `hybrid.max_position_fraction` | 0.333 | max share of the account in one coin |
| `hybrid.daily_loss_limit` | 0.20 | realised loss today that stops new buys until 00:00 UTC |
| `hybrid.btc_drop_24h` / `btc_drop_4h` | 0.05 / 0.03 | BTC crash pause |
| `hybrid.btc_vol_spike` | 2.2 | BTC volatility pause (× its 14-day median) |
| `hybrid.btc_regime_filter` | true | require BTC daily close above daily EMA50 |
| `hybrid.breadth_min` | 0.6 | require 60% of coins above their EMA200 |
| `hybrid.news_enabled` | true | news filters on/off |
| `hybrid.news_block_when_stale` | false | stop buying when news data is > 2h old |
| `intel.fundamentals.*` | see file | market cap / volume / supply thresholds, max pairs |
| `intel.news.block_threshold` / `boost_threshold` / `exit_headline_score` | −3 / +3 / −6 | news sensitivity |

**Futures bot** (`user_data/config.futures.json`):

| Key | Default | Meaning |
|---|---|---|
| `futures_bot.leverage` | 1 | leverage used (keep 1 until you have months of live results) |
| `futures_bot.max_leverage` | 3 | hard ceiling, also capped by the exchange |
| `futures_bot.risk_per_trade` | 0.02 | account share lost if the initial stop is hit |
| `futures_bot.max_position_fraction` | 0.333 | max margin in one position |
| `futures_bot.daily_loss_limit` | 0.10 | realised loss today that pauses both sides until 00:00 UTC |
| `futures_bot.news_enabled` / `news_block_when_stale` | true / false | news filters per direction |
| `.env` `COMPOSE_PROFILES` | futures | which bots run: `futures`, `spot` or `spot,futures` |

Keyword rules live in `intel/keywords.py`. Each rule is a readable regex plus a weight.

---

## 8. Troubleshooting
| Symptom | Fix |
|---|---|
| `451` / "Service unavailable from a restricted location" | the server region is blocked by Binance: recreate the server in Germany/Finland |
| `Invalid API-key, IP, or permissions` | IP whitelist on Binance ≠ server IP, or Spot trading not enabled on the key |
| `Timestamp for this request is outside of the recvWindow` | `sudo timedatectl set-ntp true` |
| `Permission denied` on user_data | `sudo chown -R 1000:1000 /opt/crypto-bot/user_data` |
| Telegram silent | wrong chat_id, or you never messaged your bot. Check `docker compose logs freqtrade \| grep -i telegram` |
| "News feed is stale" message | `docker compose logs intel`. A source may be down. The bot keeps trading on technicals only |
| Futures permission missing on the API key | add the IP restriction first, and check that Futures is enabled and allowed in your account's country |
| `Position side does not match` / multi-asset errors | Binance → Futures → ⚙ Preferences: **Position Mode = One-way**, **Multi-Assets Mode = off** |
| One of the two bots ignores Telegram commands | both bots use the same Telegram token. Each bot needs its own (`config.futures.private.json`) |
| Futures bot: `Insufficient balance` | move USDT from the Spot wallet to the USDⓈ-M Futures wallet |
| No trades for days | normal when BTC is below its daily EMA50 or the market is weak. Check the log for `breadth` / the BTC trend |

---

## 9. Files
```
crypto-bot/
├── docker-compose.yml          intel + spot bot + futures bot (profiles), auto-restart
├── Dockerfile                  freqtradeorg/freqtrade:2026.11 + feedparser + intel/
├── .env.example                STAGE=dry|tiny|full, COMPOSE_PROFILES=futures|spot
├── intel/                      news + fundamentals service (plain Python)
│   ├── run.py                  scheduler loop + heartbeat
│   ├── fundamentals.py         CoinGecko + Binance → whitelist
│   ├── news.py                 feeds → scored headlines → news_state.json
│   ├── keywords.py             keyword rules and weights
│   ├── coins.py                headline → coin matching
│   └── settings.py / state.py
├── user_data/
│   ├── strategies/HybridSpotStrategy.py   spot bot (long only)
│   ├── strategies/TrendFuturesStrategy.py futures bot (long + short)
│   ├── config.json             all non-secret settings
│   ├── config.private.example.json   template for keys (copy → config.private.json)
│   ├── config.futures.json     futures bot settings
│   ├── config.futures.private.example.json   second Telegram bot (when running both)
│   ├── config.futures.backtest.json   futures backtest overlay
│   ├── config.stage-{dry,tiny,full}.json
│   ├── config.backtest.json    backtest overlay (static 24-coin list)
│   ├── unlocks.json            manual token-unlock calendar
│   └── intel/pairlist.json, pairlist_futures.json   bootstrap whitelists (overwritten daily)
├── results/                    final backtest exports + full text report
│   └── forward_week_2026-12-16/  forward-week test + Freqtrade-engine re-check (REPORT.md + CSVs)
├── scripts/                    setup_server, stage, status, backtest, backtest_futures, backup
└── tests/                      pytest suite (news, coins, fundamentals, both strategies)
```
Run the tests (on any machine with Python + freqtrade installed): `python -m pytest tests -q`

---

## 10. Futures bot (long + short)

You asked for a system that can also **short** and that holds up in any market cycle. Spot trading on Binance cannot short. So this second bot trades **Binance USDⓈ-M perpetual futures** with isolated margin. It can buy (long) in uptrends and sell short in downtrends. It is the bot I recommend.

### How it works
* **Timeframe:** 4-hour candles. It averages about 1 trade every 1–2 days across the whole coin list.
* **Long:** the price closes above its 60-candle high, *and* it is above a rising EMA100, *and* BTC's daily close is above its daily EMA50 (a bull regime).
* **Short:** the price closes below its 60-candle low, *and* it is below a falling EMA100. This works in any BTC regime: breakdowns in a bull market also paid off in testing.
* **Volatility filter:** no entries when ATR is more than 3× its normal level, because spikes produce false breakouts.
* **Exit:** a 30-candle channel in the other direction, *or* the stop. The stop starts 3×ATR from entry (clamped between 2% and 25%). It then trails 3×ATR behind the best price and never loosens. The stop is placed **on the exchange**, so it still works if the server goes down.
* **Size:** 2% of the account at risk per trade. At most 1/3 of the account goes into one position, with a maximum of 3 positions.
* **Leverage:** 1x by default. The hard ceiling in code is 3x.
* **News, per direction:**
  * bad news blocks or closes **longs** and allows shorts;
  * strong good news blocks or closes **shorts**;
  * an exchange-level event (a Binance hack, for example) blocks both sides.
* **Daily loss limit:** 10%. It pauses both sides until 00:00 UTC.
* **Coin list:** the same whitelist as the spot bot (fundamentals + delisting filter), written as `pairlist_futures.json`.

### Results (honest, re-checked 2026-12-16)
These numbers come from **Freqtrade's own backtesting engine**, run offline on Binance's official futures archive.
* **Detail candles:** 5-minute candles inside each 4h candle, so the trailing stop is simulated almost the way the live bot moves it (about once a minute).
* **Costs included:** 0.1% per side (0.05% taker fee + 0.05% slippage) and real funding payments.
* **Settings:** 500 USDT start, max 3 positions, 2% risk, 1x leverage, the same 24 coins.
* Full data and analysis: `results/forward_week_2026-12-16/REPORT.md`.

| Test | Result | Profit factor | Max drawdown |
|---|---|---|---|
| Year 1 (Dec 2024 – Nov 2025) | **+38%** | 1.25 | 16% |
| Year 2 (Dec 2025 – Dec 2026, holdout) | **+26%** (+13% with 15m detail) | 1.17 | 20% |
| Both years, 8 different start dates (Dec 1–17, 2024) | **+38% to +80%, median +44%** | 1.13–1.22 | 20–21% |
| **Forward week Dec 7–15, 2026** (data that did not exist when the bot was built) | **+0.75%** (1 short; BTC −4.6%, coins −5.8%) | | 0% |

For comparison, over the same two years spot coins fell about 70% and BTC fell 52%. In the Dec 1 run, 17 of 25 months were positive. The worst months were −11.5% (Oct 2026) and −9.2% (Apr 2026).

**What this means:**
* **Shorts carry the strategy.** They made money in every run (+184 to +253 USDT on 500). Longs ranged from +5 to +145 USDT.
* **The result is very sensitive to small changes.** Moving the start date by 2 days changed the 2-year profit from +80% to +45%. Treat +40% over 2 years as a realistic central case, not +80%.
* **Costs are large:** about 174 USDT of fees and 38 USDT of funding over 2 years on a 500 USDT account.
* **My earlier figures (+59.1%, year 2 +3.8%) came from my own simplified simulator.** Freqtrade's engine with 5m detail gives a similar 2-year result, a better year 2, and a smaller drawdown. Without detail candles, Freqtrade shows −50% (see the warning below).
* Expect losing streaks of several weeks, and some losing months in a row.
* 2x leverage (simulator) roughly doubled profits and drawdowns. **Stay at 1x** until you have months of live results.

### What I tried and rejected
* **Market-neutral rotation** (long the strongest coins, short the weakest): −40% in year 1.
* **Shorts only, or no BTC filter at all:** both lost money in year 2.
* **Extra momentum/volume filters:** they looked better on year 1 but scored −17.6% on year 2. That is overfitting, so they were dropped.
* **Robustness check (simulator):** I tested 8 variations of the shipped design (different channel lengths, EMA lengths and stop distances). All of them were profitable in **both** years. This suggests the result is not a lucky parameter pick.
* **Entries only at the 4h candle open** (`ignore_buying_expired_candle_after`, tested Dec 2026): it would stop the bot from re-entering old signals after a stop-out during a crash. It was worse in all 8 start-date runs (median +28% vs +44%), so it was not adopted.
* **The 30-candle channel exit** never triggers in practice: the trailing stop always closes the trade first. It is kept as a harmless backup.

### Disclosure
During research I found a bug in my simulator: shorts were never filtered by BTC's trend, even though I intended them to be. The numbers above come from that unfiltered version. The version that filters shorts by BTC's trend did worse, so I shipped the logic that was actually tested.

A parity check confirms the shipped strategy matches the simulation: 100% of short signals and 98% of long signals are identical.

In December 2026 I re-ran everything in Freqtrade's own engine (see Results). The simulator had checked the stop *before* moving it up within each 4h candle, which is optimistic. Freqtrade does the opposite, which is pessimistic. With 5-minute detail candles both effects become small. The engine's 2-year median (+44%) is lower than the simulator's +59%, but its drawdown is smaller (about 20% instead of 27%).

### Risks specific to futures
* **Liquidation:** at 1x with isolated margin and a stop of at most 25%, a liquidation is practically impossible on a long. On a short it needs a +100% spike. At 3x, a liquidation sits about 33% away. Never raise leverage after a loss.
* **Funding:** you pay or receive funding every 8 hours. It is included in the backtest, but it can turn sharply against you in euphoric markets.
* **Availability:** Binance futures are **not available to residents of some countries**. Check this for *your account's* country, not only the server's. If the Futures option never appears in your Binance account, this is the likely reason.
* **The result is not a guarantee:** no strategy is profitable in every cycle. Sideways, choppy markets are the worst case for trend-following.

### Run the full Freqtrade futures backtest on your server
I ran Freqtrade's backtest offline on archived data. A **dry run** still has to happen on your server, because this sandbox is geo-blocked from Binance futures. Please run the backtest there too, and then a dry run, before using real money:
```bash
bash scripts/backtest_futures.sh            # Dec 2024 → today
bash scripts/backtest_futures.sh 20251201-  # holdout year only
```
The numbers should be close to the table above. Small differences come from Binance's exact order-size steps.

> ⚠️ The script uses **`--timeframe-detail 5m`**. Without it, Freqtrade assumes every 4h candle reached its high before its low. That moves the trailing stop up and then stops the trade out inside the same candle. The same strategy then shows about **−50%**. That is a simulation artifact, not how the live bot behaves.

Choose which bots run in `.env`:
* `COMPOSE_PROFILES=futures`: the futures bot only (recommended).
* `COMPOSE_PROFILES=spot,futures`: both bots. They need **two different Telegram bots**.
* `COMPOSE_PROFILES=spot`: the spot bot only.
