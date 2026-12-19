"""Collect headlines (CryptoPanic, RSS, Binance delist notices), score them, and write
user_data/intel/news_state.json for the strategy.

news_state.json format (read by HybridSpotStrategy):
{
  "generated_at": "2026-01-01T00:00:00Z",
  "global": {"block": false, "until": null, "reasons": []},
  "coins": {"SOL": {"score": -4.1, "block": true, "exit": false, "boost": false,
                    "headlines": ["..."]}},
  "sources": {"coindesk": "ok", "cryptopanic": "error: 403", ...}
}
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable

import requests

from .coins import CoinMatcher
from .keywords import score_headline
from .state import iso, parse_iso, read_json, utcnow, write_json_atomic

log = logging.getLogger("intel.news")


@dataclass
class Headline:
    title: str
    source: str
    published: str  # ISO UTC
    tagged_coins: list[str] = field(default_factory=list)  # coins the source itself tagged
    votes: dict[str, int] = field(default_factory=dict)
    # filled in by score_and_attribute()
    coins: list[str] = field(default_factory=list)
    score: float = 0.0
    categories: list[str] = field(default_factory=list)
    severe: bool = False
    exchange_risk: bool = False

    @property
    def key(self) -> str:
        norm = re.sub(r"[^a-z0-9]+", " ", self.title.lower()).strip()
        return hashlib.sha1(norm.encode()).hexdigest()[:16]


# ----------------------------------------------------------------------------- fetchers
def _session(cfg: dict) -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = cfg.get("user_agent", "spot-bot-intel/1.0")
    return s


def _to_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        ts = value / 1000 if value > 1e11 else value
        return iso(datetime.fromtimestamp(ts, tz=timezone.utc))
    if isinstance(value, time.struct_time):
        return iso(datetime(*value[:6], tzinfo=timezone.utc))
    if isinstance(value, str):
        dt = parse_iso(value)
        if dt is None:
            try:
                dt = parsedate_to_datetime(value)
            except (TypeError, ValueError):
                return None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return iso(dt)
    return None


def parse_cryptopanic(payload: dict) -> list[Headline]:
    out = []
    for item in payload.get("results", []) or []:
        title = (item.get("title") or "").strip()
        published = _to_iso(item.get("published_at") or item.get("created_at"))
        if not title or not published:
            continue
        tags = item.get("currencies") or item.get("instruments") or []
        codes = [str(t.get("code", "")).upper() for t in tags if isinstance(t, dict) and t.get("code")]
        votes = item.get("votes") or {}
        out.append(Headline(title, "cryptopanic", published, codes,
                            {k: int(v) for k, v in votes.items() if isinstance(v, (int, float))}))
    return out


def parse_rss(content: bytes, source: str) -> list[Headline]:
    import feedparser  # imported lazily so the strategy-side tests don't need it

    feed = feedparser.parse(content)
    out = []
    for entry in feed.entries:
        title = (entry.get("title") or "").strip()
        published = _to_iso(entry.get("published_parsed") or entry.get("updated_parsed")
                            or entry.get("published"))
        if title and published:
            out.append(Headline(title, source, published))
    return out


DELIST_SKIP = re.compile(r"\b(?:Margin|Futures|Alpha|Convert|Earn|Loans?|Options|Trading Pairs|Perpetual)\b", re.I)


def parse_binance_announcements(payload: dict) -> list[Headline]:
    """Only *spot coin* delistings matter. 'Notice of Removal of Spot Trading Pairs' removes
    individual pairs (e.g. XYZ/BTC) and 'Margin will delist' does not touch spot, so those
    are skipped."""
    out = []
    data = (payload or {}).get("data") or {}
    for cat in data.get("catalogs", []) or []:
        for art in cat.get("articles", []) or []:
            title = (art.get("title") or "").strip()
            published = _to_iso(art.get("releaseDate"))
            if not title or not published:
                continue
            if re.search(r"\bdelist|monitoring tag", title, re.I) and not DELIST_SKIP.search(title):
                out.append(Headline(title, "binance", published))
    return out


def fetch_all(cfg: dict, state: dict) -> tuple[list[Headline], dict[str, str]]:
    ncfg = cfg["news"]
    timeout = cfg.get("http_timeout", 30)
    sess = _session(cfg)
    headlines: list[Headline] = []
    status: dict[str, str] = {}

    for name, url in (ncfg.get("rss_feeds") or {}).items():
        try:
            r = sess.get(url, timeout=timeout)
            r.raise_for_status()
            items = parse_rss(r.content, name)
            headlines += items
            status[name] = f"ok ({len(items)})"
        except Exception as e:  # noqa: BLE001 - one broken feed must not stop the others
            status[name] = f"error: {type(e).__name__}: {str(e)[:120]}"

    if ncfg.get("binance_announcements"):
        try:
            r = sess.get(ncfg["binance_announcements_url"], timeout=timeout)
            r.raise_for_status()
            items = parse_binance_announcements(r.json())
            headlines += items
            status["binance"] = f"ok ({len(items)})"
        except Exception as e:  # noqa: BLE001
            status["binance"] = f"error: {type(e).__name__}: {str(e)[:120]}"

    token = ncfg.get("cryptopanic_token")
    if token:
        last = parse_iso(state.get("cryptopanic_last_fetch"))
        interval = timedelta(minutes=ncfg.get("cryptopanic_interval_minutes", 60))
        if last is None or utcnow() - last >= interval:
            state["cryptopanic_last_fetch"] = iso(utcnow())
            try:
                r = sess.get(ncfg["cryptopanic_url"],
                             params={"auth_token": token, "public": "true", "kind": "news"},
                             timeout=timeout)
                r.raise_for_status()
                items = parse_cryptopanic(r.json())
                headlines += items
                status["cryptopanic"] = f"ok ({len(items)})"
            except Exception as e:  # noqa: BLE001
                # never log the URL: it contains the token
                code = getattr(getattr(e, "response", None), "status_code", "")
                status["cryptopanic"] = f"error: {type(e).__name__} {code}".strip()
        else:
            status["cryptopanic"] = "skipped (quota interval)"
    else:
        status["cryptopanic"] = "disabled (no token)"
    return headlines, status


# ----------------------------------------------------------------------------- scoring
def score_and_attribute(h: Headline, matcher: CoinMatcher, universe: set[str]) -> Headline:
    hs = score_headline(h.title)
    h.score, h.categories, h.severe, h.exchange_risk = hs.score, hs.categories, hs.severe, hs.exchange_risk
    if h.source == "binance" and "delist" in hs.categories:
        # Official Binance delisting notice: list coins named in the title, e.g.
        # "Binance Will Delist ABC, DEF and GHI on 2026-12-11".
        m = re.search(r"delist\s+(.+?)\s+on\b", h.title, re.I)
        names = re.split(r"\s*(?:,|\band\b|&)\s*", m.group(1)) if m else []
        coins = {n.strip().upper() for n in names if re.fullmatch(r"[A-Z0-9]{2,15}", n.strip())}
        h.exchange_risk = False
    else:
        coins = matcher.match(h.title)
    coins |= {c for c in h.tagged_coins if c in universe}
    h.coins = sorted(c for c in coins if c in universe or h.source == "binance")
    # small nudge from CryptoPanic community votes, if present
    v = h.votes
    total = v.get("positive", 0) + v.get("negative", 0)
    if total >= 5:
        h.score = round(max(-10, min(10, h.score + 1.5 * (v.get("positive", 0) - v.get("negative", 0)) / total)), 2)
    return h


def aggregate(headlines: Iterable[Headline], now: datetime, ncfg: dict) -> dict[str, Any]:
    half_life = float(ncfg.get("half_life_hours", 12))
    lookback = timedelta(hours=float(ncfg.get("lookback_hours", 72)))
    exit_window = timedelta(hours=float(ncfg.get("exit_window_hours", 24)))
    exit_score = float(ncfg.get("exit_headline_score", -6))
    block_thr = float(ncfg.get("block_threshold", -3))
    boost_thr = float(ncfg.get("boost_threshold", 3))
    global_hours = float(ncfg.get("global_block_hours", 12))

    coins: dict[str, dict[str, Any]] = {}
    global_reasons: list[str] = []
    global_until: datetime | None = None

    for h in headlines:
        pub = parse_iso(h.published)
        if pub is None or pub > now + timedelta(minutes=10):
            continue
        age = max(now - pub, timedelta(0))
        if age > lookback:
            continue
        if h.exchange_risk:
            until = pub + timedelta(hours=global_hours)
            if until > now:
                global_reasons.append(h.title)
                global_until = max(global_until or until, until)
        if h.score == 0:
            continue
        decay = math.pow(0.5, (age.total_seconds() / 3600) / half_life)
        for c in h.coins:
            info = coins.setdefault(c, {"score": 0.0, "exit": False, "headlines": []})
            info["score"] += h.score * decay
            if h.severe and h.score <= exit_score and age <= exit_window:
                info["exit"] = True
            info["headlines"].append((abs(h.score * decay), f"[{h.source} {h.score:+.1f}] {h.title}"))

    out_coins = {}
    for c, info in coins.items():
        score = round(info["score"], 2)
        block = info["exit"] or score <= block_thr
        out_coins[c] = {
            "score": score,
            "exit": info["exit"],
            "block": block,
            "boost": (not block) and score >= boost_thr,
            "headlines": [t for _, t in sorted(info["headlines"], reverse=True)[:3]],
        }
    return {
        "generated_at": iso(now),
        "global": {"block": bool(global_reasons), "until": iso(global_until) if global_until else None,
                   "reasons": global_reasons[:5]},
        "coins": out_coins,
    }


# ----------------------------------------------------------------------------- run once
def run_news_cycle(cfg: dict, now: datetime | None = None) -> dict[str, Any]:
    out_dir = Path(cfg["output_dir"])
    now = now or utcnow()
    ncfg = cfg["news"]
    cache_path = out_dir / "news_cache.json"
    cache = read_json(cache_path, {}) or {}
    seen: dict[str, dict] = cache.get("headlines", {})
    meta: dict[str, Any] = cache.get("meta", {})

    coins_map: dict[str, str] = read_json(out_dir / "coins.json", {}) or {}
    if not coins_map:
        coins_map = {"BTC": "Bitcoin", "ETH": "Ethereum"}
    matcher = CoinMatcher(coins_map)
    universe = set(coins_map)

    fresh, status = fetch_all(cfg, meta)
    new_count = 0
    for h in fresh:
        if h.key not in seen:
            seen[h.key] = asdict(score_and_attribute(h, matcher, universe))
            new_count += 1

    # drop old headlines
    keep = now - timedelta(days=float(ncfg.get("keep_days", 7)))
    seen = {k: v for k, v in seen.items() if (parse_iso(v.get("published")) or now) >= keep}

    headlines = [Headline(**v) for v in seen.values()]
    result = aggregate(headlines, now, ncfg)
    result["sources"] = status
    write_json_atomic(cache_path, {"headlines": seen, "meta": meta})
    write_json_atomic(out_dir / "news_state.json", result)
    flagged = {c: i for c, i in result["coins"].items() if i["block"] or i["boost"]}
    log.info("news: %d new headlines, %d cached, flagged=%s global_block=%s sources=%s",
             new_count, len(seen),
             {c: ("EXIT" if i["exit"] else "BLOCK" if i["block"] else "BOOST") for c, i in flagged.items()},
             result["global"]["block"], status)
    return result
