"""US market session calendar + monitor cadences (W2-D1).

Sessions are derived from US Eastern wall-clock time (zoneinfo handles DST):

    premarket   04:00-09:30 ET, Mon-Fri
    regular     09:30-16:00 ET, Mon-Fri
    afterhours  16:00-20:00 ET, Mon-Fri
    overnight   20:00-04:00 ET weeknights, and Sunday from 17:00 ET (FX open)
    weekend     Friday 20:00 ET -> Sunday 17:00 ET

Cadence is how often the monitor ticks in each session; a macro high-alert
window halves it (floored at 2 minutes).
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

CADENCE_MINUTES: dict[str, float] = {
    "premarket": 10.0,
    "regular": 5.0,
    "afterhours": 15.0,
    "overnight": 30.0,
    "weekend": 60.0,
}
_DEFAULT_CADENCE = 30.0
_MIN_CADENCE = 2.0


def market_session(now_utc: datetime) -> str:
    """Session name for an aware UTC datetime."""
    local = now_utc.astimezone(ET)
    weekday = local.weekday()               # Mon=0 .. Sun=6
    minutes = local.hour * 60 + local.minute

    if weekday == 5:                        # Saturday
        return "weekend"
    if weekday == 4 and minutes >= 20 * 60:  # Friday after 20:00 ET
        return "weekend"
    if weekday == 6:                        # Sunday: FX reopens 17:00 ET
        return "overnight" if minutes >= 17 * 60 else "weekend"

    if 4 * 60 <= minutes < 9 * 60 + 30:
        return "premarket"
    if 9 * 60 + 30 <= minutes < 16 * 60:
        return "regular"
    if 16 * 60 <= minutes < 20 * 60:
        return "afterhours"
    return "overnight"


def cadence_minutes(session: str, *, high_alert: bool = False) -> float:
    base = CADENCE_MINUTES.get(session, _DEFAULT_CADENCE)
    return max(_MIN_CADENCE, base / 2.0) if high_alert else base
