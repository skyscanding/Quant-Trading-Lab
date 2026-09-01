"""W2-D1: US market session detection + cadence table (all times UTC in tests;
2026-09-04 is a Friday; US Eastern is UTC-4 in September — EDT)."""
from __future__ import annotations

from datetime import datetime, timezone

from news_agent.monitor import sessions


def utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


def test_regular_hours():
    # 10:00 ET Friday = 14:00 UTC
    assert sessions.market_session(utc(2026, 9, 4, 14)) == "regular"


def test_premarket_and_afterhours():
    assert sessions.market_session(utc(2026, 9, 4, 9)) == "premarket"    # 5 ET
    assert sessions.market_session(utc(2026, 9, 4, 21)) == "afterhours"  # 17 ET


def test_overnight_weeknight():
    # Wednesday 23:00 ET = Thursday 03:00 UTC
    assert sessions.market_session(utc(2026, 9, 3, 3)) == "overnight"


def test_weekend_saturday_and_friday_late():
    assert sessions.market_session(utc(2026, 9, 5, 15)) == "weekend"     # Sat
    # Friday 21:00 ET = Sat 01:00 UTC -> weekend (US markets shut)
    assert sessions.market_session(utc(2026, 9, 5, 1)) == "weekend"


def test_sunday_evening_fx_open_is_overnight():
    # Sunday 18:00 ET = 22:00 UTC — FX week has opened
    assert sessions.market_session(utc(2026, 9, 6, 22)) == "overnight"
    # Sunday 12:00 ET still weekend
    assert sessions.market_session(utc(2026, 9, 6, 16)) == "weekend"


def test_session_boundaries():
    # 09:30 ET open / 16:00 ET close (13:30 / 20:00 UTC)
    assert sessions.market_session(utc(2026, 9, 4, 13, 30)) == "regular"
    assert sessions.market_session(utc(2026, 9, 4, 13, 29)) == "premarket"
    assert sessions.market_session(utc(2026, 9, 4, 20, 0)) == "afterhours"


def test_cadence_table_and_high_alert():
    assert sessions.cadence_minutes("regular") == 5.0
    assert sessions.cadence_minutes("overnight") == 30.0
    assert sessions.cadence_minutes("weekend") == 60.0
    # high alert halves cadence, floored at 2 minutes
    assert sessions.cadence_minutes("regular", high_alert=True) == 2.5
    assert sessions.cadence_minutes("weekend", high_alert=True) == 30.0
    assert sessions.cadence_minutes("unknown") == 30.0      # safe default
