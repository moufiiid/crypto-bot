"""Daily fundamentals filter -> user_data/intel/pairlist.json (read by Freqtrade's
RemotePairList) plus coins.json (ticker -> name, used by the news matcher) and
fundamentals_report.json (why each coin was kept or skipped).

Uses 2-4 free API calls per day: CoinGecko /coins/markets (1-2 pages) and Binance
exchangeInfo + 24h tickers. Listing history (min days on Binance) is enforced by
Freqtrade's AgeFilter in the pairlist chain.
"""
from __future__ import annotations

import logging
import re
import statistics
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from .state import iso, parse_iso, read_json, utcnow, write_json_atomic

log = logging.getLogger("intel.fundamentals")

STABLES = {
    "USDT", "USDC", "FDUSD", "TUSD", "DAI", "USDP", "BUSD", "USDE", "USDS", "PYUSD", "USD1", "RLUSD",
    "EUR", "EURI", "AEUR", "EURC", "USDD", "FRAX", "GUSD", "LUSD", "XUSD", "BFUSD", "USDB", "SUSDE",
    "USDTB", "USD0", "CRVUSD", "GHO", "USDX", "USDF", "TRY", "BRL", "ZAR", "UAH", "BIDR",
}
WRAPPED_NAME = re.compile(r"\b(?:wrapped|staked|bridged|liquid staked|restaked|tokenized)\b", re.I)


def _get(sess: requests.Session, url: str, params: dict | None, timeout: int, retries: int = 3) -> Any:
    for attempt in range(retries):
        r = sess.get(url, params=params, timeout=timeout)
        if r.status_code == 429 and attempt < retries - 1:  # CoinGecko free tier rate limit
            time.sleep(30 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()


def fetch_inputs(cfg: dict) -> tuple[list[dict], list[dict], list[dict]]:
    sess = requests.Session()
    sess.headers["User-Agent"] = cfg.get("user_agent", "spot-bot-intel/1.0")
    if cfg.get("coingecko_demo_key"):
        sess.headers["x-cg-demo-api-key"] = cfg["coingecko_demo_key"]
    timeout = cfg.get("http_timeout", 30)
    markets: list[dict] = []
    for page in range(1, int(cfg["fundamentals"]["coingecko_pages"]) + 1):
        markets += _get(sess, f"{cfg['coingecko_api']}/coins/markets",
                        {"vs_currency": "usd", "order": "market_cap_desc", "per_page": 250, "page": page},
                        timeout)
        time.sleep(3)
    api = cfg["binance_public_api"]
    info = _get(sess, f"{api}/exchangeInfo", {"permissions": "SPOT", "symbolStatus": "TRADING"}, timeout)
    tickers = _get(sess, f"{api}/ticker/24hr", {"type": "MINI"}, timeout)
    return markets, info.get("symbols", []), tickers


def load_unlocks(path: Path) -> list[dict]:
    data = read_json(path, {}) or {}
    return [u for u in data.get("unlocks", []) if isinstance(u, dict) and u.get("symbol") and u.get("date")]


def select_pairs(markets: list[dict], binance_symbols: list[dict], tickers: list[dict],
                 unlocks: list[dict], cfg: dict, now: datetime) -> dict[str, Any]:
    f = cfg["fundamentals"]
    quote = cfg.get("stake_currency", "USDT")
    blacklist = {s.upper() for s in f.get("blacklist", [])}
    always = {s.upper() for s in f.get("always_include", [])}

    tradable = {s["baseAsset"].upper(): s["symbol"] for s in binance_symbols
                if s.get("quoteAsset") == quote and s.get("status", "TRADING") == "TRADING"
                and s.get("isSpotTradingAllowed", True)}
    qvol = {}
    for t in tickers:
        try:
            qvol[t["symbol"]] = float(t.get("quoteVolume") or 0)
        except (TypeError, ValueError):
            continue

    horizon = now + timedelta(days=float(f.get("unlock_block_days", 14)))
    upcoming_unlock: dict[str, str] = {}
    for u in unlocks:
        d = parse_iso(str(u["date"]) if "T" in str(u["date"]) else f"{u['date']}T00:00:00Z")
        pct = float(u.get("pct_of_supply", 100))
        if d and now - timedelta(days=1) <= d <= horizon and pct >= float(f.get("unlock_min_pct", 1.0)):
            upcoming_unlock[u["symbol"].upper()] = f"unlock {u['date']} ({pct}% supply)"

    coins_map: dict[str, str] = {}
    kept: list[tuple[float, str]] = []
    report: dict[str, str] = {}
    seen: set[str] = set()
    usable: list[str] = []  # tradable and not excluded outright, before the quality filters
    for m in markets:  # sorted by market cap desc -> first symbol wins on collisions
        sym = str(m.get("symbol", "")).upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        name = m.get("name") or sym
        if sym in tradable:
            coins_map[sym] = name

        def skip(reason: str) -> None:
            report[sym] = f"skip: {reason}"

        mcap = float(m.get("market_cap") or 0)
        vol = float(m.get("total_volume") or 0)
        circ = float(m.get("circulating_supply") or 0)
        supply_cap = float(m.get("max_supply") or 0) or float(m.get("total_supply") or 0)
        ratio = circ / supply_cap if supply_cap > 0 and circ > 0 else 1.0
        bvol = qvol.get(tradable.get(sym, ""), 0.0)
        price = float(m.get("current_price") or 0)

        if sym not in tradable:
            continue  # not on Binance spot vs our quote currency, nothing to report
        if sym in blacklist:
            skip("blacklist"); continue
        if sym in STABLES or (0.97 <= price <= 1.03 and re.search(r"usd|dollar|stable", f"{sym} {name}", re.I)):
            skip("stablecoin"); continue
        if WRAPPED_NAME.search(name):
            skip("wrapped/staked token"); continue
        if sym in upcoming_unlock:
            skip(upcoming_unlock[sym]); continue
        usable.append(sym)
        if sym not in always:
            if mcap < f["min_market_cap_usd"]:
                skip(f"market cap ${mcap/1e6:.0f}M < ${f['min_market_cap_usd']/1e6:.0f}M"); continue
            if vol < f["min_cg_volume_usd"]:
                skip(f"24h volume ${vol/1e6:.1f}M too low"); continue
            if bvol < f["min_binance_quote_volume"]:
                skip(f"Binance 24h volume {bvol/1e6:.1f}M {quote} too low"); continue
            if ratio < f["min_circulating_ratio"]:
                skip(f"only {ratio:.0%} of supply circulating (unlock/dilution risk)"); continue
        kept.append((bvol, sym))
        report[sym] = f"keep: mcap ${mcap/1e9:.2f}B, binance vol {bvol/1e6:.0f}M, circ {ratio:.0%}"

    kept.sort(reverse=True)
    max_pairs = int(f.get("max_pairs", 30))
    pairs = [f"{s}/{quote}" for _, s in kept[:max_pairs]]
    for _, s in kept[max_pairs:]:
        report[s] = "skip: below top-N by Binance volume"
    return {"pairs": pairs, "coins": coins_map, "report": report, "kept": [s for _, s in kept], "usable": usable}


def _source(cfg: dict) -> str:
    return f"established coins, mode {cfg.get('profile', 'steady')}"


def rank_established(coins: list[str], cfg: dict) -> list[str]:
    """Order coins by their MEDIAN daily Binance volume over the last 365 days (most established first).
    A short hype cannot buy a place, and coins with less than a year of history are left out."""
    f, quote = cfg["fundamentals"], cfg.get("stake_currency", "USDT")
    sess = requests.Session()
    score: dict[str, float] = {}
    for c in coins[:int(f.get("futures_candidates", 300))]:
        rows = _get(sess, f"{cfg['binance_public_api']}/klines",
                    {"symbol": f"{c}{quote}", "interval": "1d", "limit": 366}, cfg.get("http_timeout", 30))
        vols = [float(r[7]) for r in rows[:-1]]  # drop today's unfinished candle
        if len(vols) >= 365:
            score[c] = statistics.median(vols[-365:])
    return sorted(score, key=score.get, reverse=True)


# Low-priced coins trade on Binance USDT-M futures as contracts of 1000 (or 1,000,000) coins.
FUTURES_1000X = {"PEPE": "1000PEPE", "SHIB": "1000SHIB", "BONK": "1000BONK", "FLOKI": "1000FLOKI",
                 "LUNC": "1000LUNC", "XEC": "1000XEC", "SATS": "1000SATS", "RATS": "1000RATS",
                 "CAT": "1000CAT", "CHEEMS": "1000CHEEMS", "MOG": "1000000MOG"}


def write_futures_pairlist(out: Path, pairs: list[str], generated_at: str | None, source: str) -> None:
    """Same coins for the futures bot, in Freqtrade's futures format (BTC/USDT -> BTC/USDT:USDT).
    Coins without a USDT-M perpetual are dropped by Freqtrade's pairlist automatically."""
    fut = []
    for p in pairs:
        if ":" in p:
            fut.append(p)
            continue
        base, quote = p.split("/")
        fut.append(f"{FUTURES_1000X.get(base, base)}/{quote}:{quote}")
    write_json_atomic(out / "pairlist_futures.json", {"pairs": fut, "refresh_period": 3600,
                                                      "generated_at": generated_at, "source": source})


def run_fundamentals(cfg: dict, now: datetime | None = None, force: bool = False) -> list[str] | None:
    out = Path(cfg["output_dir"])
    now = now or utcnow()
    pl_path = out / "pairlist.json"
    existing = read_json(pl_path, {}) or {}
    last = parse_iso(existing.get("generated_at"))
    # a futures list made by an older version (or the bootstrap list) is replaced right away
    fut_src = str((read_json(out / "pairlist_futures.json", {}) or {}).get("source", ""))
    if not force and fut_src.startswith(_source(cfg)) and existing.get("pairs") and last and now - last < timedelta(hours=cfg["fundamentals"]["refresh_hours"]):
        return None
    try:
        markets, symbols, tickers = fetch_inputs(cfg)
        unlocks = load_unlocks(Path(cfg["user_data_dir"]) / cfg["fundamentals"]["unlocks_file"])
        res = select_pairs(markets, symbols, tickers, unlocks, cfg, now)
    except Exception as e:  # noqa: BLE001
        log.error("fundamentals refresh failed: %s: %s", type(e).__name__, e)
        if not existing.get("pairs"):
            fallback = cfg["fundamentals"]["fallback_pairs"]
            log.warning("no previous pairlist, writing fallback list (%d pairs)", len(fallback))
            write_json_atomic(pl_path, {"pairs": fallback, "refresh_period": 3600,
                                        "generated_at": None, "source": "fallback"})
            write_futures_pairlist(out, fallback, None, "fallback")
            if not (out / "coins.json").exists():
                write_json_atomic(out / "coins.json", {p.split("/")[0]: p.split("/")[0] for p in fallback})
        return None
    if len(res["pairs"]) < 3:
        log.error("fundamentals produced only %d pairs - keeping previous list", len(res["pairs"]))
        return None
    write_json_atomic(pl_path, {"pairs": res["pairs"], "refresh_period": 3600,
                                "generated_at": iso(now), "source": "coingecko+binance"})
    try:
        coins = res["kept"] if cfg["fundamentals"].get("futures_strict", True) else res["usable"]
        fut = rank_established(coins, cfg)[:int(cfg["fundamentals"].get("futures_max_pairs", 14))]
        if len(fut) < 5:
            raise ValueError(f"only {len(fut)} established coins")
        write_futures_pairlist(out, [f"{c}/{cfg.get('stake_currency', 'USDT')}" for c in fut], iso(now),
                               _source(cfg))
    except Exception as e:  # noqa: BLE001
        log.error("futures ranking failed, keeping the previous futures list: %s: %s", type(e).__name__, e)
    write_json_atomic(out / "coins.json", res["coins"])
    write_json_atomic(out / "fundamentals_report.json", {"generated_at": iso(now), "coins": res["report"]})
    log.info("fundamentals: %d pairs -> %s", len(res["pairs"]), ", ".join(res["pairs"]))
    return res["pairs"]
