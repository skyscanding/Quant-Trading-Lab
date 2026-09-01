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
