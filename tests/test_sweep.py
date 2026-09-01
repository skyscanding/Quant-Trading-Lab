"""W3-G2: deterministic ATR-multiplier sweep."""
from __future__ import annotations

import pytest

from news_agent.backtest import sweep
from tests.test_replay import CREATED, bars, opp


def _fixture():
    # entry next open = 101; atr=2. Tight target (1.5x atr = 103 hi) hits on
    # day 2; wide target (4x = 108) never does; wide stop never touched.
    records = [(opp(), CREATED)]
    frames = {"NVDA": bars([("2026-09-01", 100, 101, 99, 100),
                            ("2026-09-02", 101, 103.5, 100, 103),
                            ("2026-09-03", 103, 104, 102, 103),
                            ("2026-09-04", 103, 104, 102, 103)])}
    return records, frames


def test_sweep_is_deterministic():
    records, frames = _fixture()
    a = sweep.sweep_atr_multipliers(records, frames)
    b = sweep.sweep_atr_multipliers(records, frames)
    assert a == b


def test_sweep_differentiates_combos():
    records, frames = _fixture()
    out = sweep.sweep_atr_multipliers(
        records, frames, combos=((1.0, 1.5), (2.0, 4.0)),
        time_stop_days=3, min_n_for_best=1)
    tight = out["combos"]["1x1.5"]
    wide = out["combos"]["2x4"]
    # tight: target 101 + wait — target = entry_ref(100) + 1.5*2 = 103; bar 2
    # high 103.5 >= 103 -> hit; r = (103-101)/|101-98| = 2/3
    assert tight["hit_rate"] == pytest.approx(1.0)
    assert tight["avg_rr"] == pytest.approx((103 - 101) / (101 - 98))
    # wide: target 108 never hit, stop 96 never hit -> time exit at 103
    assert wide["hit_rate"] == pytest.approx(1.0)   # small positive drift
    assert wide["avg_rr"] == pytest.approx((103 - 101) / (101 - 96))
    assert out["best"] == "1x1.5"                    # higher avg RR


def test_sweep_skips_atr_less_records():
    records, frames = _fixture()
    records.append((opp(id="no-atr", atr=None), CREATED))
    out = sweep.sweep_atr_multipliers(records, frames)
    assert out["skipped"] == 1


def test_sweep_empty_records():
    out = sweep.sweep_atr_multipliers([], {})
    assert out["best"] is None
    assert all(v["n"] == 0 for v in out["combos"].values())


def test_best_needs_minimum_sample():
    records, frames = _fixture()                 # n=1 per combo
    out = sweep.sweep_atr_multipliers(records, frames, min_n_for_best=5)
    assert out["best"] is None                   # 1 trade can't win "best"
    assert all("skipped" in v for v in out["combos"].values())
