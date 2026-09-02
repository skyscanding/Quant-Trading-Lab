"""W2-D2: price context snapshots + move detection."""
from __future__ import annotations

import pytest

from news_agent.monitor import feed


def test_snapshot_routes_fx_and_equity():
    calls = {"q": [], "fx": []}
    snaps = feed.snapshot_prices(
        ["NVDA", "EURUSD"],
        quote_fn=lambda s: calls["q"].append(s) or 100.0,
        fx_fn=lambda s: calls["fx"].append(s) or 1.1)
    assert calls == {"q": ["NVDA"], "fx": ["EURUSD"]}
    assert snaps["NVDA"].price == pytest.approx(100.0)
    assert snaps["NVDA"].asset == "equity"
    assert snaps["EURUSD"].asset == "fx"


def test_snapshot_skips_failed_lookups():
    snaps = feed.snapshot_prices(["NVDA", "DEAD"],
                                 quote_fn=lambda s: 100.0 if s == "NVDA" else None,
                                 fx_fn=lambda s: None)
    assert set(snaps) == {"NVDA"}


def test_snapshot_normalizes_symbols():
    snaps = feed.snapshot_prices([" nvda "], quote_fn=lambda s: 50.0,
                                 fx_fn=lambda s: None)
    assert set(snaps) == {"NVDA"}


def test_detect_moves_thresholds_differ_by_asset():
    baseline = {"NVDA": 100.0, "EURUSD": 1.1000, "AMD": 100.0}
    snaps = feed.snapshot_prices(
        ["NVDA", "EURUSD", "AMD"],
        quote_fn=lambda s: {"NVDA": 103.0, "AMD": 101.0}[s],
        fx_fn=lambda s: 1.1077)                # +0.7%
    moves = feed.detect_moves(baseline, snaps,
                              equity_threshold_pct=2.0, fx_threshold_pct=0.5)
    by_sym = {m.symbol: m for m in moves}
    assert "NVDA" in by_sym                    # +3% > 2%
    assert by_sym["NVDA"].pct_change == pytest.approx(3.0)
    assert "EURUSD" in by_sym                  # +0.7% > 0.5% fx threshold
    assert "AMD" not in by_sym                 # +1% below equity threshold


def test_detect_moves_needs_baseline():
    snaps = feed.snapshot_prices(["NVDA"], quote_fn=lambda s: 100.0,
                                 fx_fn=lambda s: None)
    assert feed.detect_moves({}, snaps) == []
    assert feed.detect_moves({"NVDA": 0.0}, snaps) == []   # zero-baseline guard


# ---------------------------------------------------------------------------
# P2-3 / D28 + D16: per-symbol timestamps, snapshot budget
# ---------------------------------------------------------------------------

def _ticking_clock(step_s: float = 30.0):
    from datetime import datetime, timedelta, timezone
    t = {"now": datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)}

    def now_fn():
        return t["now"]

    def advance():
        t["now"] += timedelta(seconds=step_s)

    return now_fn, advance


def test_snapshot_at_is_per_symbol():
    """``at`` is stamped at each successful fetch, not once pre-loop (D28)."""
    now_fn, advance = _ticking_clock(30.0)

    def quote(sym):
        advance()
        return 100.0

    snaps = feed.snapshot_prices(["NVDA", "AMD"], quote_fn=quote,
                                 fx_fn=lambda s: None, now_fn=now_fn)
    assert snaps["NVDA"].at != snaps["AMD"].at


def test_snapshot_budget_caps_symbols(caplog):
    """max_symbols bounds the pass fail-open: PARTIAL dict + warning (D16)."""
    import logging
    with caplog.at_level(logging.WARNING, logger="news_agent.monitor.feed"):
        snaps = feed.snapshot_prices(
            ["NVDA", "AMD", "MSFT", "TSLA"],
            quote_fn=lambda s: 10.0, fx_fn=lambda s: None,
            budget=feed.SnapshotBudget(max_symbols=2))
    assert len(snaps) == 2
    assert any("budget" in r.message for r in caplog.records)


def test_snapshot_budget_deadline_stops_the_pass(caplog):
    """stage_deadline_s cuts off a slow pass; symbols already fetched survive."""
    import logging
    now_fn, advance = _ticking_clock(30.0)

    def quote(sym):
        advance()                       # each fetch "takes" 30s
        return 10.0

    with caplog.at_level(logging.WARNING, logger="news_agent.monitor.feed"):
        snaps = feed.snapshot_prices(
            ["NVDA", "AMD", "MSFT"], quote_fn=quote, fx_fn=lambda s: None,
            budget=feed.SnapshotBudget(stage_deadline_s=45.0), now_fn=now_fn)
    assert 1 <= len(snaps) < 3          # partial, never empty, never complete
    assert any("budget" in r.message for r in caplog.records)
