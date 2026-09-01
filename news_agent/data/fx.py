"""FX rates via yfinance — 24/5 price context for the W2 monitor.

Yahoo quotes currency pairs as ``<PAIR>=X`` (e.g. ``EURUSD=X``); this module
maps a plain pair name onto that convention and returns the latest close.
"""
from __future__ import annotations

import logging
import re

import yfinance as yf

log = logging.getLogger("news_agent.data.fx")

_PAIR_RE = re.compile(r"^[A-Z]{6}$")

_CCY = {"USD", "EUR", "JPY", "GBP", "CHF", "AUD", "NZD", "CAD",
        "CNY", "CNH", "SEK", "NOK", "DKK", "MXN", "SGD", "HKD"}


def is_fx_pair(symbol: str) -> bool:
    """Structural check: 6 letters, both halves known ISO currency codes.

    Used instead of a quote lookup to recognize FX symbols — equity quote
    endpoints 404 on currency pairs, so they must never gate FX.
    """
    s = (symbol or "").strip().upper().replace("/", "")
    return len(s) == 6 and s[:3] in _CCY and s[3:] in _CCY


def get_fx_rate(pair: str) -> float | None:
    """Latest rate for a 6-letter FX pair, e.g. ``"EURUSD"`` or ``"USDJPY"``.

    Accepts ``"EUR/USD"``, lowercase, and a trailing ``=X`` as conveniences;
    anything that does not normalize to six letters is rejected without a
    network call. Returns the most recent daily close from yfinance, or
    ``None`` on any failure (fail-open, logged). Never raises.
    """
    raw = (pair or "").strip().upper().replace("/", "")
    raw = raw.removesuffix("=X")
    if not _PAIR_RE.match(raw):
        log.warning("invalid fx pair %r", pair)
        return None
    try:
        df = yf.Ticker(f"{raw}=X").history(period="5d", interval="1d")
        if df is None or df.empty:
            log.warning("no fx data for %s", raw)
            return None
        rate = float(df["Close"].iloc[-1])
        return rate if rate > 0 else None
    except Exception as exc:  # noqa: BLE001  (fail-open by contract)
        log.warning("fx rate failed for %s: %s", raw, exc)
        return None
