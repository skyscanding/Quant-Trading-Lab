"""W1-C2: ATR/preset SL/TP golden tests (hand-computed cases).

Preset multipliers (stop_mult, target_mult) x ATR:
    conservative (1.0, 1.5) | normal (1.5, 2.5) | aggressive (2.0, 4.0)
Fallback (no ATR) stop pct of entry:
    equity/etf/option: cons 2% / normal 3% / aggr 4%
    fx:                cons 0.3% / normal 0.5% / aggr 0.8%
Fallback target keeps the preset's target/stop ratio.
"""
from __future__ import annotations

import pytest

from news_agent.signals import sltp


# --- ATR path: equities ------------------------------------------------------

def test_equity_long_normal_golden():
    lv = sltp.compute_levels(100.0, "long", "normal", atr=2.0, asset="equity")
    assert lv is not None
    assert lv.stop == pytest.approx(97.0)       # 100 - 1.5*2
    assert lv.target == pytest.approx(105.0)    # 100 + 2.5*2
    assert lv.stop_distance == pytest.approx(3.0)
    assert lv.target_distance == pytest.approx(5.0)
    assert lv.source == "atr"


def test_equity_short_normal_golden():
    lv = sltp.compute_levels(100.0, "short", "normal", atr=2.0, asset="equity")
    assert lv.stop == pytest.approx(103.0)
    assert lv.target == pytest.approx(95.0)


def test_equity_long_conservative_golden():
    lv = sltp.compute_levels(50.0, "long", "conservative", atr=1.0, asset="equity")
    assert lv.stop == pytest.approx(49.0)       # 1.0 * ATR
    assert lv.target == pytest.approx(51.5)     # 1.5 * ATR


def test_equity_short_aggressive_golden():
    lv = sltp.compute_levels(200.0, "short", "aggressive", atr=3.0, asset="equity")
    assert lv.stop == pytest.approx(206.0)      # +2.0*3
    assert lv.target == pytest.approx(188.0)    # -4.0*3


# --- ATR path: FX (pip-denominated) ------------------------------------------

def test_fx_eurusd_long_normal_golden():
    lv = sltp.compute_levels(1.1000, "long", "normal", atr=0.0080, asset="fx")
    assert lv.stop == pytest.approx(1.0880)     # -1.5*0.008
    assert lv.target == pytest.approx(1.1200)   # +2.5*0.008
    assert sltp.to_pips(lv.stop_distance, "EURUSD") == pytest.approx(120.0)
    assert sltp.to_pips(lv.target_distance, "EURUSD") == pytest.approx(200.0)


def test_fx_usdjpy_short_conservative_golden():
    lv = sltp.compute_levels(150.00, "short", "conservative", atr=0.90,
                             asset="fx")
    assert lv.stop == pytest.approx(150.90)
    assert lv.target == pytest.approx(148.65)
    assert sltp.to_pips(lv.stop_distance, "USDJPY") == pytest.approx(90.0)
    assert sltp.to_pips(lv.target_distance, "USDJPY") == pytest.approx(135.0)


@pytest.mark.parametrize("pair,expected", [
    ("EURUSD", 0.0001), ("GBPUSD", 0.0001), ("USDJPY", 0.01), ("EURJPY", 0.01),
])
def test_pip_size(pair, expected):
    assert sltp.pip_size(pair) == pytest.approx(expected)


# --- Fallback path (no ATR) --------------------------------------------------

def test_fallback_equity_normal_matches_atr_ratio():
    lv = sltp.compute_levels(100.0, "long", "normal", atr=None, asset="equity")
    assert lv.source == "fallback_pct"
    assert lv.stop == pytest.approx(97.0)       # 3% stop
    # target keeps the normal preset ratio 2.5/1.5:
    assert lv.target == pytest.approx(105.0)


def test_fallback_fx_normal():
    lv = sltp.compute_levels(1.2000, "long", "normal", atr=None, asset="fx")
    assert lv.stop == pytest.approx(1.1940)     # 0.5% of entry
    assert lv.target == pytest.approx(1.2100)   # 0.006 * (2.5/1.5)


def test_nonpositive_atr_falls_back():
    lv = sltp.compute_levels(100.0, "long", "normal", atr=0.0, asset="equity")
    assert lv.source == "fallback_pct"


# --- Failure modes -----------------------------------------------------------

def test_bad_entry_returns_none():
    assert sltp.compute_levels(0.0, "long", "normal", atr=1.0, asset="equity") is None
    assert sltp.compute_levels(-5.0, "long", "normal", atr=1.0, asset="equity") is None


def test_oversized_atr_would_cross_zero_returns_none():
    # long: stop = 1 - 1.5*0.9 < 0 -> refuse
    assert sltp.compute_levels(1.0, "long", "normal", atr=0.9, asset="equity") is None


def test_invalid_direction_or_preset_raise():
    with pytest.raises(ValueError):
        sltp.compute_levels(100.0, "up", "normal", atr=1.0, asset="equity")
    with pytest.raises(ValueError):
        sltp.compute_levels(100.0, "long", "yolo", atr=1.0, asset="equity")
