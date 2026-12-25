import json
from datetime import datetime, timezone

from intel import fundamentals
from intel.fundamentals import select_pairs
from intel.settings import DEFAULTS, deep_merge

NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


def coin(sym, name, mcap, vol, circ=100, maxs=100, price=10.0):
    return {"symbol": sym.lower(), "name": name, "market_cap": mcap, "total_volume": vol,
            "circulating_supply": circ, "max_supply": maxs, "total_supply": maxs, "current_price": price}


MARKETS = [
    coin("BTC", "Bitcoin", 900e9, 40e9),
    coin("ETH", "Ethereum", 170e9, 15e9, maxs=None),
    coin("USDT", "Tether", 150e9, 60e9, price=1.0),
    coin("SOL", "Solana", 40e9, 3e9),
    coin("WBTC", "Wrapped Bitcoin", 10e9, 200e6),
    coin("STETH", "Lido Staked Ether", 20e9, 100e6),
    coin("SUI", "Sui", 5e9, 500e6, circ=35, maxs=100),  # low circulating -> unlock risk
    coin("TINY", "Tiny Coin", 50e6, 30e6),  # market cap too small
    coin("THIN", "Thin Coin", 1e9, 5e6),  # global volume too small
    coin("ILLQ", "Illiquid", 1e9, 50e6),  # Binance volume too small
    coin("ARB", "Arbitrum", 2e9, 300e6),  # has upcoming unlock in manual calendar
    coin("SOL", "Solana Clone", 1e9, 1e9),  # duplicate symbol, smaller -> ignored
    coin("NOTB", "Not On Binance", 9e9, 1e9),
    coin("FDUSD", "First Digital USD", 2e9, 5e9, price=1.0),
]
SYMBOLS = [{"symbol": f"{b}USDT", "baseAsset": b, "quoteAsset": "USDT", "status": "TRADING"}
           for b in ["BTC", "ETH", "SOL", "WBTC", "STETH", "SUI", "TINY", "THIN", "ILLQ", "ARB", "FDUSD"]]
SYMBOLS.append({"symbol": "ETHBTC", "baseAsset": "ETH", "quoteAsset": "BTC", "status": "TRADING"})
TICKERS = [{"symbol": f"{b}USDT", "quoteVolume": v} for b, v in
           [("BTC", 2e9), ("ETH", 1e9), ("SOL", 5e8), ("SUI", 1e8), ("TINY", 9e7), ("THIN", 9e7),
            ("ILLQ", 1e6), ("ARB", 8e7), ("WBTC", 1e8), ("FDUSD", 3e9)]]
UNLOCKS = [{"symbol": "ARB", "date": "2026-12-15", "pct_of_supply": 2.5},
           {"symbol": "SOL", "date": "2027-06-01", "pct_of_supply": 5}]  # too far away


def test_select_pairs():
    cfg = deep_merge(DEFAULTS, {})
    res = select_pairs(MARKETS, SYMBOLS, TICKERS, UNLOCKS, cfg, NOW)
    assert res["pairs"] == ["BTC/USDT", "ETH/USDT", "SOL/USDT"]  # sorted by Binance volume
    r = res["report"]
    assert "stablecoin" in r["FDUSD"]
    assert "blacklist" in r["WBTC"] or "wrapped" in r["WBTC"]
    assert "wrapped/staked" in r["STETH"] or "blacklist" in r["STETH"]
    assert "circulating" in r["SUI"]
    assert "market cap" in r["TINY"]
    assert "24h volume" in r["THIN"]
    assert "Binance 24h volume" in r["ILLQ"]
    assert "unlock 2026-12-15" in r["ARB"]
    assert "NOTB" not in r
    assert res["coins"]["SOL"] == "Solana"


def test_max_pairs_cap():
    cfg = deep_merge(DEFAULTS, {"fundamentals": {"max_pairs": 2}})
    res = select_pairs(MARKETS, SYMBOLS, TICKERS, [], cfg, NOW)
    assert res["pairs"] == ["BTC/USDT", "ETH/USDT"]
    assert "top-N" in res["report"]["SOL"]


def test_failure_writes_fallback_then_keeps_previous(tmp_path, monkeypatch):
    cfg = deep_merge(DEFAULTS, {})
    cfg["output_dir"] = str(tmp_path)
    cfg["user_data_dir"] = str(tmp_path)
    (tmp_path / "unlocks.json").write_text(json.dumps({"unlocks": UNLOCKS}))

    def boom(cfg):
        raise ConnectionError("no network")

    monkeypatch.setattr(fundamentals, "fetch_inputs", boom)
    monkeypatch.setattr(fundamentals, "rank_established", lambda c, cfg: ["BTC", "ETH", "SOL", "BNB", "XRP"])
    fundamentals.run_fundamentals(cfg, now=NOW)
    data = json.loads((tmp_path / "pairlist.json").read_text())
    assert data["source"] == "fallback" and "BTC/USDT" in data["pairs"]

    monkeypatch.setattr(fundamentals, "fetch_inputs", lambda cfg: (MARKETS, SYMBOLS, TICKERS))
    assert fundamentals.run_fundamentals(cfg, now=NOW) == ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
    # fresh list is not refreshed again within 24h
    assert fundamentals.run_fundamentals(cfg, now=NOW) is None
    # ...unless the futures list still comes from an older bot version
    (tmp_path / "pairlist_futures.json").write_text('{"pairs": ["HYPE/USDT:USDT"], "source": "coingecko+binance"}')
    assert fundamentals.run_fundamentals(cfg, now=NOW)
    assert json.loads((tmp_path / "pairlist_futures.json").read_text())["pairs"][0] == "BTC/USDT:USDT"
    # a later failure keeps the last good list
    monkeypatch.setattr(fundamentals, "fetch_inputs", boom)
    fundamentals.run_fundamentals(cfg, now=NOW, force=True)
    assert json.loads((tmp_path / "pairlist.json").read_text())["pairs"] == ["BTC/USDT", "ETH/USDT", "SOL/USDT"]


def test_futures_pairlist_written(tmp_path, monkeypatch):
    cfg = deep_merge(DEFAULTS, {})
    cfg["output_dir"] = str(tmp_path)
    cfg["user_data_dir"] = str(tmp_path)
    monkeypatch.setattr(fundamentals, "fetch_inputs", lambda cfg: (MARKETS, SYMBOLS, TICKERS))
    monkeypatch.setattr(fundamentals, "rank_established", lambda c, cfg: ["BTC", "ETH", "SOL", "BNB", "XRP"])
    fundamentals.run_fundamentals(cfg, now=NOW)
    fut = json.loads((tmp_path / "pairlist_futures.json").read_text())
    assert fut["pairs"][:2] == ["BTC/USDT:USDT", "ETH/USDT:USDT"]


def test_futures_pairlist_uses_1000x_contracts(tmp_path):
    fundamentals.write_futures_pairlist(tmp_path, ["PEPE/USDT", "BTC/USDT"], None, "test")
    fut = json.loads((tmp_path / "pairlist_futures.json").read_text())
    assert fut["pairs"] == ["1000PEPE/USDT:USDT", "BTC/USDT:USDT"]


def test_established_ranking_uses_yearly_median_not_hype(monkeypatch):
    def klines(sess, url, params, timeout):
        v = {"BTCUSDT": [900.0] * 366, "OLDUSDT": [50.0] * 366, "HYPEUSDT": [1.0] * 300 + [9999.0] * 66,
             "NEWUSDT": [5000.0] * 100}[params["symbol"]]
        return [[0] * 7 + [x] for x in v]
    monkeypatch.setattr(fundamentals, "_get", klines)
    cfg = deep_merge(DEFAULTS, {})
    assert fundamentals.rank_established(["HYPE", "NEW", "OLD", "BTC"], cfg) == ["BTC", "OLD", "HYPE"]


def test_futures_list_kept_when_ranking_fails(tmp_path, monkeypatch):
    cfg = deep_merge(DEFAULTS, {})
    cfg["output_dir"] = cfg["user_data_dir"] = str(tmp_path)
    (tmp_path / "pairlist_futures.json").write_text('{"pairs": ["BTC/USDT:USDT"]}')
    monkeypatch.setattr(fundamentals, "fetch_inputs", lambda cfg: (MARKETS, SYMBOLS, TICKERS))
    monkeypatch.setattr(fundamentals, "rank_established", lambda c, cfg: 1 / 0)
    assert fundamentals.run_fundamentals(cfg, now=NOW)
    assert json.loads((tmp_path / "pairlist_futures.json").read_text())["pairs"] == ["BTC/USDT:USDT"]


def test_modes_with_many_coins_skip_the_quality_filter_but_not_the_exclusions(tmp_path, monkeypatch):
    res = select_pairs(MARKETS, SYMBOLS, TICKERS, UNLOCKS, deep_merge(DEFAULTS, {}), NOW)
    assert set(res["kept"]) < set(res["usable"])
    assert not {"USDC", "WBTC"} & set(res["usable"])
    assert not {s for s, why in res["report"].items() if "unlock 20" in why} & set(res["usable"])


def test_mode_settings_reach_intel(tmp_path, monkeypatch):
    from intel.settings import load_settings
    (tmp_path / "config.profile-bold.json").write_text('{"intel": {"fundamentals": {"futures_max_pairs": 32}}}')
    monkeypatch.setenv("PROFILE", "bold")
    cfg = load_settings(tmp_path)
    assert cfg["profile"] == "bold" and cfg["fundamentals"]["futures_max_pairs"] == 32
    monkeypatch.setenv("PROFILE", "")
    assert load_settings(tmp_path)["profile"] == "steady"
