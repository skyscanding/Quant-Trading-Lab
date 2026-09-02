"""FX rates via yfinance — 24/5 price context for the W2 monitor.

Yahoo quotes currency pairs as ``<PAIR>=X`` (e.g. ``EURUSD=X``); this module
maps a plain pair name onto that convention and returns the latest close.
"""
from __future__ import annotations

import logging
import re

import yfinance as yf

from ..contracts.schemas import Quote
from ..models import utcnow

log = logging.getLogger("news_agent.data.fx")

_PAIR_RE = re.compile(r"^[A-Z]{6}$")
# Widest normal gap between an FX bar and a poll (Fri close -> Sun poll); past
# this the last close is stale enough to flag. Labelled, never gated (§10 Q6).
MAX_STALE_DAYS = 4

_CCY = {"USD", "EUR", "JPY", "GBP", "CHF", "AUD", "NZD", "CAD",
        "CNY", "CNH", "SEK", "NOK", "DKK", "MXN", "SGD", "HKD"}


def is_fx_pair(symbol: str) -> bool:
    """Structural check: 6 letters, both halves known ISO currency codes.

    Used instead of a quote lookup to recognize FX symbols — equity quote
    endpoints 404 on currency pairs, so they must never gate FX.
    """
    s = (symbol or "").strip().upper().replace("/", "")
    return len(s) == 6 and s[:3] in _CCY and s[3:] in _CCY


def get_fx_quote(pair: str) -> Quote | None:
    """Latest FX rate for a 6-letter pair as a :class:`Quote`, or ``None``.

    The venue bar date (``df.index[-1]``) is carried into ``as_of`` with
    ``level="close"`` and ``delay_minutes=None`` (yfinance declares no delay —
    the age is *measured* from ``as_of``, not claimed). A bar older than
    :data:`MAX_STALE_DAYS` is flagged with a warning but never suppressed
    (staleness is labelled, not gated). ``None`` on invalid input or any
    failure (fail-open, logged); never raises.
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
        if rate <= 0:
            log.warning("non-positive fx rate for %s: %s", raw, rate)
            return None
        as_of = df.index[-1].isoformat()
        q = Quote(symbol=raw, asset="fx", status="ok", level="close",
                  observed_at=utcnow().isoformat(), price=rate, as_of=as_of,
                  delay_minutes=None, source="yfinance")
        age = q.age_seconds()
        if age is not None and age > MAX_STALE_DAYS * 86400:
            log.warning("fx %s stale: last bar %s is %.1f days old",
                        raw, as_of, age / 86400)
        return q
    except Exception as exc:  # noqa: BLE001  (fail-open by contract)
        log.warning("fx rate failed for %s: %s", raw, exc)
        return None


def get_fx_rate(pair: str) -> float | None:
    """Latest rate for a 6-letter FX pair, or ``None`` (fail-open).

    Thin float shim over :func:`get_fx_quote`, preserving the pre-P2-2 contract
    for ``feed.py`` / ``engine.py`` callers that only need the number.
    """
    q = get_fx_quote(pair)
    return q.price if q is not None else None
