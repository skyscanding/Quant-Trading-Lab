"""Event windows + surprise detection (W2-E2).

``classify_window`` tells the monitor whether "now" sits inside a high-alert
window around a high-importance scheduled event (FOMC/NFP/CPI...): the
scheduler tightens cadence and suppresses fresh entries there.
``detect_surprises`` flags released numbers that deviate materially from
consensus. Both are pure functions — no I/O, no clock of their own.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from ..contracts.schemas import MacroEvent

# defaults: alert from 2h before to 1h after a high-importance event
PRE_HOURS = 2.0
POST_HOURS = 1.0
REL_SURPRISE = 0.10     # |actual-consensus| / |consensus| >= 10%
ABS_SURPRISE = 0.25     # absolute fallback when consensus is ~0


def _parse(when: str) -> datetime:
    dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class MacroWindow:
    state: str                          # "clear" | "high_alert"
    active: tuple[MacroEvent, ...] = ()


def classify_window(now_iso: str, events: list[MacroEvent], *,
                    pre_hours: float = PRE_HOURS,
                    post_hours: float = POST_HOURS) -> MacroWindow:
    """High-alert iff a high-importance event is within [-pre, +post] of now."""
    now = _parse(now_iso)
    active = []
    for ev in events:
        if ev.importance != "high":
            continue
        try:
            t = _parse(ev.when)
        except ValueError:
            continue
        if t - timedelta(hours=pre_hours) <= now <= t + timedelta(hours=post_hours):
            active.append(ev)
    return MacroWindow(state="high_alert" if active else "clear",
                       active=tuple(active))


def detect_surprises(events: list[MacroEvent], *,
                     rel_threshold: float = REL_SURPRISE,
                     abs_floor: float = ABS_SURPRISE) -> list[MacroEvent]:
    """Events whose released ``actual`` deviates materially from consensus,
    re-emitted with ``kind="surprise"``."""
    out: list[MacroEvent] = []
    for ev in events:
        if ev.actual is None or ev.consensus is None:
            continue
        delta = abs(ev.actual - ev.consensus)
        if abs(ev.consensus) > 1e-9:
            surprised = delta / abs(ev.consensus) >= rel_threshold
        else:
            surprised = delta >= abs_floor
        if surprised:
            out.append(replace(ev, kind="surprise"))
    return out
