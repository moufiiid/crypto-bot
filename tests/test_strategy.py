import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from freqtrade.enums import RunMode
from HybridSpotStrategy import HybridSpotStrategy
from intel.news import Headline, aggregate
from intel.settings import DEFAULTS
from intel.state import iso

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------- pure maths
def test_position_size_risk_based_when_stop_is_wide():
    # 10% risk, 40% stop -> stake 25% of equity (below the 33% cap)
    s = HybridSpotStrategy.position_size(1000, 0.40, 0.10, 0.333, 5, 10_000)
    assert s == pytest.approx(250)


def test_position_size_capped_by_max_fraction():
    # 10% risk, 5% stop would need 200% of equity -> capped to 33%
    s = HybridSpotStrategy.position_size(1000, 0.05, 0.10, 0.333, 5, 10_000)
    assert s == pytest.approx(333)


def test_position_size_capped_by_available_balance():
    assert HybridSpotStrategy.position_size(1000, 0.05, 0.10, 0.333, 5, 120) == 120


def test_position_size_min_stake_small_account():
    assert HybridSpotStrategy.position_size(20, 0.05, 0.10, 0.333, 6, 15) == 6.67 or \
        HybridSpotStrategy.position_size(20, 0.05, 0.10, 0.333, 6, 15) == pytest.approx(6.66)
    assert HybridSpotStrategy.position_size(10, 0.05, 0.10, 0.333, 6, 5) == 0.0  # can't afford


def test_stop_price_initial_breakeven_trailing():
    kw = dict(open_rate=100, init_stop=95, atr=1.0, fee=0.004, breakeven_r=1.0, trail_r=2.0, trail_atr=3.0)
    assert HybridSpotStrategy.stop_price(max_rate=103, **kw) == 95  # < 1R: initial stop
    assert HybridSpotStrategy.stop_price(max_rate=105, **kw) == pytest.approx(100.5)  # 1R: break-even + fees
    assert HybridSpotStrategy.stop_price(max_rate=112, **kw) == pytest.approx(109)  # 2R+: 112 - 3*ATR
    assert HybridSpotStrategy.stop_price(max_rate=110, **kw) == pytest.approx(107)


# ---------------------------------------------------------------- live behaviour with fakes
class FakeDP:
    def __init__(self, runmode=RunMode.DRY_RUN):
        self.runmode = runmode
        self.msgs = []

    def send_msg(self, msg, always_send=False):
        self.msgs.append(msg)


@pytest.fixture
def strat(tmp_path, monkeypatch):
    (tmp_path / "intel").mkdir()
    cfg = {"stake_currency": "USDT", "user_data_dir": str(tmp_path), "timeframe": "1h",
           "hybrid": {"daily_loss_limit": 0.20}, "runmode": RunMode.DRY_RUN,
           "candle_type_def": "spot", "trading_mode": "spot"}
    s = HybridSpotStrategy(cfg)
    s.dp = FakeDP()
    s.wallets = SimpleNamespace(get_total_stake_amount=lambda: 800.0)
    s.bot_start()
    monkeypatch.setattr(s, "_realised_today", lambda now: 0.0)  # no trade DB in unit tests
    locks = []
    monkeypatch.setattr(s, "lock_pair", lambda pair, until, reason=None, side="*": locks.append((pair, until, reason)))
    s._locks = locks
    return s


def write_news(strat, state):
    path = strat._news_path
    path.write_text(json.dumps(state))
    strat._news_checked = 0  # bypass the 30s read cache


def news_from_headlines(headlines, now=NOW):
    return aggregate(headlines, now, DEFAULTS["news"])


def hl(title, coins, score, severe=False, hours=1, exchange_risk=False):
    return Headline(title=title, source="t", published=iso(datetime.now(timezone.utc) - timedelta(hours=hours)), coins=coins,
                    score=score, severe=severe, exchange_risk=exchange_risk)


def confirm(strat, pair, now=None):
    return strat.confirm_trade_entry(pair, "limit", 1.0, 100.0, "GTC", now or datetime.now(timezone.utc), "breakout", "long")


def test_news_block_and_exit_contract(strat):
    # produced by the intel service code, consumed by the strategy code
    now = datetime.now(timezone.utc)
    state = news_from_headlines([hl("SOL exploited", ["SOL"], -7, severe=True)], now)
    write_news(strat, state)
    assert confirm(strat, "SOL/USDT") is False
    assert confirm(strat, "ETH/USDT") is True
    trade = SimpleNamespace()
    assert strat.custom_exit("SOL/USDT", trade, now, 100.0, 0.01) == "news_exit"
    assert strat.custom_exit("ETH/USDT", trade, now, 100.0, 0.01) is None
    assert any("Selling SOL/USDT" in m for m in strat.dp.msgs)
    assert any("Skipped buy SOL/USDT" in m for m in strat.dp.msgs)


def test_global_block(strat):
    now = datetime.now(timezone.utc)
    write_news(strat, news_from_headlines([hl("Binance hacked", [], -9, severe=True, exchange_risk=True)], now))
    assert confirm(strat, "ETH/USDT") is False


def test_stale_news_is_ignored_and_warned(strat):
    old = datetime.now(timezone.utc) - timedelta(hours=5)
    write_news(strat, news_from_headlines([hl("SOL exploited", ["SOL"], -7, severe=True)], old))
    assert confirm(strat, "SOL/USDT") is True  # stale -> not trusted (default)
    strat.bot_loop_start(datetime.now(timezone.utc))
    assert any("stale" in m for m in strat.dp.msgs)
    strat.hs["news_block_when_stale"] = True
    assert confirm(strat, "SOL/USDT") is False


def test_missing_news_file_does_not_crash(strat):
    assert confirm(strat, "SOL/USDT") is True
    assert strat.custom_exit("SOL/USDT", SimpleNamespace(), NOW, 1.0, 0.0) is None


def test_news_ignored_in_backtest(strat):
    write_news(strat, news_from_headlines([hl("SOL exploited", ["SOL"], -7, severe=True)], datetime.now(timezone.utc)))
    strat.dp.runmode = RunMode.BACKTEST
    assert confirm(strat, "SOL/USDT") is True
    assert strat.custom_exit("SOL/USDT", SimpleNamespace(), NOW, 1.0, 0.0) is None


def test_daily_loss_limit(strat, monkeypatch):
    # equity now 800 after losing 200 today -> start of day 1000 -> -20% -> stop
    monkeypatch.setattr(strat, "_realised_today", lambda now: -200.0)
    assert strat.daily_loss_hit(NOW)
    assert confirm(strat, "ETH/USDT", NOW) is False
    assert strat._locks and strat._locks[0][0] == "*"
    assert strat._locks[0][1] == datetime(2026, 12, 8, tzinfo=timezone.utc)
    assert any("Daily loss limit" in m for m in strat.dp.msgs)
    # next day trading resumes
    monkeypatch.setattr(strat, "_realised_today", lambda now: 0.0)
    assert confirm(strat, "ETH/USDT", NOW + timedelta(days=1)) is True


def test_daily_loss_below_limit(strat, monkeypatch):
    monkeypatch.setattr(strat, "_realised_today", lambda now: -150.0)  # 150/950 = 15.8%
    assert not strat.daily_loss_hit(NOW)


# ---------------------------------------------------------------- breadth must not peek ahead
def _fake_pairs(n_pairs=6, n=600, seed=1):
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2026-01-01", periods=n, freq="1h", tz="UTC")
    out = {}
    for i in range(n_pairs):
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
        out[f"C{i}/USDT"] = pd.DataFrame({"date": dates, "open": close, "high": close * 1.01,
                                          "low": close * 0.99, "close": close, "volume": 1.0})
    out["BTC/USDT"] = out.pop("C0/USDT")
    return out


class BreadthDP(FakeDP):
    def __init__(self, frames, cut=None):
        super().__init__(RunMode.BACKTEST)
        self.frames, self.cut = frames, cut

    def current_whitelist(self):
        return list(self.frames)

    def get_pair_dataframe(self, pair, timeframe=None, candle_type=""):
        df = self.frames[pair]
        return df if self.cut is None else df[df["date"] <= self.cut].copy()


def test_breadth_is_causal(strat):
    frames = _fake_pairs()
    strat.dp = BreadthDP(frames)
    full = strat._breadth().copy()
    assert full.between(0, 1).all()
    for cut_idx in (250, 400, 599):
        cut = frames["BTC/USDT"]["date"].iat[cut_idx]
        strat.dp = BreadthDP(frames, cut)
        part = strat._breadth()
        assert part.index.max() == cut
        # every value known at time <= cut must be identical to the full-history value
        assert (part - full.loc[part.index]).abs().max() < 1e-12
