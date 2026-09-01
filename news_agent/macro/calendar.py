"""Economic-calendar adapter (W2-E1): Finnhub first, FMP alternate.

Both providers normalize into the frozen ``MacroEvent`` contract
(kind="scheduled"). Keys are optional — with none configured this is a
no-network no-op returning ``[]``; every HTTP/parse failure is fail-open
(logged, empty result). OpenBB remains an optional separate process.

Providers:
- Finnhub ``/calendar/economic`` (``FINNHUB_API_KEY``)
- FMP ``/stable/economics-calendar`` (``FMP_API_KEY``)
"""
from __future__ import annotations

import logging
import os

import httpx

from ..config import _load_dotenv
from ..contracts.schemas import IMPORTANCE, MacroEvent

log = logging.getLogger("news_agent.macro.calendar")

FINNHUB_URL = "https://finnhub.io/api/v1/calendar/economic"
FMP_URL = "https://financialmodelingprep.com/stable/economics-calendar"
_TIMEOUT = 15.0


def _env(name: str) -> str:
    _load_dotenv()
    return os.environ.get(name) or ""


def _norm_importance(value, default: str = "low") -> str:
    s = str(value or "").strip().lower()
    if not s:
        return default
    return s if s in IMPORTANCE else "medium"


def _norm_when(value) -> str | None:
    """Provider timestamps ('2026-09-04 12:30:00') -> ISO8601 UTC."""
    s = str(value or "").strip().replace(" ", "T")
    if not s:
        return None
    if "+" not in s and not s.endswith("Z"):
        s += "+00:00"
    return s.replace("Z", "+00:00")


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _build(when, country, event, importance, consensus, previous,
           actual, *, default_importance: str = "low") -> MacroEvent | None:
    when_iso = _norm_when(when)
    name = str(event or "").strip()
    if not when_iso or not name:
        return None
    return MacroEvent(
        when=when_iso, country=str(country or "").strip().upper(),
        event=name[:200],
        importance=_norm_importance(importance, default_importance),
        consensus=_num(consensus), previous=_num(previous),
        actual=_num(actual), kind="scheduled")


def _fetch_finnhub(start: str, end: str, key: str) -> list[MacroEvent]:
    resp = httpx.get(FINNHUB_URL,
                     params={"from": start, "to": end, "token": key},
                     timeout=_TIMEOUT)
    if resp.status_code != 200:
        log.warning("finnhub calendar: HTTP %s", resp.status_code)
        return []
    rows = (resp.json() or {}).get("economicCalendar") or []
    events = [_build(r.get("time"), r.get("country"), r.get("event"),
                     r.get("impact"), r.get("estimate"), r.get("prev"),
                     r.get("actual")) for r in rows]
    return [e for e in events if e is not None]


def _fetch_fmp(start: str, end: str, key: str) -> list[MacroEvent]:
    resp = httpx.get(FMP_URL,
                     params={"from": start, "to": end, "apikey": key},
                     timeout=_TIMEOUT)
    if resp.status_code != 200:
        log.warning("fmp calendar: HTTP %s", resp.status_code)
        return []
    rows = resp.json() or []
    events = [_build(r.get("date"), r.get("country"), r.get("event"),
                     r.get("impact") or r.get("importance"),
                     r.get("estimate") or r.get("consensus"),
                     r.get("previous"), r.get("actual")) for r in rows]
    return [e for e in events if e is not None]


def fetch_economic_calendar(start: str, end: str, *,
                            finnhub_key: str | None = None,
                            fmp_key: str | None = None) -> list[MacroEvent]:
    """Scheduled MacroEvents in [start, end] (YYYY-MM-DD). Fail-open.

    Tries Finnhub first, FMP when Finnhub is keyless or came back empty.
    ``None`` keys fall back to ``FINNHUB_API_KEY`` / ``FMP_API_KEY`` env vars.
    """
    finnhub_key = finnhub_key if finnhub_key is not None else _env("FINNHUB_API_KEY")
    fmp_key = fmp_key if fmp_key is not None else _env("FMP_API_KEY")

    events: list[MacroEvent] = []
    if finnhub_key:
        try:
            events = _fetch_finnhub(start, end, finnhub_key)
        except Exception as exc:  # noqa: BLE001  (fail-open by contract)
            log.warning("finnhub calendar failed: %s", exc)
    if not events and fmp_key:
        try:
            events = _fetch_fmp(start, end, fmp_key)
        except Exception as exc:  # noqa: BLE001  (fail-open by contract)
            log.warning("fmp calendar failed: %s", exc)
    log.info("economic calendar %s..%s: %d event(s)", start, end, len(events))
    return events
