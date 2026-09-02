"""Single-quote lookup + symbol validation — the W1-B2 hallucinated-ticker gate.

Providers, tried in order (a provider without keys is silently skipped):

1. Finnhub ``/quote`` (``FINNHUB_API_KEY``) — free tier, 60 calls/min.
2. Alpaca snapshot (``ALPACA_API_KEY`` + ``ALPACA_SECRET_KEY``; legacy
   ``ALPACA_API_SECRET`` also accepted) — IEX feed on the free plan.

Ported from ``Trading_agent/trading_agent/data/{finnhub,extended}.py``
(requests -> httpx, class client -> plain functions). All failures return
``None``/``False`` (fail-open, logged) — never an exception to the caller.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

import httpx

from ..config import _load_dotenv
from ..contracts.schemas import Quote
from ..models import utcnow

log = logging.getLogger("news_agent.data.quotes")

FINNHUB_BASE = "https://finnhub.io/api/v1"
ALPACA_DATA_URL = "https://data.alpaca.markets/v2"
_TIMEOUT = 10.0

# validate_symbol memo: symbol -> resolvable? Caches hits AND misses so a
# batch of extracted tickers costs at most one lookup each per process.
_symbol_cache: dict[str, bool] = {}


def _env(name: str, *fallbacks: str) -> str:
    """Env lookup at call time (after .env defaults), '' if absent."""
    _load_dotenv()
    for key in (name, *fallbacks):
        value = os.environ.get(key)
        if value:
            return value
    return ""


def _unix_to_iso(t) -> str | None:
    """UNIX epoch seconds -> ISO8601 UTC, or None when absent/unparseable."""
    try:
        if not t:
            return None
        return datetime.fromtimestamp(int(t), tz=timezone.utc).isoformat()
    except Exception:       # noqa: BLE001  (a bad timestamp is just "no as_of")
        return None


def _no_provider(symbol: str) -> Quote:
    return Quote(symbol=symbol, asset="equity", status="no_provider",
                 level="unknown", observed_at=utcnow().isoformat(), source="")


def _finnhub_quote(symbol: str) -> Quote:
    """Finnhub /quote as a :class:`Quote` carrying the CAUSE of any miss.

    ``no_provider`` without a key, ``provider_error`` on HTTP/exception,
    ``not_found`` on Finnhub's ``c=0`` sentinel, else ``ok`` (tick, delay 0).
    """
    now = utcnow().isoformat()
    token = _env("FINNHUB_API_KEY")
    if not token:
        return _no_provider(symbol)
    try:
        resp = httpx.get(f"{FINNHUB_BASE}/quote",
                         params={"symbol": symbol, "token": token},
                         timeout=_TIMEOUT)
        if resp.status_code != 200:
            log.warning("finnhub quote %s: HTTP %s", symbol, resp.status_code)
            return Quote(symbol=symbol, asset="equity", status="provider_error",
                         level="unknown", observed_at=now, source="finnhub",
                         detail=f"HTTP {resp.status_code}")
        data = resp.json()
        price = float(data.get("c") or 0.0)
        if price <= 0:                      # Finnhub's "unknown symbol" sentinel
            return Quote(symbol=symbol, asset="equity", status="not_found",
                         level="unknown", observed_at=now, source="finnhub")
        return Quote(symbol=symbol, asset="equity", status="ok", level="tick",
                     observed_at=now, price=price, as_of=_unix_to_iso(data.get("t")),
                     delay_minutes=0, source="finnhub")
    except Exception as exc:  # noqa: BLE001  (fail-open by contract)
        log.warning("finnhub quote failed for %s: %s", symbol, exc)
        return Quote(symbol=symbol, asset="equity", status="provider_error",
                     level="unknown", observed_at=now, source="finnhub",
                     detail=str(exc)[:80])


def _alpaca_quote(symbol: str) -> Quote:
    """Alpaca snapshot as a :class:`Quote`. Latest trade is a ``tick``; the
    daily-bar close fallback is labelled ``close``. Same cause taxonomy as
    :func:`_finnhub_quote`."""
    now = utcnow().isoformat()
    key = _env("ALPACA_API_KEY")
    secret = _env("ALPACA_SECRET_KEY", "ALPACA_API_SECRET")
    if not key or not secret:
        return _no_provider(symbol)
    try:
        resp = httpx.get(f"{ALPACA_DATA_URL}/stocks/{symbol}/snapshot",
                         headers={"APCA-API-KEY-ID": key,
                                  "APCA-API-SECRET-KEY": secret},
                         timeout=_TIMEOUT)
        if resp.status_code != 200:
            log.warning("alpaca snapshot %s: HTTP %s", symbol, resp.status_code)
            return Quote(symbol=symbol, asset="equity", status="provider_error",
                         level="unknown", observed_at=now, source="alpaca",
                         detail=f"HTTP {resp.status_code}")
        payload = resp.json()
        trade = payload.get("latestTrade") or {}
        price, level, as_of = trade.get("p"), "tick", trade.get("t")
        if price is None:
            bar = payload.get("dailyBar") or {}
            price, level, as_of = bar.get("c"), "close", bar.get("t")
        if price is None or float(price) <= 0:
            return Quote(symbol=symbol, asset="equity", status="not_found",
                         level="unknown", observed_at=now, source="alpaca")
        return Quote(symbol=symbol, asset="equity", status="ok", level=level,
                     observed_at=now, price=float(price), as_of=as_of,
                     delay_minutes=0, source="alpaca")
    except Exception as exc:  # noqa: BLE001  (fail-open by contract)
        log.warning("alpaca snapshot failed for %s: %s", symbol, exc)
        return Quote(symbol=symbol, asset="equity", status="provider_error",
                     level="unknown", observed_at=now, source="alpaca",
                     detail=str(exc)[:80])


def get_quote_result(symbol: str) -> Quote:
    """Best available :class:`Quote` for one equity/ETF symbol, with provenance.

    Tries Finnhub then Alpaca. A definitive ``not_found`` from either provider
    outranks a ``provider_error`` (a real ticker must never be blacklisted by a
    429 or a missing key); all-``no_provider`` stays ``no_provider``.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return Quote(symbol="", asset="equity", status="not_found",
                     level="unknown", observed_at=utcnow().isoformat())
    q1 = _finnhub_quote(sym)
    if q1.status == "ok":
        return q1
    q2 = _alpaca_quote(sym)
    if q2.status == "ok":
        return q2
    for candidate in (q1, q2):          # definitive answer beats a plumbing error
        if candidate.status == "not_found":
            return candidate
    for candidate in (q1, q2):
        if candidate.status == "provider_error":
            return candidate
    return q1                           # both no_provider


def get_quote(symbol: str) -> float | None:
    """Last/close price for one US equity/ETF symbol, or ``None`` (fail-open).

    Thin float shim over :func:`get_quote_result` — ``price`` is populated only
    when ``status == "ok"``, so a miss (any cause) reads as ``None``.
    """
    return get_quote_result(symbol).price


def validate_symbol(symbol: str) -> bool:
    """True iff ``symbol`` resolves to a real quote — the ticker-validation gate.

    Results are memoized in memory for the process lifetime — hits AND misses —
    so repeat validation of one symbol never re-hits the network. Blank input
    is ``False`` without a lookup. Note the fail-open corollary: with no
    provider keys (or the network down) every symbol validates ``False``.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return False
    if sym in _symbol_cache:
        return _symbol_cache[sym]
    result = get_quote(sym) is not None
    _symbol_cache[sym] = result
    return result


def clear_symbol_cache() -> None:
    """Drop all memoized validate_symbol results (tests / long-lived monitor)."""
    _symbol_cache.clear()
