"""Daily OHLCV bars + Wilder's ATR — numeric base for ATR SL/TP (W1-C2).

Ported from ``Trading_agent/trading_agent/data/daily.py`` minus the ``ta``
indicator stack: the signal engine only needs raw bars and ATR(14), so the
ATR is computed here with an explicit, golden-tested Wilder recursion
instead of pulling in another dependency.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

import pandas as pd
import yfinance as yf

log = logging.getLogger("news_agent.data.daily")

_COLUMNS = ["open", "high", "low", "close", "volume"]


def get_daily_bars(symbol: str, lookback_days: int = 60) -> pd.DataFrame | None:
    """Daily OHLCV bars for ``symbol`` over the last ``lookback_days`` calendar days.

    Returns a DataFrame with lowercase columns ``open, high, low, close,
    volume`` and an ascending DatetimeIndex (one row per trading day), or
    ``None`` on any failure — bad symbol, empty response, network error
    (fail-open, error logged). Prices are as-traded (``auto_adjust=False``)
    so ATR-derived stop distances match the real tape.
    """
    sym = (symbol or "").strip().upper()
    if not sym or lookback_days <= 0:
        return None
    try:
        start = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).date()
        df = yf.Ticker(sym).history(start=start.isoformat(), interval="1d",
                                    auto_adjust=False)
        if df is None or df.empty:
            log.warning("no daily bars for %s", sym)
            return None
        df = df.rename(columns=str.lower)[_COLUMNS]
        df = df.dropna(subset=["open", "high", "low", "close"]).sort_index()
        if df.empty:
            return None
        return df
    except Exception as exc:  # noqa: BLE001  (fail-open by contract)
        log.warning("daily bars failed for %s: %s", sym, exc)
        return None


def compute_atr(bars: pd.DataFrame, period: int = 14) -> float | None:
    """Wilder's Average True Range over ``bars`` (as returned by get_daily_bars).

    Definition (Wilder, 1978):

        TR_t  = max(high_t - low_t, |high_t - close_{t-1}|, |low_t - close_{t-1}|)
        ATR_p = SMA(TR_2 .. TR_{p+1})                      # seed
        ATR_t = (ATR_{t-1} * (period - 1) + TR_t) / period # smoothing

    The first row yields no TR (it only supplies the first previous close),
    so at least ``period + 1`` rows are required. Returns the latest ATR as a
    float, or ``None`` on insufficient rows, missing ``high/low/close``
    columns, NaNs in the price data, or a non-positive ``period`` (fail-open).
    """
    if bars is None or period < 1:
        return None
    try:
        if not {"high", "low", "close"}.issubset(bars.columns):
            return None
        if len(bars) < period + 1:
            return None
        high = bars["high"].astype(float)
        low = bars["low"].astype(float)
        prev_close = bars["close"].astype(float).shift(1)
        # skipna=False: a NaN price must poison its TR (and fail open below),
        # not silently narrow the max to the non-NaN candidates.
        tr = pd.concat([high - low,
                        (high - prev_close).abs(),
                        (low - prev_close).abs()], axis=1).max(axis=1, skipna=False)
        tr = tr.iloc[1:]                    # drop row 1: no previous close
        if tr.isna().any():
            log.warning("NaN in true-range series; refusing to compute ATR")
            return None
        atr = float(tr.iloc[:period].mean())
        for value in tr.iloc[period:]:
            atr = (atr * (period - 1) + float(value)) / period
        return atr if math.isfinite(atr) else None
    except Exception as exc:  # noqa: BLE001  (fail-open by contract)
        log.warning("ATR computation failed: %s", exc)
        return None
