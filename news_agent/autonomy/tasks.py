"""Task self-deployment (W3-H4): bounded template scheduling.

The controller may schedule tasks only from :data:`guard.ALLOWED_TASKS`;
the :class:`TaskBoard` enforces dedupe and per-task minimum intervals and
hands due tasks to the monitor loop, which executes them on its next tick
(the monitor's own cadence loop is the scheduler — no extra scheduler
process to babysit; APScheduler remains an option for W4 cron-style needs).

``when`` in a directive is an ET wall-clock ``HH:MM`` (matching how macro
events are quoted); the board resolves it to the next future occurrence.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

from ..models import utcnow
from ..monitor.sessions import ET
from . import guard

log = logging.getLogger("news_agent.autonomy.tasks")


class TaskBoard:
    """Pending one-shot tasks with dedupe + frequency guard."""

    def __init__(self, now_fn: Callable[[], datetime] = utcnow) -> None:
        self._now = now_fn
        self._pending: dict[str, datetime] = {}      # name -> run at (UTC)
        self._last_run: dict[str, datetime] = {}

    # --- scheduling ----------------------------------------------------------
    def request(self, name: str, when_et: str, *, reason: str = "") -> tuple[bool, str]:
        """Schedule ``name`` at the next ET ``HH:MM``. Refuses unknown names,
        duplicates, and anything violating the min-interval guard."""
        if name not in guard.ALLOWED_TASKS:
            log.warning("task request for unknown name %r — guard bypass "
                        "attempt or invariant break", name)
            return False, "UNKNOWN_TASK"
        run_at = self._resolve_et(when_et)
        if run_at is None:
            log.warning("task request with malformed time %r", when_et)
            return False, "BAD_TIME"
        if name in self._pending:
            return False, "DUPLICATE"
        min_gap = timedelta(minutes=guard.MIN_TASK_INTERVAL_MINUTES[name])
        last = self._last_run.get(name)
        if last is not None and run_at - last < min_gap:
            return False, "TOO_FREQUENT"
        self._pending[name] = run_at
        log.info("task scheduled: %s at %s (%s)", name,
                 run_at.isoformat(), reason or "no reason given")
        return True, "ok"

    def request_from_directive(self, directive) -> tuple[bool, str]:
        task = directive.schedule_task or {}
        return self.request(str(task.get("name", "")),
                            str(task.get("when", "")),
                            reason=directive.reason)

    # --- execution -----------------------------------------------------------
    def due(self) -> list[str]:
        """Pop and return tasks whose time has come."""
        now = self._now()
        ready = sorted(n for n, at in self._pending.items() if at <= now)
        for name in ready:
            del self._pending[name]
            self._last_run[name] = now
        return ready

    # --- durability ----------------------------------------------------------
    def export_state(self) -> dict:
        return {"pending": {k: v.isoformat() for k, v in self._pending.items()},
                "last_run": {k: v.isoformat() for k, v in self._last_run.items()}}

    def restore_state(self, data: dict) -> None:
        for field, target in (("pending", self._pending),
                              ("last_run", self._last_run)):
            for key, iso in ((data or {}).get(field) or {}).items():
                if key not in guard.ALLOWED_TASKS:
                    log.warning("dropping unrecognized task state %r", key)
                    continue
                try:
                    target[key] = datetime.fromisoformat(iso)
                except (TypeError, ValueError):
                    log.warning("dropping malformed task state %s=%r",
                                key, iso)
                    continue

    # --- helpers -------------------------------------------------------------
    def _resolve_et(self, when_et: str) -> datetime | None:
        try:
            hour, minute = (int(x) for x in when_et.strip().split(":"))
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                return None
        except (ValueError, AttributeError):
            return None
        now_et = self._now().astimezone(ET)
        candidate = now_et.replace(hour=hour, minute=minute, second=0,
                                   microsecond=0)
        if candidate <= now_et:
            candidate += timedelta(days=1)
        return candidate.astimezone(self._now().tzinfo)
