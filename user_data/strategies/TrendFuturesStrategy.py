"""
TrendFuturesStrategy v3 - Binance USDT-M futures, LONG and SHORT, isolated margin.

Simple trend following. The risk mode (PROFILE in .env: steady | bold | max) sets the numbers,
see user_data/config.profile-*.json and README "Futures bot" for the test results of each mode.

  coins      the most ESTABLISHED coins (highest median daily volume over the past year):
             steady 10, bold 20, max 70. Chosen daily by the intel service.
  long       4h close above the highest high of the previous 20 days
  short      4h close below the lowest low of the previous 20 days
  stop       5 x ATR from entry (2%..40%), resting on Binance. It is tightened ONLY when a 4h candle
             closes, to 5 x ATR behind the best close - never on spikes inside a candle
  conviction 0-2 points: +1 the trade agrees with BTC's daily trend (EMA50), +1 it is on the side
             that RECEIVES funding (3-day sum), i.e. not the crowded side
  size       risk at the initial stop goes from risk_per_trade (0 points) to risk_high_conviction (2)
  leverage   as high as the stop allows (liquidation always sits well beyond the stop), up to the
             mode's max_leverage. It only frees margin: the money at risk is set by "size".
  entries    only in the first 30 minutes after the candle that gave the signal (no stale signals)

Plus (not part of the backtest): Binance-level news pause, coin news (bad news blocks and
closes longs, good news blocks and closes shorts). Daily loss limit.
"""
from __future__ import annotations

import json
import logging
import math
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
    "max_leverage": 1.0,  # the code never goes above HARD_MAX_LEVERAGE, whatever the config says
    "risk_per_trade": 0.01,  # equity lost at the initial stop, weakest signals
    "risk_high_conviction": 0.01,  # same, strongest signals
    "max_position_fraction": 0.1667,  # max margin in one trade
    "daily_loss_limit": 0.10,
    "news_enabled": True,
    "news_stale_minutes": 120,
    "news_block_when_stale": False,
    # backtests only: {"YYYY-MM-DD": [top coins from that day on]} so a backtest trades the
    # coins that were established THEN, not the ones we know today. Ignored in live trading.
    "universe_history": "universe_history_10.json",
}
HARD_MAX_LEVERAGE = 10.0


class TrendFuturesStrategy(IStrategy):
    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "4h"
    startup_candle_count = 240  # 120-candle channel + ATR warm-up

    minimal_roi = {"0": 100.0}
    stoploss = -0.85  # emergency floor (fraction of margin); the real stop is custom_stoploss and always tighter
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

    # ------------------------------------------------------------------ conviction ("how good are the odds")
    def _uses_conviction(self) -> bool:
        return float(self._fs("risk_high_conviction")) > float(self._fs("risk_per_trade"))

    def _btc(self) -> str:
        stake = self.config.get("stake_currency", "USDT")
        return f"BTC/{stake}:{stake}"

    def informative_pairs(self) -> list:
        if not self._uses_conviction():
            return []
        return [(self._btc(), "1d")] + [(p, "1h", "funding_rate") for p in self.dp.current_whitelist()]

    def add_conviction(self, df: DataFrame, btc_1d: DataFrame | None, funding: DataFrame | None) -> DataFrame:
        """Points per side, using only what was known when the 4h candle closed. Missing data = no point."""
        close_t = df["date"] + pd.Timedelta(self.timeframe)
        cl, cs = pd.Series(0, index=df.index), pd.Series(0, index=df.index)
        if btc_1d is not None and len(btc_1d) > 60:
            known = pd.DatetimeIndex(btc_1d["date"] + pd.Timedelta(days=1))  # a daily candle counts once closed
            up = (btc_1d["close"] > ta.EMA(btc_1d, timeperiod=50)).to_numpy()
            pos = known.searchsorted(pd.DatetimeIndex(close_t), side="right") - 1
            ok = pos >= 50
            bull = pd.Series(up[pos.clip(0)], index=df.index)
            cl += (ok & bull).astype(int)
            cs += (ok & ~bull).astype(int)
        if funding is not None and len(funding):
            t = pd.DatetimeIndex(funding["date"])
            total = pd.concat([pd.Series([0.0]), funding["open"].fillna(0.0)]).cumsum().to_numpy()
            end = t.searchsorted(pd.DatetimeIndex(close_t), side="left")
            start = t.searchsorted(pd.DatetimeIndex(close_t - pd.Timedelta(hours=72)), side="left")
            f72 = total[end] - total[start]  # > 0: longs paid shorts
            cl += (f72 < 0).astype(int)
            cs += (f72 > 0).astype(int)
        df["conv_long"], df["conv_short"] = cl, cs
        return df

    def risk_for(self, entry_tag: str | None) -> float:
        low, high = float(self._fs("risk_per_trade")), float(self._fs("risk_high_conviction"))
        m = re.search(r"_c([012])$", entry_tag or "")
        return low + (high - low) * int(m.group(1)) / 2 if m else low

    # ------------------------------------------------------------------ indicators + signals
    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        df["atr"] = ta.ATR(df, timeperiod=14)
        df["entry_high"] = df["high"].rolling(self.entry_len).max().shift(1)
        df["entry_low"] = df["low"].rolling(self.entry_len).min().shift(1)
        df["stop_dist"] = (self.atr_mult * df["atr"] / df["close"]).clip(self.stop_min, self.stop_max)
        if self._uses_conviction():
            btc = self.dp.get_pair_dataframe(self._btc(), "1d")
            fund = self.dp.get_pair_dataframe(metadata["pair"], "1h", candle_type="funding_rate")
            df = self.add_conviction(df, btc, fund)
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
        if "conv_long" in df:  # ..._c0 / _c1 / _c2: decides the size, and shows up in Telegram
            for side in ("long", "short"):
                on = df[f"enter_{side}"] == 1 if f"enter_{side}" in df else pd.Series(False, index=df.index)
                df.loc[on, "enter_tag"] = f"breakout_{side}_c" + df.loc[on, f"conv_{side}"].astype(str)
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return dataframe  # exits: trailing stop, news, or you

    # ------------------------------------------------------------------ leverage + size
    def leverage(self, pair: str, current_time: datetime, current_rate: float, proposed_leverage: float,
                 max_leverage: float, entry_tag: str | None, side: str, **kwargs) -> float:
        ceiling = min(float(self._fs("max_leverage")), HARD_MAX_LEVERAGE, max_leverage)
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if ceiling <= 1 or df is None or df.empty or pd.isna(df["stop_dist"].iat[-1]):
            return 1.0
        return self.safe_leverage(float(df["stop_dist"].iat[-1]), ceiling)

    @staticmethod
    def safe_leverage(stop_dist: float, ceiling: float) -> float:
        """Highest whole leverage that keeps liquidation at least 25% further away than the stop
        (2% allowance for Binance's maintenance margin)."""
        return max(1.0, float(min(math.floor(1 / (stop_dist * 1.25 + 0.02)), math.floor(ceiling))))

    def custom_stake_amount(self, pair: str, current_time: datetime, current_rate: float,
                            proposed_stake: float, min_stake: float | None, max_stake: float,
                            leverage: float, entry_tag: str | None, side: str, **kwargs) -> float:
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is None or df.empty or pd.isna(df["stop_dist"].iat[-1]):
            return proposed_stake
        return self.margin_size(
            equity=self.wallets.get_total_stake_amount(),
            stop_dist=float(df["stop_dist"].iat[-1]),
            risk_per_trade=self.risk_for(entry_tag),
            max_fraction=self._fs("max_position_fraction"),
            leverage=leverage,
            min_stake=min_stake or 0.0,
            max_stake=max_stake,
        )

    @staticmethod
    def margin_size(equity: float, stop_dist: float, risk_per_trade: float, max_fraction: float,
                    leverage: float, min_stake: float, max_stake: float) -> float:
        """Margin to post, so that a move of `stop_dist` against margin x leverage costs risk_per_trade
        of the equity. More leverage = less margin for the same money at risk."""
        if equity <= 0 or stop_dist <= 0:
            return 0.0
        margin = min(equity * risk_per_trade / (stop_dist * leverage), equity * max_fraction, max_stake)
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
