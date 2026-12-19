"""
HybridSpotStrategy - Binance SPOT, long only, no leverage.

Layer 1  Technicals (backtestable)
         trend:      1h close > EMA200, EMA50 > EMA200, 4h close > 4h EMA50 and 4h EMA50 rising
         breakout:   close above the highest high of the previous `breakout_len` candles
         volume:     candle volume > `vol_mult` x its 24h average
         volatility: ATR% inside a band and not spiking vs its own 14-day median
         quality:    ADX trending, RSI not overbought, price not stretched far above EMA20,
                     coin stronger than BTC over the last 7 days
Layer 2  Fundamentals: the pairlist comes from user_data/intel/pairlist.json (intel service).
Layer 3  News (live/dry-run only): user_data/intel/news_state.json
         block  -> no new buys in that coin          (confirm_trade_entry)
         exit   -> sell open position in that coin   (custom_exit "news_exit")
         boost  -> accept a slightly weaker breakout (volume threshold relaxed)
         global -> exchange-level bad news pauses all new buys
Layer 4  Market safety switch (backtestable): no new buys if BTC fell > X% in 24h / 4h,
         or BTC volatility spikes vs normal, or BTC daily close < daily EMA50 (regime),
         or fewer than `breadth_min` of the watched coins trade above their EMA200 (breadth).

Risk     Stop = entry - atr_mult x ATR (clamped). Position size = risk_per_trade x equity /
         stop distance, capped at max_position_fraction of equity (spot: no leverage, so the
         cap usually binds - see README "About the 10% risk").
         Daily loss limit: if realised losses today >= daily_loss_limit of equity, no new
         buys until 00:00 UTC. Break-even stop after +1R, ATR trailing stop after +2R.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.enums import RunMode
from freqtrade.persistence import Trade
from freqtrade.strategy import (
    DecimalParameter,
    IntParameter,
    IStrategy,
    informative,
    stoploss_from_absolute,
)

logger = logging.getLogger(__name__)

# Defaults for the "hybrid" section of config.json. Every key can be overridden there.
HYBRID_DEFAULTS: dict[str, Any] = {
    "risk_per_trade": 0.10,  # fraction of equity lost if the stop is hit (before the cap)
    "max_position_fraction": 0.333,  # max fraction of equity in one position (no leverage)
    "daily_loss_limit": 0.20,  # realised loss today as fraction of start-of-day equity
    "btc_drop_24h": 0.05,  # pause new buys if BTC fell more than 5% in 24h ...
    "btc_drop_4h": 0.03,  # ... or more than 3% in 4h ...
    "btc_vol_spike": 2.2,  # ... or BTC ATR% > 2.2x its 14-day median
    "btc_regime_filter": True,  # only buy when BTC daily close > BTC daily EMA50
    "breadth_min": 0.6,  # only buy when >= 60% of whitelist coins are above their 1h EMA200
    "news_enabled": True,
    "news_stale_minutes": 120,  # older news file = ignore news (and warn on Telegram)
    "news_block_when_stale": False,  # True = stop buying when news feed is broken
    "news_vol_mult": 1.15,  # volume multiple required when news gives a boost
}


class HybridSpotStrategy(IStrategy):
    INTERFACE_VERSION = 3
    can_short = False
    timeframe = "1h"
    startup_candle_count = 400  # EMA200 + 14-day medians; 4h EMA50 needs 200 x 1h

    # Exits are handled by the ATR stop/trailing stop and the exit signal.
    minimal_roi = {"0": 100.0}
    stoploss = -0.15  # hard floor, the real stop comes from custom_stoploss
    use_custom_stoploss = True
    trailing_stop = False
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False
    process_only_new_candles = True

    order_types = {
        "entry": "limit",
        "exit": "limit",
        "emergency_exit": "market",
        "force_entry": "market",
        "force_exit": "market",
        "stoploss": "limit",  # Binance spot stop-loss-limit order
        "stoploss_on_exchange": True,  # stop lives on Binance even if the server dies
        "stoploss_on_exchange_interval": 60,
        "stoploss_on_exchange_limit_ratio": 0.99,
    }

    # ---- technical parameters (hyperoptable, defaults chosen on 2024-12..2025-12 data) ----
    breakout_len = IntParameter(12, 72, default=24, space="buy", optimize=True)
    vol_mult = DecimalParameter(1.0, 3.0, default=1.5, decimals=1, space="buy", optimize=True)
    adx_min = IntParameter(10, 30, default=20, space="buy", optimize=True)
    rsi_max = IntParameter(65, 85, default=78, space="buy", optimize=True)
    atr_pct_min = DecimalParameter(0.002, 0.008, default=0.004, decimals=3, space="buy", optimize=False)
    atr_pct_max = DecimalParameter(0.02, 0.06, default=0.04, decimals=3, space="buy", optimize=False)
    extension_atr = DecimalParameter(1.5, 5.0, default=3.0, decimals=1, space="buy", optimize=True)

    atr_mult = DecimalParameter(1.5, 4.0, default=2.5, decimals=1, space="sell", optimize=True)
    stop_min = DecimalParameter(0.02, 0.05, default=0.03, decimals=3, space="sell", optimize=False)
    stop_max = DecimalParameter(0.08, 0.15, default=0.12, decimals=3, space="sell", optimize=False)
    breakeven_r = DecimalParameter(0.5, 2.0, default=1.0, decimals=1, space="sell", optimize=True)
    trail_r = DecimalParameter(1.0, 4.0, default=2.0, decimals=1, space="sell", optimize=True)
    trail_atr = DecimalParameter(1.5, 5.0, default=3.0, decimals=1, space="sell", optimize=True)
    exit_len = IntParameter(6, 48, default=24, space="sell", optimize=True)

    plot_config = {
        "main_plot": {"ema50": {"color": "orange"}, "ema200": {"color": "red"},
                      "dc_high": {"color": "green"}, "exit_low": {"color": "purple"}},
        "subplots": {"vol_ratio": {"vol_ratio": {}}, "btc": {"btc_ret_24": {}, "btc_atr_ratio": {}},
                     "breadth": {"breadth": {}}},
    }

    # ------------------------------------------------------------------ setup / settings
    def bot_start(self, **kwargs) -> None:
        self.hs: dict[str, Any] = {**HYBRID_DEFAULTS, **(self.config.get("hybrid") or {})}
        ud = Path(self.config.get("user_data_dir", "user_data"))
        self._news_path = ud / "intel" / "news_state.json"
        self._news_cache: dict[str, Any] = {}
        self._news_mtime = 0.0
        self._news_checked = 0.0
        self._notified: dict[str, str] = {}
        self._daily_lock_day: str | None = None

    def _hs(self, key: str) -> Any:
        if not hasattr(self, "hs"):
            self.bot_start()
        return self.hs[key]

    def _is_live(self) -> bool:
        return self.dp is not None and self.dp.runmode in (RunMode.LIVE, RunMode.DRY_RUN)

    @property
    def protections(self):
        return [
            # don't re-enter the same coin right after an exit
            {"method": "CooldownPeriod", "stop_duration_candles": 2},
            # a coin that just stopped us out is a failed breakout: leave it alone for 12h
            {"method": "StoplossGuard", "lookback_period_candles": 24, "trade_limit": 1,
             "stop_duration_candles": 12, "only_per_pair": True},
        ]

    def informative_pairs(self):
        stake = self.config["stake_currency"]
        # every whitelisted pair on 1h is needed for the breadth filter
        pairs = [(p, self.timeframe) for p in self.dp.current_whitelist()] if self.dp else []
        return pairs + [(f"BTC/{stake}", "1h"), (f"BTC/{stake}", "1d")]

    # ------------------------------------------------------------------ indicators
    @informative("4h")
    def populate_indicators_4h(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema50"] = ta.EMA(dataframe, timeperiod=50)
        dataframe["ema50_rising"] = (dataframe["ema50"] > dataframe["ema50"].shift(3)).astype(int)
        return dataframe

    @informative("1h", "BTC/{stake}", fmt="btc_{column}")
    def populate_indicators_btc_1h(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        close = dataframe["close"]
        dataframe["ret_4"] = close / close.shift(4) - 1
        dataframe["ret_24"] = close / close.shift(24) - 1
        dataframe["ret_168"] = close / close.shift(168) - 1
        atr_pct = ta.ATR(dataframe, timeperiod=14) / close
        dataframe["atr_ratio"] = atr_pct / atr_pct.rolling(336, min_periods=100).median()
        return dataframe

    @informative("1d", "BTC/{stake}", fmt="btc_{column}_1d")
    def populate_indicators_btc_1d(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema50"] = ta.EMA(dataframe, timeperiod=50)
        return dataframe

    def _breadth(self) -> pd.Series | None:
        """Share of whitelisted coins whose 1h close is above their 1h EMA200, per candle.
        Cached per newest candle so it is computed once per loop, not once per pair."""
        pairs = sorted(set(self.dp.current_whitelist()) | {f"BTC/{self.config['stake_currency']}"})
        frames = {p: self.dp.get_pair_dataframe(p, self.timeframe) for p in pairs}
        frames = {p: f for p, f in frames.items() if f is not None and len(f) > 200}
        if not frames:
            return None
        key = (tuple(sorted(frames)), max(f["date"].iat[-1] for f in frames.values()))
        if getattr(self, "_breadth_key", None) != key:
            up = {p: pd.Series((f["close"] > ta.EMA(f, timeperiod=200)).astype(float).values,
                               index=f["date"]).where(f["close"].notna().values)
                  for p, f in frames.items()}
            self._breadth_cache = pd.DataFrame(up).mean(axis=1)
            self._breadth_key = key
        return self._breadth_cache

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        df["ema20"] = ta.EMA(df, timeperiod=20)
        df["ema50"] = ta.EMA(df, timeperiod=50)
        df["ema200"] = ta.EMA(df, timeperiod=200)
        df["atr"] = ta.ATR(df, timeperiod=14)
        df["atr_pct"] = df["atr"] / df["close"]
        df["atr_pct_med"] = df["atr_pct"].rolling(336, min_periods=100).median()
        df["adx"] = ta.ADX(df, timeperiod=14)
        df["rsi"] = ta.RSI(df, timeperiod=14)
        df["vol_ratio"] = df["volume"] / df["volume"].rolling(24).mean().shift(1)
        df["ret_168"] = df["close"] / df["close"].shift(168) - 1
        # Donchian channels for every value the hyperopt space can use
        # .range = all candidate values while hyperopting, just the current value otherwise
        channels = {f"dc_high_{n}": df["high"].rolling(n).max().shift(1) for n in self.breakout_len.range}
        channels |= {f"exit_low_{n}": df["low"].rolling(n).min().shift(1) for n in self.exit_len.range}
        df = pd.concat([df, pd.DataFrame(channels, index=df.index)], axis=1)
        df["dc_high"] = df[f"dc_high_{self.breakout_len.value}"]
        df["exit_low"] = df[f"exit_low_{self.exit_len.value}"]
        df["stop_dist"] = (self.atr_mult.value * df["atr_pct"]).clip(self.stop_min.value, self.stop_max.value)
        breadth = self._breadth() if self.dp is not None else None
        df["breadth"] = df["date"].map(breadth) if breadth is not None else np.nan
        return df

    # ------------------------------------------------------------------ signals
    def _market_ok(self, df: DataFrame) -> pd.Series:
        ok = (
            (df["btc_ret_24"] > -self._hs("btc_drop_24h"))
            & (df["btc_ret_4"] > -self._hs("btc_drop_4h"))
            & (df["btc_atr_ratio"].fillna(1.0) < self._hs("btc_vol_spike"))
        )
        if self._hs("btc_regime_filter"):
            ok &= df["btc_close_1d"] > df["btc_ema50_1d"]
        if self._hs("breadth_min"):
            ok &= df["breadth"].fillna(0.0) >= self._hs("breadth_min")
        return ok

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        is_btc = metadata["pair"].startswith("BTC/")
        dc_high = df[f"dc_high_{self.breakout_len.value}"]

        trend = (
            (df["close"] > df["ema200"]) & (df["ema50"] > df["ema200"])
            & (df["close_4h"] > df["ema50_4h"]) & (df["ema50_rising_4h"] == 1)
        )
        breakout = df["close"] > dc_high
        vola_ok = (
            (df["atr_pct"] > self.atr_pct_min.value) & (df["atr_pct"] < self.atr_pct_max.value)
            & (df["atr_pct"] < 2.5 * df["atr_pct_med"])
        )
        quality = (
            (df["adx"] > self.adx_min.value) & (df["rsi"] < self.rsi_max.value)
            & ((df["close"] - df["ema20"]) < self.extension_atr.value * df["atr"])
        )
        rel_strength = True if is_btc else (df["ret_168"] > df["btc_ret_168"])
        base = trend & breakout & vola_ok & quality & rel_strength & self._market_ok(df) & (df["volume"] > 0)

        strong = base & (df["vol_ratio"] > self.vol_mult.value)
        df.loc[strong, ["enter_long", "enter_tag"]] = (1, "breakout")

        if self._is_live() and self._hs("news_enabled"):
            # News can only help on the newest candle (we have no historical news).
            info = self._news_for_pair(metadata["pair"])
            if info and info.get("boost") and not info.get("block"):
                last = df.index[-1]
                weak = base & (df["vol_ratio"] > self._hs("news_vol_mult")) & ~strong
                if bool(weak.loc[last]):
                    df.loc[last, ["enter_long", "enter_tag"]] = (1, "breakout_news")
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        exit_low = df[f"exit_low_{self.exit_len.value}"]
        trend_break = (df["close"] < exit_low) & (df["close"] < df["ema50"])
        df.loc[trend_break, ["exit_long", "exit_tag"]] = (1, "trend_break")
        return df

    # ------------------------------------------------------------------ position sizing
    def custom_stake_amount(self, pair: str, current_time: datetime, current_rate: float,
                            proposed_stake: float, min_stake: float | None, max_stake: float,
                            leverage: float, entry_tag: str | None, side: str, **kwargs) -> float:
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is None or df.empty or pd.isna(df["stop_dist"].iat[-1]):
            return proposed_stake
        return self.position_size(
            equity=self.wallets.get_total_stake_amount(),
            stop_dist=float(df["stop_dist"].iat[-1]),
            risk_per_trade=self._hs("risk_per_trade"),
            max_fraction=self._hs("max_position_fraction"),
            min_stake=min_stake or 0.0,
            max_stake=max_stake,
        )

    @staticmethod
    def position_size(equity: float, stop_dist: float, risk_per_trade: float,
                      max_fraction: float, min_stake: float, max_stake: float) -> float:
        """stake so that hitting the stop loses `risk_per_trade` of equity, within caps."""
        if equity <= 0 or stop_dist <= 0:
            return 0.0
        stake = min(equity * risk_per_trade / stop_dist, equity * max_fraction, max_stake)
        if stake < min_stake:
            # Small accounts: use exchange minimum if we can afford it, else skip trade.
            return min_stake if min_stake <= max_stake else 0.0
        return stake

    # ------------------------------------------------------------------ stops
    def _entry_stop_dist(self, pair: str, trade: Trade) -> float:
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is not None and not df.empty:
            before = df.loc[df["date"] < trade.open_date_utc, "stop_dist"].dropna()
            if not before.empty:
                return float(before.iat[-1])
        return float(self.stop_max.value)

    def custom_stoploss(self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
                        current_profit: float, after_fill: bool, **kwargs) -> float | None:
        init_stop = trade.get_custom_data("init_stop")
        if init_stop is None:
            init_stop = trade.open_rate * (1 - self._entry_stop_dist(pair, trade))
            trade.set_custom_data("init_stop", init_stop)

        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        atr = float(df["atr"].iat[-1]) if df is not None and not df.empty else 0.0
        stop = self.stop_price(
            open_rate=trade.open_rate, init_stop=init_stop, max_rate=trade.max_rate or trade.open_rate,
            atr=atr, fee=(trade.fee_open or 0.001) + (trade.fee_close or 0.001),
            breakeven_r=self.breakeven_r.value, trail_r=self.trail_r.value, trail_atr=self.trail_atr.value,
        )
        return stoploss_from_absolute(stop, current_rate, is_short=False)

    @staticmethod
    def stop_price(open_rate: float, init_stop: float, max_rate: float, atr: float, fee: float,
                   breakeven_r: float, trail_r: float, trail_atr: float) -> float:
        risk = open_rate - init_stop  # 1R in price
        stop = init_stop
        if risk > 0 and max_rate >= open_rate + breakeven_r * risk:
            stop = max(stop, open_rate * (1 + fee + 0.001))  # break-even incl. fees
        if risk > 0 and atr > 0 and max_rate >= open_rate + trail_r * risk:
            stop = max(stop, max_rate - trail_atr * atr)
        return stop

    # ------------------------------------------------------------------ daily loss limit
    def _realised_today(self, now: datetime) -> float:
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        trades = Trade.get_trades_proxy(is_open=False, close_date=day_start)
        return float(sum(t.close_profit_abs or 0.0 for t in trades))

    def daily_loss_hit(self, now: datetime) -> bool:
        realised = self._realised_today(now)
        if realised >= 0:
            return False
        equity_now = self.wallets.get_total_stake_amount() if self.wallets else 0.0
        start_equity = equity_now - realised
        return start_equity > 0 and -realised / start_equity >= self._hs("daily_loss_limit")

    def _check_daily_limit(self, now: datetime) -> bool:
        day = now.strftime("%Y-%m-%d")
        if self._daily_lock_day == day:
            return True
        if self.daily_loss_hit(now):
            self._daily_lock_day = day
            until = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            self.lock_pair("*", until, reason="daily_loss_limit")
            self._notify("daily", f"Daily loss limit ({self._hs('daily_loss_limit'):.0%}) reached. "
                                  f"No new buys until {until:%Y-%m-%d %H:%M} UTC. Open trades keep their stops.")
            return True
        return False

    # ------------------------------------------------------------------ news
    def _load_news(self) -> dict[str, Any]:
        now = time.time()
        if now - self._news_checked < 30:
            return self._news_cache
        self._news_checked = now
        try:
            mtime = os.path.getmtime(self._news_path)
        except OSError:
            self._news_cache = {}
            return self._news_cache
        if mtime != self._news_mtime:
            try:
                self._news_cache = json.loads(self._news_path.read_text())
                self._news_mtime = mtime
            except (OSError, ValueError):
                logger.warning("news_state.json unreadable, keeping previous state")
        return self._news_cache

    def news_status(self, now: datetime | None = None) -> tuple[str, dict[str, Any]]:
        """('ok'|'stale'|'missing', state)"""
        state = self._load_news()
        if not state:
            return "missing", {}
        gen = state.get("generated_at")
        try:
            gen_dt = datetime.fromisoformat(gen.replace("Z", "+00:00"))
        except (AttributeError, ValueError):
            return "stale", state
        now = now or datetime.now(timezone.utc)
        if now - gen_dt > timedelta(minutes=self._hs("news_stale_minutes")):
            return "stale", state
        return "ok", state

    def _news_for_pair(self, pair: str) -> dict[str, Any] | None:
        status, state = self.news_status()
        if status != "ok":
            return None
        return (state.get("coins") or {}).get(pair.split("/")[0].upper())

    def _notify(self, key: str, msg: str) -> None:
        """Telegram message, sent once per distinct (key, msg)."""
        if self._notified.get(key) == msg:
            return
        self._notified[key] = msg
        logger.info(msg)
        if self.dp is not None:
            self.dp.send_msg(msg)

    # ------------------------------------------------------------------ callbacks
    def bot_loop_start(self, current_time: datetime, **kwargs) -> None:
        self._check_daily_limit(current_time)
        if self._is_live() and self._hs("news_enabled"):
            status, state = self.news_status(current_time)
            if status != "ok":
                self._notify("news_stale", f"News feed is {status}: news filters inactive"
                             + (", new buys paused." if self._hs("news_block_when_stale") else "."))
            else:
                self._notified.pop("news_stale", None)

    def confirm_trade_entry(self, pair: str, order_type: str, amount: float, rate: float,
                            time_in_force: str, current_time: datetime, entry_tag: str | None,
                            side: str, **kwargs) -> bool:
        if self._check_daily_limit(current_time):
            return False
        if not (self._is_live() and self._hs("news_enabled")):
            return True
        status, state = self.news_status(current_time)
        if status != "ok":
            return not self._hs("news_block_when_stale")
        glob = state.get("global") or {}
        if glob.get("block"):
            self._notify("global", f"Buys paused by exchange-level news: {(glob.get('reasons') or ['?'])[0]}")
            return False
        info = (state.get("coins") or {}).get(pair.split("/")[0].upper())
        if info and (info.get("block") or info.get("exit")):
            top = (info.get("headlines") or [""])[0]
            self._notify(f"block_{pair}", f"Skipped buy {pair}: bad news (score {info.get('score')}). {top}")
            return False
        return True

    def custom_exit(self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
                    current_profit: float, **kwargs) -> str | None:
        if self._is_live() and self._hs("news_enabled"):
            info = self._news_for_pair(pair)
            if info and info.get("exit"):
                top = (info.get("headlines") or [""])[0]
                self._notify(f"exit_{pair}", f"Selling {pair} on bad news: {top}")
                return "news_exit"
        return None
