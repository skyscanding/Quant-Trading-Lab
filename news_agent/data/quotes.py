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

import httpx

from ..config import _load_dotenv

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


def _finnhub_quote(symbol: str) -> float | None:
    """Current price from Finnhub /quote; None without a key or on any miss.

    Finnhub answers ``c=0`` for symbols it does not know — treated as a miss.
    """
    token = _env("FINNHUB_API_KEY")
    if not token:
        return None
    try:
        resp = httpx.get(f"{FINNHUB_BASE}/quote",
                         params={"symbol": symbol, "token": token},
                         timeout=_TIMEOUT)
        if resp.status_code != 200:
            log.warning("finnhub quote %s: HTTP %s", symbol, resp.status_code)
            return None
        price = float(resp.json().get("c") or 0.0)
        return price if price > 0 else None
    except Exception as exc:  # noqa: BLE001  (fail-open by contract)
        log.warning("finnhub quote failed for %s: %s", symbol, exc)
        return None


def _alpaca_quote(symbol: str) -> float | None:
    """Latest trade (falling back to today's daily-bar close) from the Alpaca
    snapshot endpoint; None without keys or on any miss."""
    key = _env("ALPACA_API_KEY")
    secret = _env("ALPACA_SECRET_KEY", "ALPACA_API_SECRET")
    if not key or not secret:
        return None
    try:
        resp = httpx.get(f"{ALPACA_DATA_URL}/stocks/{symbol}/snapshot",
                         headers={"APCA-API-KEY-ID": key,
                                  "APCA-API-SECRET-KEY": secret},
                         timeout=_TIMEOUT)
        if resp.status_code != 200:
            log.warning("alpaca snapshot %s: HTTP %s", symbol, resp.status_code)
            return None
        payload = resp.json()
        price = (payload.get("latestTrade") or {}).get("p")
        if price is None:
            price = (payload.get("dailyBar") or {}).get("c")
        return float(price) if price and float(price) > 0 else None
    except Exception as exc:  # noqa: BLE001  (fail-open by contract)
        log.warning("alpaca snapshot failed for %s: %s", symbol, exc)
        return None


def get_quote(symbol: str) -> float | None:
    """Last/close price for one US equity/ETF symbol, or ``None`` (fail-open).

    Tries Finnhub, then Alpaca; each provider is skipped when its keys are
    absent, so with no keys configured this is a no-network no-op returning
    ``None``. Never raises.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return None
    price = _finnhub_quote(sym)
    if price is None:
        price = _alpaca_quote(sym)
    return price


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
