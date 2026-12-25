"""Settings for the intel service.

Read from the same files Freqtrade uses, so there is one place to configure everything:
  user_data/config.json          -> "intel" section (non-secret knobs)
  user_data/config.profile-<PROFILE>.json -> "intel" section of the futures bot's risk mode
  user_data/config.private.json  -> "intel": {"cryptopanic_token": "..."} (secret)
Anything not set falls back to DEFAULTS below.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

from .state import read_json

DEFAULTS: dict[str, Any] = {
    "stake_currency": "USDT",
    # Public market-data endpoint (no key needed, works in every Binance region).
    "binance_public_api": "https://data-api.binance.vision/api/v3",
    "coingecko_api": "https://api.coingecko.com/api/v3",
    "coingecko_demo_key": "",  # optional free "demo" key from coingecko.com -> higher rate limit
    "http_timeout": 30,
    "user_agent": "spot-bot-intel/1.0",
    "fundamentals": {
        "refresh_hours": 24,
        "coingecko_pages": 2,  # 250 coins per page, ranked by market cap
        "min_market_cap_usd": 300_000_000,
        "min_cg_volume_usd": 20_000_000,  # 24h volume across all exchanges
        "min_binance_quote_volume": 5_000_000,  # 24h USDT volume on Binance itself
        # circulating / max (or total) supply. Low ratio = lots of tokens still to be
        # unlocked -> recurring sell pressure. Free proxy for "big upcoming unlocks".
        "min_circulating_ratio": 0.5,
        "max_pairs": 30,
        # futures bot: rank by 1-year median volume; Freqtrade then keeps the first 10/20/70 with a perpetual.
        # strict: only coins that pass all filters above. Not strict (modes that need more coins): every
        # tradable coin except stablecoins, wrapped tokens, the blacklist and coins with a big unlock ahead.
        "futures_strict": True,
        "futures_candidates": 300,
        "futures_max_pairs": 14,
        "always_include": ["BTC", "ETH"],
        "blacklist": ["PAXG", "XAUT", "WBTC", "WBETH", "BETH", "STETH", "WSTETH", "BTCB", "CBBTC"],
        "unlocks_file": "unlocks.json",  # manual calendar in user_data/, see README
        "unlock_block_days": 14,
        "unlock_min_pct": 1.0,  # % of circulating supply that counts as "big"
        "fallback_pairs": [
            "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT", "DOGE/USDT",
            "ADA/USDT", "LINK/USDT", "AVAX/USDT", "LTC/USDT", "TRX/USDT", "BCH/USDT",
        ],
    },
    "news": {
        "interval_minutes": 10,
        "cryptopanic_token": "",
        "cryptopanic_url": "https://cryptopanic.com/api/developer/v2/posts/",
        # Free CryptoPanic plans have a small monthly quota: poll it less often.
        "cryptopanic_interval_minutes": 60,
        "rss_feeds": {
            "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
            "cointelegraph": "https://cointelegraph.com/rss",
            "decrypt": "https://decrypt.co/feed",
        },
        # Binance's own delisting announcements (catalog 161) - the most important
        # "bad news" source for a Binance-only bot.
        "binance_announcements": True,
        "binance_announcements_url": (
            "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
            "?type=1&catalogId=161&pageNo=1&pageSize=20"
        ),
        "half_life_hours": 12,
        "lookback_hours": 72,
        "block_threshold": -3.0,  # decayed coin score at/below this blocks new buys
        "boost_threshold": 3.0,  # decayed coin score at/above this strengthens buys
        "exit_headline_score": -6.0,  # a single severe headline at/below this -> sell
        "exit_window_hours": 24,
        "global_block_hours": 12,  # exchange-level bad news (e.g. "Binance hacked")
        "keep_days": 7,
    },
}


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def load_settings(user_data_dir: str | os.PathLike | None = None) -> dict[str, Any]:
    ud = Path(user_data_dir or os.environ.get("USER_DATA_DIR", "/freqtrade/user_data"))
    cfg = copy.deepcopy(DEFAULTS)
    main = read_json(ud / "config.json", {}) or {}
    profile = os.environ.get("PROFILE") or "steady"  # risk mode of the futures bot
    mode = read_json(ud / f"config.profile-{profile}.json", {}) or {}
    private = read_json(ud / "config.private.json", {}) or {}
    cfg["stake_currency"] = main.get("stake_currency", cfg["stake_currency"])
    cfg = deep_merge(cfg, main.get("intel", {}))
    cfg = deep_merge(cfg, mode.get("intel", {}))
    cfg = deep_merge(cfg, private.get("intel", {}))
    cfg["profile"] = profile
    cfg["user_data_dir"] = str(ud)
    cfg["output_dir"] = str(ud / "intel")
    return cfg
