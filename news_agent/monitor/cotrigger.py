"""Co-trigger logic (W2-D3): price move + related fresh news => alert.

A price move alone is noise; a move with same-symbol news inside the window
is a signal worth waking the user for. Alerts are deduped per
(symbol, move direction) with a throttle so a persisting move doesn't spam.
Pure in-memory state; the clock is injectable for tests.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from ..models import utcnow
from .feed import Move

log = logging.getLogger("news_agent.monitor.cotrigger")

WINDOW_MINUTES = 90         # news must be at most this old to co-trigger
THROTTLE_MINUTES = 60       # min gap between repeats of the same alert key


@dataclass(frozen=True)
class Alert:
    key: str                # dedupe/throttle identity
    kind: str               # "cotrigger" | "macro_surprise" | "opportunity"
    symbol: str
    title: str
    detail: str
    at: str                 # ISO8601 UTC

    def to_dict(self) -> dict:
        return {"key": self.key, "kind": self.kind, "symbol": self.symbol,
                "title": self.title, "detail": self.detail, "at": self.at}


class CoTrigger:
    def __init__(self, *, window_minutes: float = WINDOW_MINUTES,
                 throttle_minutes: float = THROTTLE_MINUTES,
                 now_fn: Callable[[], datetime] = utcnow) -> None:
        self.window_minutes = window_minutes
        self.throttle_minutes = throttle_minutes
        self._now = now_fn
        self._last_fired: dict[str, datetime] = {}

    def check(self, moves: list[Move], news_items: list) -> list[Alert]:
        """Alerts for moves that coincide with fresh same-symbol news.

        ``news_items`` are NewsItem-like records with ``tickers``, ``title``
        and ``age_hours``; anything older than the window is ignored.
        """
        max_age_h = self.window_minutes / 60.0
        fresh: dict[str, list] = {}
        for item in news_items:
            age = getattr(item, "age_hours", None)
            if age is not None and age > max_age_h:
                continue
            for sym in getattr(item, "tickers", ()) or ():
                fresh.setdefault(str(sym).strip().upper(), []).append(item)

        now = self._now()
        alerts: list[Alert] = []
        for move in moves:
            related = fresh.get(move.symbol)
            if not related:
                continue
            direction = "up" if move.pct_change >= 0 else "down"
            key = f"cotrigger:{move.symbol}:{direction}"
            last = self._last_fired.get(key)
            if last is not None and \
                    now - last < timedelta(minutes=self.throttle_minutes):
                continue
            self._last_fired[key] = now
            self._prune(now)
            headline = getattr(related[0], "title", "")
            alerts.append(Alert(
                key=key, kind="cotrigger", symbol=move.symbol,
                title=(f"{move.symbol} {move.pct_change:+.1f}% "
                       f"on news ({len(related)} story(ies))"),
                detail=f"{headline} | {move.from_price:.4g} -> "
                       f"{move.to_price:.4g}",
                at=now.isoformat()))
        if alerts:
            log.info("co-trigger: %d alert(s): %s", len(alerts),
                     ", ".join(a.symbol for a in alerts))
        return alerts

    # --- durability (monitor persists this across restarts) ------------------
    def export_state(self) -> dict[str, str]:
        return {k: v.isoformat() for k, v in self._last_fired.items()}

    def restore_state(self, data: dict[str, str]) -> None:
        for key, iso in (data or {}).items():
            try:
                self._last_fired[key] = datetime.fromisoformat(iso)
            except (TypeError, ValueError):
                continue

    def _prune(self, now: datetime) -> None:
        """Unbounded-growth guard: drop long-expired throttle entries."""
        if len(self._last_fired) < 512:
            return
        horizon = timedelta(minutes=self.throttle_minutes * 2)
        self._last_fired = {k: v for k, v in self._last_fired.items()
                            if now - v < horizon}
