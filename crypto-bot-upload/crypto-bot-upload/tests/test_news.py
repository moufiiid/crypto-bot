import json
from datetime import datetime, timedelta, timezone

import pytest

from conftest import FIXTURES
from intel import news
from intel.coins import CoinMatcher
from intel.news import Headline, aggregate, parse_binance_announcements, parse_cryptopanic, parse_rss, score_and_attribute
from intel.settings import DEFAULTS, deep_merge
from intel.state import iso

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
NCFG = DEFAULTS["news"]
COINS = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "XRP": "XRP", "ADA": "Cardano", "LINK": "Chainlink"}


def h(title, hours_ago, coins, score, severe=False, exchange_risk=False, source="test"):
    return Headline(title=title, source=source, published=iso(NOW - timedelta(hours=hours_ago)),
                    coins=coins, score=score, severe=severe, exchange_risk=exchange_risk)


def test_parse_rss():
    items = parse_rss((FIXTURES / "rss_sample.xml").read_bytes(), "sample")
    assert [i.title for i in items][:2] == ["Solana DeFi protocol exploited for $40M, SOL slides",
                                           "Chainlink partners with major bank on tokenization pilot"]
    assert len(items) == 3  # empty title dropped
    assert items[0].published == "2026-12-07T10:00:00Z"


def test_parse_cryptopanic_v1_and_v2_tags():
    items = parse_cryptopanic(json.loads((FIXTURES / "cryptopanic_sample.json").read_text()))
    assert len(items) == 2
    assert items[0].tagged_coins == ["XRP"] and items[0].votes["negative"] == 9
    assert items[1].tagged_coins == ["ADA"]


def test_parse_binance_only_spot_delists():
    items = parse_binance_announcements(json.loads((FIXTURES / "binance_delist_sample.json").read_text()))
    titles = [i.title for i in items]
    assert "Binance Will Delist ABC, DEF and GHI on 2026-12-11" in titles
    assert not any("Margin" in t for t in titles)
    assert not any("Trading Pairs" in t for t in titles)
    assert any("Monitoring Tag" in t for t in titles)


def test_binance_delist_attribution():
    item = Headline("Binance Will Delist ABC, DEF and GHI on 2026-12-11", "binance", iso(NOW))
    out = score_and_attribute(item, CoinMatcher(COINS), set(COINS))
    assert out.coins == ["ABC", "DEF", "GHI"]
    assert out.severe and out.score <= -6 and not out.exchange_risk


def test_cryptopanic_votes_and_tags():
    item = parse_cryptopanic(json.loads((FIXTURES / "cryptopanic_sample.json").read_text()))[0]
    out = score_and_attribute(item, CoinMatcher(COINS), set(COINS))
    assert out.coins == ["XRP"]
    assert out.score <= -7  # severe enforcement + negative votes


def test_aggregate_exit_and_block():
    state = aggregate([h("SOL exploited", 2, ["SOL"], -7, severe=True)], NOW, NCFG)
    sol = state["coins"]["SOL"]
    assert sol["exit"] and sol["block"] and not sol["boost"]


def test_old_severe_news_blocks_but_no_exit():
    # 30h old: outside the 24h exit window, decayed score still below block threshold
    state = aggregate([h("SOL exploited", 30, ["SOL"], -10, severe=True)], NOW, NCFG)
    sol = state["coins"]["SOL"]
    assert not sol["exit"]
    assert sol["score"] == pytest.approx(-10 * 0.5 ** (30 / 12), abs=0.01)
    assert sol["block"] == (sol["score"] <= NCFG["block_threshold"])


def test_decay_and_lookback():
    state = aggregate([h("old", 80, ["ETH"], -10, severe=True)], NOW, NCFG)
    assert "ETH" not in state["coins"]


def test_boost():
    state = aggregate([h("LINK partners", 1, ["LINK"], 2), h("LINK listed", 2, ["LINK"], 3)], NOW, NCFG)
    assert state["coins"]["LINK"]["boost"] and not state["coins"]["LINK"]["block"]


def test_bad_news_cancels_boost():
    state = aggregate([h("good", 1, ["LINK"], 4), h("SEC probe", 1, ["LINK"], -4)], NOW, NCFG)
    assert not state["coins"]["LINK"]["boost"]


def test_global_block_expires():
    s1 = aggregate([h("Binance hacked", 2, [], -9, severe=True, exchange_risk=True)], NOW, NCFG)
    assert s1["global"]["block"] and s1["global"]["until"]
    s2 = aggregate([h("Binance hacked", 13, [], -9, severe=True, exchange_risk=True)], NOW, NCFG)
    assert not s2["global"]["block"]


def test_future_dated_headline_ignored():
    state = aggregate([h("SOL exploited", -5, ["SOL"], -7, severe=True)], NOW, NCFG)
    assert state["coins"] == {}


def test_run_news_cycle_end_to_end(tmp_path, monkeypatch):
    cfg = deep_merge(DEFAULTS, {})
    cfg["output_dir"] = str(tmp_path)
    (tmp_path / "coins.json").write_text(json.dumps(COINS))
    rss = parse_rss((FIXTURES / "rss_sample.xml").read_bytes(), "sample")
    monkeypatch.setattr(news, "fetch_all", lambda cfg, meta: (rss, {"sample": "ok"}))
    out = news.run_news_cycle(cfg, now=datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc))
    assert out["coins"]["SOL"]["exit"] is True
    assert out["coins"]["LINK"]["score"] > 0
    saved = json.loads((tmp_path / "news_state.json").read_text())
    assert saved["coins"]["SOL"]["block"] is True
    # second run with the same headlines: no duplicates in cache
    news.run_news_cycle(cfg, now=datetime(2026, 12, 7, 11, 5, tzinfo=timezone.utc))
    cache = json.loads((tmp_path / "news_cache.json").read_text())
    assert len(cache["headlines"]) == 3
