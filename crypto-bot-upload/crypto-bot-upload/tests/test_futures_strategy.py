import json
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
    assert f(1000, 0.10, 0.02, 0.333, 1, 5, 10_000) == pytest.approx(200)  # 2% / 10% stop
    assert f(1000, 0.04, 0.02, 0.333, 1, 5, 10_000) == pytest.approx(333)  # capped at 1/3
    assert f(1000, 0.04, 0.02, 0.333, 1, 5, 150) == 150  # available margin
    assert f(10, 0.10, 0.02, 0.333, 1, 6, 5) == 0.0  # too small to trade


def test_stop_price_long_and_short_trail_and_never_loosen():
    sp = TrendFuturesStrategy.stop_price
    # long: entry stop 90, best 120, ATR 5 -> trail at 105
    assert sp(False, 90, 120, 5, 3) == 105
    assert sp(False, 90, 100, 5, 3) == 90  # trail (85) below initial stop -> keep 90
    # short: entry stop 110, best (lowest) 80, ATR 5 -> trail at 95
    assert sp(True, 110, 80, 5, 3) == 95
    assert sp(True, 110, 100, 5, 3) == 110
    assert sp(True, 110, 80, 0, 3) == 110  # no ATR -> initial stop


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
        return self.frames[(pair, timeframe)].copy()

    def current_whitelist(self):
        return sorted({p for p, _ in self.frames})


@pytest.fixture
def strat(tmp_path, monkeypatch):
    (tmp_path / "intel").mkdir()
    cfg = {"stake_currency": "USDT", "user_data_dir": str(tmp_path), "timeframe": "4h",
           "candle_type_def": "futures", "trading_mode": "futures", "runmode": RunMode.DRY_RUN,
           "futures_bot": {"leverage": 5}}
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
    # config asks 5x, strategy ceiling is 3x, exchange allows 20x -> 3x
    assert strat.leverage("SOL/USDT:USDT", NOW, 1, 1, 20, None, "long") == 3.0
    # exchange only allows 2x -> 2x
    assert strat.leverage("SOL/USDT:USDT", NOW, 1, 1, 2, None, "short") == 2.0
    strat.fs["leverage"] = 1
    assert strat.leverage("SOL/USDT:USDT", NOW, 1, 1, 20, None, "long") == 1.0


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


def test_news_exits_by_side(strat):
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


def test_breakout_long_only_in_btc_bull(strat):
    df = _analyze(strat, +1, btc_up=True)
    assert df["enter_long"].iat[-1] == 1 and df["enter_tag"].iat[-1] == "trend_long"
    df = _analyze(strat, +1, btc_up=False)
    assert df["enter_long"].iat[-1] != 1  # BTC bear market -> no longs


def test_breakdown_short_in_any_btc_regime(strat):
    for btc_up in (False, True):  # tested design: shorts are not filtered by BTC's trend
        df = _analyze(strat, -1, btc_up=btc_up)
        assert df["enter_short"].iat[-1] == 1 and df["enter_tag"].iat[-1] == "trend_short"
        assert df["enter_long"].iat[-1] != 1


def test_no_lookahead_in_signals(strat):
    """Signals on truncated data must equal signals on full data for the same candles."""
    full = _analyze(strat, -1, btc_up=False)
    coin = _coin_4h(-1)
    for cut in (250, 330):
        part = strat.analyze_ticker(coin.iloc[:cut].copy(), {"pair": "ALT/USDT:USDT"})
        for col in ("enter_long", "enter_short", "exit_long", "exit_short"):
            a = part[col].fillna(0).to_numpy()
            b = full[col].iloc[:cut].fillna(0).to_numpy()
            assert (a == b).all(), col


def test_news_symbol_strips_1000_prefix():
    f = TrendFuturesStrategy.news_symbol
    assert f("1000PEPE/USDT:USDT") == "PEPE"
    assert f("1000000MOG/USDT:USDT") == "MOG"
    assert f("BTC/USDT:USDT") == "BTC"
    assert f("1INCH/USDT:USDT") == "1INCH"
