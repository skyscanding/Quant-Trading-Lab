"""Notification sink (W2-F2): Windows toast with throttling, fail-open.

The default sink tries a desktop toast via ``plyer`` (optional dependency);
without it — or on any sink error — the alert is logged instead, and the
monitor keeps running. Throttling is keyed on ``Alert.key`` so a repeating
condition can't spam the desktop.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

from ..models import utcnow
from .cotrigger import Alert

log = logging.getLogger("news_agent.monitor.notify")

THROTTLE_MINUTES = 30


def toast_sink(alert: Alert) -> None:
    """Best-effort desktop toast (plyer). Raises if unavailable — the
    Notifier catches it and falls back to logging."""
    from plyer import notification  # optional dep; ImportError -> fail-open
    notification.notify(title=alert.title, message=alert.detail[:250],
                        app_name="News_agent", timeout=10)


_PRUNE_FACTOR = 2.0         # keep throttle entries at most 2x the window
_SINK_CRITICAL_AFTER = 5    # consecutive sink failures before CRITICAL log


class Notifier:
    def __init__(self, *, sink: Callable[[Alert], None] | None = None,
                 throttle_minutes: float = THROTTLE_MINUTES,
                 now_fn: Callable[[], datetime] = utcnow) -> None:
        self._sink = sink if sink is not None else toast_sink
        self.throttle_minutes = throttle_minutes
        self._now = now_fn
        self._last_sent: dict[str, datetime] = {}
        self.consecutive_sink_failures = 0

    def send(self, alert: Alert, *,
             throttle_minutes: float | None = None) -> bool:
        """Deliver one alert. False when throttled or the sink failed.

        ``throttle_minutes`` overrides the default window for this key (macro
        surprises want hours, co-triggers minutes).
        """
        window = (self.throttle_minutes if throttle_minutes is None
                  else throttle_minutes)
        now = self._now()
        last = self._last_sent.get(alert.key)
        if last is not None and now - last < timedelta(minutes=window):
            log.debug("throttled alert %s", alert.key)
            return False
        try:
            self._sink(alert)
        except Exception as exc:  # noqa: BLE001  (alerting must not kill the loop)
            self.consecutive_sink_failures += 1
            log.warning("notification sink failed (%s); alert logged only: "
                        "%s — %s", exc, alert.title, alert.detail)
            if self.consecutive_sink_failures == _SINK_CRITICAL_AFTER:
                log.critical("notification sink has failed %d times in a row "
                             "— desktop alerts are NOT being delivered",
                             self.consecutive_sink_failures)
            return False
        self.consecutive_sink_failures = 0
        self._last_sent[alert.key] = now
        self._prune(now)
        log.info("alert sent: %s", alert.title)
        return True

    # --- durability (monitor persists this across restarts) ------------------
    def export_state(self) -> dict[str, str]:
        return {k: v.isoformat() for k, v in self._last_sent.items()}

    def restore_state(self, data: dict[str, str]) -> None:
        for key, iso in (data or {}).items():
            try:
                self._last_sent[key] = datetime.fromisoformat(iso)
            except (TypeError, ValueError):
                continue

    def _prune(self, now: datetime) -> None:
        """Drop keys far past every plausible throttle window (unbounded-growth
        guard for multi-day runs). 24h floor covers per-call overrides."""
        horizon = timedelta(minutes=max(self.throttle_minutes * _PRUNE_FACTOR,
                                        24 * 60))
        if len(self._last_sent) < 512:
            return
        self._last_sent = {k: v for k, v in self._last_sent.items()
                           if now - v < horizon}
