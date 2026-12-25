import json
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from freqtrade.enums import RunMode
from TrendFuturesStrategy import TrendFuturesStrategy
from intel.news import Headline, aggregate
from intel.settings import DEFAULTS
from intel.state import iso

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------- sizing / leverage / stops
def test_margin_size_risk_and_caps():
    f = TrendFuturesStrategy.margin_size
    assert f(1000, 0.10, 0.01, 0.1667, 1, 5, 10_000) == pytest.approx(100)  # 1% / 10% stop
    assert f(1000, 0.04, 0.01, 0.1667, 1, 5, 10_000) == pytest.approx(166.7)  # capped at 1/6
    assert f(1000, 0.04, 0.01, 0.1667, 1, 5, 150) == 150  # available margin
    assert f(100, 0.20, 0.01, 0.1667, 1, 8, 100) == 8  # rounded up to Binance's minimum order
    assert f(500, 0.10, 0.01, 0.1667, 1, 105, 500) == 0.0  # BTC minimum would break the 1/6 cap -> skip


def test_trail_stop_moves_only_with_closes_and_never_loosens():
    f, S = TrendFuturesStrategy.trail_stop, pd.Series
    assert f(False, 90, 100, S([], dtype=float), S([], dtype=float), 5) == 90
    assert f(False, 90, 100, S([101.0]), S([2.0]), 5) == 91
    assert f(False, 90, 100, S([120.0, 95.0]), S([2.0, 9.0]), 5) == 110  # ATR jump does not loosen it
    assert f(False, 90, 100, S([95.0]), S([5.0]), 5) == 90  # initial stop is the floor
    assert f(True, 110, 100, S([80.0, 99.0]), S([2.0, 9.0]), 5) == 90
    assert f(True, 110, 100, S([105.0]), S([5.0]), 5) == 110


class FakeDP:
    def __init__(self, runmode=RunMode.DRY_RUN, frames=None):
        self.runmode = runmode
        self.msgs = []
        self.frames = frames or {}

    def send_msg(self, msg, always_send=False):
        self.msgs.append(msg)

    def market(self, pair):
        base, quote = pair.split(":")[0].split("/")
        return {"base": base, "quote": quote, "settle": "USDT", "symbol": pair}

    def get_pair_dataframe(self, pair, timeframe=None, candle_type=""):
        key = (pair, timeframe, candle_type) if candle_type else (pair, timeframe)
        return self.frames.get(key, pd.DataFrame()).copy()

    def current_whitelist(self):
        return sorted({k[0] for k in self.frames})


@pytest.fixture
def strat(tmp_path, monkeypatch):
    (tmp_path / "intel").mkdir()
    cfg = {"stake_currency": "USDT", "user_data_dir": str(tmp_path), "timeframe": "4h",
           "candle_type_def": "futures", "trading_mode": "futures", "runmode": RunMode.DRY_RUN,
           "futures_bot": {"max_leverage": 50}}
    s = TrendFuturesStrategy(cfg)
    s.dp = FakeDP()
    s.wallets = SimpleNamespace(get_total_stake_amount=lambda: 1000.0)
    s.bot_start()
    monkeypatch.setattr(s, "_realised_today", lambda now: 0.0)
    locks = []
    monkeypatch.setattr(s, "lock_pair", lambda pair, until, reason=None, side="*": locks.append((pair, until)))
    s._locks = locks
    return s


def test_leverage_is_capped(strat):
    dist = {"v": 0.02}
    strat.dp.get_analyzed_dataframe = lambda pair, tf: (pd.DataFrame({"stop_dist": [dist["v"]]}), None)
    lev = lambda allowed=100: strat.leverage("SOL/USDT:USDT", NOW, 1, 1, allowed, None, "long")
    assert lev() == 10.0  # config asks 50x, the code stops at 10x
    assert lev(allowed=3.5) == 3.0  # Binance allows less for this coin
    dist["v"] = 0.12
    assert lev() == 5.0  # 12% stop: 5x is the most that keeps liquidation well beyond the stop
    dist["v"] = 0.40
    assert lev() == 1.0
    strat.fs["max_leverage"], dist["v"] = 1, 0.02
    assert lev() == 1.0


@pytest.mark.parametrize("d", [0.02, 0.05, 0.08, 0.12, 0.2, 0.3, 0.4])
def test_liquidation_is_always_beyond_the_stop(d):
    lev = TrendFuturesStrategy.safe_leverage(d, 10)
    assert lev == 1 or 1 / lev - 0.02 >= d * 1.24
    assert d * lev < -TrendFuturesStrategy.stoploss  # the emergency floor never cuts in before the real stop


def test_risk_grows_with_conviction(strat):
    strat.fs.update(risk_per_trade=0.01, risk_high_conviction=0.03)
    assert [strat.risk_for(f"breakout_long_c{i}") for i in (0, 1, 2)] == pytest.approx([0.01, 0.02, 0.03])
    assert strat.risk_for("breakout_long") == strat.risk_for(None) == 0.01


def test_conviction_points_use_only_known_data(strat):
    days = pd.date_range("2026-01-01", periods=100, freq="1D", tz="UTC")
    btc = pd.DataFrame({"date": days, "close": [100.0 + i for i in range(99)] + [1.0]})  # crash on the last day
    last = days[-1]
    df = pd.DataFrame({"date": [last, last + pd.Timedelta(hours=16), last + pd.Timedelta(hours=20)]})
    fund = pd.DataFrame({"date": [last + pd.Timedelta(hours=8), last + pd.Timedelta(hours=20)], "open": [0.001, -0.005]})
    out = strat.add_conviction(df.copy(), btc, fund)
    # candle 1 closes 04:00: BTC still up, no funding yet. Candle 2 closes 20:00: the crash day is not closed,
    # the 20:00 payment is not known; longs pay. Candle 3 closes 24:00: crash known, shorts pay on balance.
    assert out["conv_long"].tolist() == [1, 1, 1] and out["conv_short"].tolist() == [0, 1, 1]
    assert strat.add_conviction(df.copy(), None, None)["conv_long"].tolist() == [0, 0, 0]


def test_signal_tag_carries_conviction(strat):
    strat.fs.update(risk_per_trade=0.01, risk_high_conviction=0.03)
    df = _analyze(strat, +1, btc_up=True)
    assert df["enter_long"].iat[-1] == 1 and df["enter_tag"].iat[-1] == "breakout_long_c1"  # BTC up, no funding data
    assert _analyze(strat, -1, btc_up=True)["enter_tag"].iat[-1] == "breakout_short_c0"


def test_risk_modes_are_consistent():
    ud = Path(__file__).resolve().parents[1] / "user_data"
    for name, coins in {"steady": 10, "bold": 20, "max": 70}.items():
        c = json.loads((ud / f"config.profile-{name}.json").read_text())
        assert c["pairlists"][-1]["number_assets"] == coins
        assert c["intel"]["fundamentals"]["futures_max_pairs"] >= coins and c["pairlists"][0]["number_assets"] >= coins
        assert c["futures_bot"]["risk_per_trade"] <= c["futures_bot"]["risk_high_conviction"] <= 0.20
        assert (ud / c["futures_bot"]["universe_history"]).exists()


# ---------------------------------------------------------------- news per direction
def write_news(strat, headlines, now=None):
    now = now or datetime.now(timezone.utc)
    strat._news_path.write_text(json.dumps(aggregate(headlines, now, DEFAULTS["news"])))
    strat._news_checked = 0


def hl(title, coins, score, severe=False, exchange_risk=False, hours=1):
    return Headline(title=title, source="t", published=iso(datetime.now(timezone.utc) - timedelta(hours=hours)),
                    coins=coins, score=score, severe=severe, exchange_risk=exchange_risk)


def confirm(strat, pair, side):
    return strat.confirm_trade_entry(pair, "limit", 1, 1, "GTC", datetime.now(timezone.utc), None, side)


def test_bad_news_blocks_long_but_allows_short(strat):
    write_news(strat, [hl("SOL exploited", ["SOL"], -7, severe=True)])
    assert confirm(strat, "SOL/USDT:USDT", "long") is False
    assert confirm(strat, "SOL/USDT:USDT", "short") is True


def test_good_news_blocks_short_but_allows_long(strat):
    write_news(strat, [hl("SOL ETF approved", ["SOL"], 4), hl("SOL listed", ["SOL"], 3)])
    assert confirm(strat, "SOL/USDT:USDT", "short") is False
    assert confirm(strat, "SOL/USDT:USDT", "long") is True


def test_global_news_blocks_both_sides(strat):
    write_news(strat, [hl("Binance hacked", [], -9, severe=True, exchange_risk=True)])
    assert confirm(strat, "ETH/USDT:USDT", "long") is False
    assert confirm(strat, "ETH/USDT:USDT", "short") is False


def test_news_exits_by_side(strat, monkeypatch):
    monkeypatch.setattr(strat, 'current_stop', lambda pair, t: 1e9 if t.is_short else 0.0)
    write_news(strat, [hl("SOL exploited", ["SOL"], -7, severe=True),
                       hl("LINK ETF approved", ["LINK"], 4), hl("LINK listed", ["LINK"], 3)])
    long_t, short_t = SimpleNamespace(is_short=False), SimpleNamespace(is_short=True)
    assert strat.custom_exit("SOL/USDT:USDT", long_t, NOW, 1, 0) == "news_exit"
    assert strat.custom_exit("SOL/USDT:USDT", short_t, NOW, 1, 0) is None
    assert strat.custom_exit("LINK/USDT:USDT", short_t, NOW, 1, 0) == "news_exit"
    assert strat.custom_exit("LINK/USDT:USDT", long_t, NOW, 1, 0) is None


def test_news_ignored_in_backtest(strat):
    write_news(strat, [hl("SOL exploited", ["SOL"], -7, severe=True)])
    strat.dp.runmode = RunMode.BACKTEST
    assert confirm(strat, "SOL/USDT:USDT", "long") is True


def test_daily_loss_limit_blocks_both(strat, monkeypatch):
    monkeypatch.setattr(strat, "_realised_today", lambda now: -120.0)  # 120/1120 = 10.7% >= 10%
    assert confirm(strat, "ETH/USDT:USDT", "short") is False
    assert strat._locks and strat._locks[0][0] == "*"


# ---------------------------------------------------------------- signals on synthetic markets
def _frame(prices, start="2026-01-01", freq="4h"):
    prices = np.asarray(prices, float)
    dates = pd.date_range(start, periods=len(prices), freq=freq, tz="UTC")
    rng = np.random.default_rng(0)
    wig = 1 + rng.uniform(0.002, 0.006, len(prices))
    return pd.DataFrame({"date": dates, "open": prices, "high": prices * wig, "low": prices / wig,
                         "close": prices, "volume": 1000.0})


def _btc_daily(trend_up: bool, days=200):
    p = 100 * np.exp(np.linspace(0, 0.6 if trend_up else -0.6, days))
    p[-60:] *= 1 + 0.002 * np.sin(np.arange(60))  # some noise
    return _frame(p, start="2025-06-01", freq="1D")


def _coin_4h(direction: int, n=400):
    """slow trend with noise, then a sharp breakout/breakdown on the last candle"""
    rng = np.random.default_rng(1)
    steps = rng.normal(0.0015 * direction, 0.01, n)
    p = 100 * np.exp(np.cumsum(steps))
    p[-1] = p[-61:-1].max() * 1.05 if direction > 0 else p[-61:-1].min() * 0.95
    return _frame(p, start="2026-01-01")


def _analyze(strat, coin_dir, btc_up):
    pair = "ALT/USDT:USDT"
    coin = _coin_4h(coin_dir)
    btc_daily = _btc_daily(btc_up, days=int((coin["date"].iat[-1] - pd.Timestamp("2025-06-01", tz="UTC")).days) + 2)
    strat.dp = FakeDP(RunMode.BACKTEST, {("BTC/USDT:USDT", "1d"): btc_daily, (pair, "4h"): coin})
    return strat.analyze_ticker(coin, {"pair": pair})


def test_breakouts_both_ways(strat):
    df = _analyze(strat, +1, btc_up=False)
    assert df["enter_long"].iat[-1] == 1 and df["enter_tag"].iat[-1] == "breakout_long"
    df = _analyze(strat, -1, btc_up=True)
    assert df["enter_short"].iat[-1] == 1 and df["enter_tag"].iat[-1] == "breakout_short"


def test_backtest_only_trades_coins_established_at_the_time(strat, tmp_path):
    coin = _coin_4h(+1)
    last = coin["date"].iat[-1]
    f = tmp_path / "universe_history_10.json"
    f.write_text(json.dumps({"2025-01-01": ["ALT"], f"{last - pd.Timedelta(days=3):%Y-%m-%d}": ["BTC"]}))
    assert _analyze(strat, +1, btc_up=True)["enter_long"].iat[-1] != 1  # ALT had dropped out
    f.write_text(json.dumps({"2025-01-01": ["BTC"], f"{last - pd.Timedelta(days=3):%Y-%m-%d}": ["ALT"]}))
    df = _analyze(strat, +1, btc_up=True)
    assert df["enter_long"].iat[-1] == 1 and not (df["enter_long"].iloc[:-24] == 1).any()


class _Trade(SimpleNamespace):
    def get_custom_data(self, key):
        return self.data.get(key)

    def set_custom_data(self, key, value):
        self.data[key] = value


def test_stop_beyond_price_closes_trade(strat, monkeypatch):
    """ATR shrinks -> stop lands above the price of a long: must exit, not be ignored."""
    dates = pd.date_range("2026-12-01", periods=4, freq="4h", tz="UTC")
    df = pd.DataFrame({"date": dates, "close": [100.0, 120, 110, 109], "atr": [3.0, 3, 3, 1], "stop_dist": 0.15})
    strat.dp.get_analyzed_dataframe = lambda pair, tf: (df, None)
    t = _Trade(is_short=False, open_rate=100.0, open_date_utc=dates[1].to_pydatetime() + timedelta(seconds=9),
               leverage=1.0, data={"init_stop": 85.0})
    assert strat.current_stop("SOL/USDT:USDT", t) == 115.0  # 120 - 5*1
    assert strat.custom_exit("SOL/USDT:USDT", t, NOW, 109.0, 0.09) == "trail_close"
    assert strat.custom_exit("SOL/USDT:USDT", t, NOW, 116.0, 0.16) is None


def test_no_lookahead_in_signals(strat):
    """Signals on truncated data must equal signals on full data for the same candles."""
    full = _analyze(strat, -1, btc_up=False)
    coin = _coin_4h(-1)
    for cut in (250, 330):
        part = strat.analyze_ticker(coin.iloc[:cut].copy(), {"pair": "ALT/USDT:USDT"})
        for col in ("enter_long", "enter_short", "stop_dist"):
            a = part[col].fillna(0).to_numpy()
            b = full[col].iloc[:cut].fillna(0).to_numpy()
            assert (a == b).all(), col


def test_news_symbol_strips_1000_prefix():
    f = TrendFuturesStrategy.news_symbol
    assert f("1000PEPE/USDT:USDT") == "PEPE"
    assert f("1000000MOG/USDT:USDT") == "MOG"
    assert f("BTC/USDT:USDT") == "BTC"
    assert f("1INCH/USDT:USDT") == "1INCH"
