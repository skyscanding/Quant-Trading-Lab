"""Market-data adapter (W0.2) — the data foundation under the signal engine.

Ported from ``Trading_agent/trading_agent/data/{daily,extended,finnhub}.py``,
trimmed to what News_agent consumes:

- :func:`get_daily_bars` / :func:`compute_atr` — daily OHLCV + Wilder ATR(14)
  for the W1-C ATR-based SL/TP engine.
- :func:`get_quote` / :func:`validate_symbol` — single-quote lookup and the
  cached W1-B hallucinated-ticker gate.
- :func:`get_fx_rate` — FX rates (24/5) for the W2 monitor's price context.

Every function fails open: ``None`` (or ``False``) on any error, never an
exception to the caller.
"""
from __future__ import annotations

from .daily import compute_atr, get_daily_bars
from .fx import get_fx_quote, get_fx_rate
from .quotes import (clear_symbol_cache, get_quote, get_quote_result,
                     validate_symbol)

__all__ = [
    "get_daily_bars",
    "compute_atr",
    "get_quote",
    "get_quote_result",
    "validate_symbol",
    "clear_symbol_cache",
    "get_fx_rate",
    "get_fx_quote",
]
