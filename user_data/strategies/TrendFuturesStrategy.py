"""
TrendFuturesStrategy v2 - Binance USDT-M futures, LONG and SHORT, isolated margin, 1x.

Deliberately simple trend following (tested Apr 2021 - Dec 2026, see README "Futures bot"):

  coins      the 10 most ESTABLISHED coins (highest median daily volume over the past year),
             chosen daily by the intel service - not whatever is hyped this month
  long       4h close above the highest high of the previous 20 days
  short      4h close below the lowest low of the previous 20 days
  stop       5 x ATR from entry (2%..40%), resting on Binance. It is tightened ONLY when a 4h candle
             closes, to 5 x ATR behind the best close - never on spikes inside a candle
  size       1% of equity at risk per trade, max 1/6 of equity per position, max 6 positions
  entries    only in the first 30 minutes after the candle that gave the signal (no stale signals)

Plus (not part of the backtest): Binance-level news pause, coin news (bad news blocks and
closes longs, good news blocks and closes shorts), daily loss limit.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.enums import RunMode
from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, stoploss_from_absolute

logger = logging.getLogger(__name__)

FUTURES_DEFAULTS: dict[str, Any] = {
    "leverage": 1.0,  # tested: more risk mostly buys deeper drawdowns
    "max_leverage": 2.0,  # hard ceiling, whatever the config says
    "risk_per_trade": 0.01,  # equity lost at the initial stop
    "max_position_fraction": 0.1667,  # max margin in one trade (6 trades fit)
    "daily_loss_limit": 0.10,
    "news_enabled": True,
    "news_stale_minutes": 120,
    "news_block_when_stale": False,
    # backtests only: {"YYYY-MM-DD": [top-10 coins from that day on]} so a backtest trades the
    # coins that were established THEN, not the ones we know today. Ignored in live trading.
    "universe_history": "universe_history.json",
}


class TrendFuturesStrategy(IStrategy):
    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "4h"
    startup_candle_count = 240  # 120-candle channel + ATR warm-up

    minimal_roi = {"0": 100.0}
    stoploss = -0.5  # emergency floor (fraction of margin); the real stop is custom_stoploss
    use_custom_stoploss = True
    trailing_stop = False
    use_exit_signal = True
    exit_profit_only = False
    process_only_new_candles = True
    # Tested design enters at the candle open. Without this, a slot freed by a stop-out mid-candle
    # would be refilled from an hours-old signal (that caused 7 losing trades on 2026-08-22).
    ignore_buying_expired_candle_after = 1800

    order_types = {
        "entry": "limit",
        "exit": "limit",
        "emergency_exit": "market",
        "force_entry": "market",
        "force_exit": "market",
        "stoploss": "market",
        "stoploss_on_exchange": True,  # stop-market order lives on Binance
        "stoploss_on_exchange_interval": 60,
        "stoploss_price_type": "last",
    }

    # Middle of a wide plateau of settings that all work - not the best-scoring values. See README.
    entry_len = 120  # 20 days of 4h candles
    atr_mult = 5.0
    stop_min, stop_max = 0.02, 0.40

    # ------------------------------------------------------------------ setup
    def bot_start(self, **kwargs) -> None:
        self.fs: dict[str, Any] = {**FUTURES_DEFAULTS, **(self.config.get("futures_bot") or {})}
        ud = Path(self.config.get("user_data_dir", "user_data"))
        self._news_path = ud / "intel" / "news_state.json"
        self._news_cache: dict[str, Any] = {}
        self._news_mtime = 0.0
        self._news_checked = 0.0
        self._notified: dict[str, str] = {}
        self._daily_lock_day: str | None = None

    def _fs(self, key: str) -> Any:
        if not hasattr(self, "fs"):
            self.bot_start()
        return self.fs[key]

    def _is_live(self) -> bool:
        return self.dp is not None and self.dp.runmode in (RunMode.LIVE, RunMode.DRY_RUN)

    # ------------------------------------------------------------------ indicators + signals
    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        df["atr"] = ta.ATR(df, timeperiod=14)
        df["entry_high"] = df["high"].rolling(self.entry_len).max().shift(1)
        df["entry_low"] = df["low"].rolling(self.entry_len).min().shift(1)
        df["stop_dist"] = (self.atr_mult * df["atr"] / df["close"]).clip(self.stop_min, self.stop_max)
        return df

    def _in_universe(self, df: DataFrame, pair: str) -> pd.Series:
        """Backtests: was this coin in the top 10 when the candle closed? Live: the pairlist decides."""
        yes = pd.Series(True, index=df.index)
        name = self._fs("universe_history")
        if self._is_live() or not name:
            return yes
        path = Path(self.config.get("user_data_dir", "user_data")) / name
        if not path.exists():
            logger.warning("%s not found: backtest uses today's coin list (hindsight!)", path)
            return yes
        hist = json.loads(path.read_text())
        days = pd.DatetimeIndex(pd.to_datetime(sorted(hist), utc=True))
        member = pd.Series([pair.split("/")[0] in hist[d] for d in sorted(hist)], dtype=bool)
        close_day = (df["date"] + pd.Timedelta(self.timeframe)).dt.floor("D")
        pos = days.searchsorted(pd.DatetimeIndex(close_day), side="right") - 1
        return pd.Series([bool(member.iat[i]) if i >= 0 else False for i in pos], index=df.index)

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        ok = self._in_universe(df, metadata["pair"]) & (df["volume"] > 0) & (df["atr"] > 0)
        df.loc[ok & (df["close"] > df["entry_high"]), ["enter_long", "enter_tag"]] = (1, "breakout_long")
        df.loc[ok & (df["close"] < df["entry_low"]), ["enter_short", "enter_tag"]] = (1, "breakout_short")
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return dataframe  # exits: trailing stop, news, or you

    # ------------------------------------------------------------------ leverage + size
    def leverage(self, pair: str, current_time: datetime, current_rate: float, proposed_leverage: float,
                 max_leverage: float, entry_tag: str | None, side: str, **kwargs) -> float:
        wanted = min(float(self._fs("leverage")), float(self._fs("max_leverage")))
        return max(1.0, min(wanted, max_leverage))

    def custom_stake_amount(self, pair: str, current_time: datetime, current_rate: float,
                            proposed_stake: float, min_stake: float | None, max_stake: float,
                            leverage: float, entry_tag: str | None, side: str, **kwargs) -> float:
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is None or df.empty or pd.isna(df["stop_dist"].iat[-1]):
            return proposed_stake
        return self.margin_size(
            equity=self.wallets.get_total_stake_amount(),
            stop_dist=float(df["stop_dist"].iat[-1]),
            risk_per_trade=self._fs("risk_per_trade"),
            max_fraction=self._fs("max_position_fraction"),
            leverage=leverage,
            min_stake=min_stake or 0.0,
            max_stake=max_stake,
        )

    @staticmethod
    def margin_size(equity: float, stop_dist: float, risk_per_trade: float, max_fraction: float,
                    leverage: float, min_stake: float, max_stake: float) -> float:
        """Margin to post. Losing `stop_dist` on the notional (margin x leverage) costs
        risk_per_trade x leverage of equity at most - leverage scales risk on purpose."""
        if equity <= 0 or stop_dist <= 0:
            return 0.0
        margin = min(equity * risk_per_trade / stop_dist, equity * max_fraction, max_stake)
        if margin < min_stake:  # Binance minimum order: round up, but never past the position cap
            return min_stake if min_stake <= min(max_stake, equity * max_fraction) else 0.0
        return margin

    # ------------------------------------------------------------------ stops
    def _entry_stop_dist(self, pair: str, trade: Trade) -> float:
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is not None and not df.empty:
            before = df.loc[df["date"] < trade.open_date_utc, "stop_dist"].dropna()
            if not before.empty:
                return float(before.iat[-1])
        return self.stop_max

    def current_stop(self, pair: str, trade: Trade) -> float:
        init_stop = trade.get_custom_data("init_stop")
        if init_stop is None:
            d = self._entry_stop_dist(pair, trade)
            init_stop = trade.open_rate * (1 + d if trade.is_short else 1 - d)
            trade.set_custom_data("init_stop", init_stop)
        stop = init_stop
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is not None and not df.empty:
            entry_candle = pd.Timestamp(trade.open_date_utc).floor(self.timeframe)
            held = df.loc[df["date"] >= entry_candle]  # candles closed since entry
            stop = self.trail_stop(trade.is_short, init_stop, trade.open_rate, held["close"], held["atr"],
                                   self.atr_mult)
        return stop

    def custom_stoploss(self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
                        current_profit: float, after_fill: bool, **kwargs) -> float | None:
        stop = self.current_stop(pair, trade)
        return stoploss_from_absolute(stop, current_rate, is_short=trade.is_short, leverage=trade.leverage)

    @staticmethod
    def trail_stop(is_short: bool, init_stop: float, open_rate: float, closes: pd.Series, atrs: pd.Series,
                   mult: float) -> float:
        """Initial stop, tightened at each candle close to mult x ATR behind the best close so far."""
        if closes.empty:
            return init_stop
        if is_short:
            level = (closes.cummin().clip(upper=open_rate) + mult * atrs).min()
            return init_stop if pd.isna(level) else min(init_stop, float(level))
        level = (closes.cummax().clip(lower=open_rate) - mult * atrs).max()
        return init_stop if pd.isna(level) else max(init_stop, float(level))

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
        start = equity_now - realised
        return start > 0 and -realised / start >= self._fs("daily_loss_limit")

    def _check_daily_limit(self, now: datetime) -> bool:
        day = now.strftime("%Y-%m-%d")
        if self._daily_lock_day == day:
            return True
        if self.daily_loss_hit(now):
            self._daily_lock_day = day
            until = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            self.lock_pair("*", until, reason="daily_loss_limit")
            self._notify("daily", f"[futures] Daily loss limit ({self._fs('daily_loss_limit'):.0%}) reached. "
                                  f"No new trades until {until:%Y-%m-%d %H:%M} UTC.")
            return True
        return False

    # ------------------------------------------------------------------ news (same files as spot bot)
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
        state = self._load_news()
        if not state:
            return "missing", {}
        try:
            gen = datetime.fromisoformat(state["generated_at"].replace("Z", "+00:00"))
        except (KeyError, AttributeError, ValueError):
            return "stale", state
        now = now or datetime.now(timezone.utc)
        if now - gen > timedelta(minutes=self._fs("news_stale_minutes")):
            return "stale", state
        return "ok", state

    def _news_for_pair(self, pair: str) -> dict[str, Any] | None:
        status, state = self.news_status()
        if status != "ok":
            return None
        return (state.get("coins") or {}).get(self.news_symbol(pair))

    @staticmethod
    def news_symbol(pair: str) -> str:
        """Coin symbol used by the news files: 1000PEPE/USDT:USDT -> PEPE."""
        return re.sub(r"^1(?:000)+(?=[A-Z])", "", pair.split("/")[0].upper())

    @staticmethod
    def news_against(info: dict[str, Any] | None, is_short: bool, for_exit: bool) -> bool:
        """Is the news against this side? Bad news hurts longs, good news hurts shorts."""
        if not info:
            return False
        if is_short:
            return bool(info.get("boost")) or float(info.get("score", 0)) >= (6 if for_exit else 3)
        return bool(info.get("exit")) if for_exit else bool(info.get("block") or info.get("exit"))

    def _notify(self, key: str, msg: str) -> None:
        if self._notified.get(key) == msg:
            return
        self._notified[key] = msg
        logger.info(msg)
        if self.dp is not None:
            self.dp.send_msg(msg)

    # ------------------------------------------------------------------ callbacks
    def bot_loop_start(self, current_time: datetime, **kwargs) -> None:
        self._check_daily_limit(current_time)
        if self._is_live() and self._fs("news_enabled"):
            status, _ = self.news_status(current_time)
            if status != "ok":
                self._notify("news_stale", f"[futures] News feed is {status}: news filters inactive.")
            else:
                self._notified.pop("news_stale", None)

    def confirm_trade_entry(self, pair: str, order_type: str, amount: float, rate: float,
                            time_in_force: str, current_time: datetime, entry_tag: str | None,
                            side: str, **kwargs) -> bool:
        if self._check_daily_limit(current_time):
            return False
        if not (self._is_live() and self._fs("news_enabled")):
            return True
        status, state = self.news_status(current_time)
        if status != "ok":
            return not self._fs("news_block_when_stale")
        glob = state.get("global") or {}
        if glob.get("block"):
            self._notify("global", f"[futures] Entries paused by exchange-level news: "
                                   f"{(glob.get('reasons') or ['?'])[0]}")
            return False
        info = (state.get("coins") or {}).get(self.news_symbol(pair))
        if self.news_against(info, side == "short", for_exit=False):
            top = (info.get("headlines") or [""])[0]
            self._notify(f"block_{pair}_{side}", f"[futures] Skipped {side} {pair}: news against it "
                                                 f"(score {info.get('score')}). {top}")
            return False
        return True

    def custom_exit(self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
                    current_profit: float, **kwargs) -> str | None:
        # When volatility shrinks, the new stop can land beyond the current price. Freqtrade ignores a
        # stop on the wrong side, so close the trade here instead.
        stop = self.current_stop(pair, trade)
        if (current_rate >= stop) if trade.is_short else (current_rate <= stop):
            return "trail_close"
        if self._is_live() and self._fs("news_enabled"):
            info = self._news_for_pair(pair)
            if self.news_against(info, trade.is_short, for_exit=True):
                top = (info.get("headlines") or [""])[0]
                side = "short" if trade.is_short else "long"
                self._notify(f"exit_{pair}", f"[futures] Closing {side} {pair} on news: {top}")
                return "news_exit"
        return None
