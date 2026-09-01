"""W3-H2/H3/H4 [FABLE]: controller decisions + task board."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from news_agent.autonomy import guard
from news_agent.autonomy.controller import ControllerInputs, decide
from news_agent.autonomy.tasks import TaskBoard
from tests.test_guard import report

NOW = "2026-09-04T14:00:00+00:00"


def inputs(**kw) -> ControllerInputs:
    base = dict(current_preset="normal", reports=(), macro_high_alert=False,
                now_iso=NOW)
    base.update(kw)
    return ControllerInputs(**base)


# --- aggressiveness ----------------------------------------------------------

def test_failing_report_demotes_immediately():
    out = decide(inputs(current_preset="aggressive",
                        reports=(report(), report(hit=0.2, rr=-0.5))))
    assert len(out) == 1
    d = out[0]
    assert d.aggressiveness_preset == "conservative"
    assert "backtest" in d.reason
    assert d.evidence_refs


def test_consecutive_passing_reports_promote_one_step():
    out = decide(inputs(current_preset="conservative",
                        reports=tuple(report(period=f"p{i}") for i in range(3))))
    assert len(out) == 1
    assert out[0].aggressiveness_preset == "normal"
    assert len(out[0].evidence_refs) == guard.PROMOTION_MIN_REPORTS


def test_high_alert_freezes_promotion():
    out = decide(inputs(current_preset="conservative",
                        reports=tuple(report() for _ in range(3)),
                        macro_high_alert=True))
    assert out == []


def test_no_move_when_already_at_edges():
    assert decide(inputs(current_preset="conservative",
                         reports=(report(hit=0.1),))) == []   # already lowest
    top = decide(inputs(current_preset="aggressive",
                        reports=tuple(report() for _ in range(3))))
    assert top == []                                          # already highest


def test_two_passing_reports_do_not_promote():
    out = decide(inputs(current_preset="conservative",
                        reports=(report(), report())))
    assert out == []


def test_decide_is_deterministic():
    i = inputs(current_preset="conservative",
               reports=tuple(report(period=f"p{k}") for k in range(3)))
    assert [d.id for d in decide(i)] == [d.id for d in decide(i)]


def test_empty_report_moves_nothing():
    """Feed down -> empty report -> no evidence -> hold the preset."""
    out = decide(inputs(current_preset="normal",
                        reports=(report(hit=0.0, rr=0.0, n=0),)))
    assert out == []


def test_demotion_uses_preset_scoped_stats():
    """A blended report can look bad while the CURRENT preset's own slice is
    fine — per-preset stats decide."""
    blended_bad = report(hit=0.2, rr=-0.3, n=20)
    from dataclasses import replace
    scoped = replace(blended_bad, per_preset={
        "normal": {"n": 10, "hit_rate": 0.6, "avg_rr": 1.0, "max_dd": 0.05}})
    out = decide(inputs(current_preset="normal", reports=(scoped,)))
    assert out == []                             # no demotion


def test_pre_event_scan_directive_emitted():
    out = decide(inputs(upcoming_scan_times_et=("13:40",)))
    assert len(out) == 1
    d = out[0]
    assert d.schedule_task == {"name": "extra_scan", "when": "13:40"}
    assert d.evidence_refs == ("macro:calendar",)


def test_focus_error_recorded_in_diagnostics():
    diag = {}
    decide(inputs(), focus_fn=lambda: "garbage {", diagnostics=diag)
    assert "focus_error" in diag
    diag2 = {}
    decide(inputs(), focus_fn=lambda: None, diagnostics=diag2)
    assert "focus_error" not in diag2            # "no proposal" is not an error


def test_focus_string_lists_do_not_explode_into_chars():
    out = decide(inputs(), focus_fn=lambda: {
        "reason": "r", "focus_tickers": "NVDA", "focus_sections": "Markets"})
    assert out == []                             # strings ignored, not split


# --- focus proposal ----------------------------------------------------------

def test_focus_proposal_cleaned_and_emitted():
    proposal = json.dumps({"reason": "semis momentum",
                           "focus_sections": ["Markets", "Astrology"],
                           "focus_tickers": ["nvda", "amd"]})
    out = decide(inputs(), focus_fn=lambda: proposal)
    assert len(out) == 1
    d = out[0]
    assert d.focus_sections == ("Markets",)          # unknown section dropped
    assert d.focus_tickers == ("NVDA", "AMD")
    assert d.evidence_refs == ("llm:focus",)


def test_focus_without_reason_dropped():
    out = decide(inputs(),
                 focus_fn=lambda: {"focus_tickers": ["NVDA"], "reason": ""})
    assert out == []


def test_focus_failures_never_break_decide():
    def boom():
        raise RuntimeError("llm down")
    assert decide(inputs(), focus_fn=boom) == []
    assert decide(inputs(), focus_fn=lambda: "not json {") == []


# --- task board --------------------------------------------------------------

class Clock:
    def __init__(self):
        self.now = datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)  # 10:00 ET

    def __call__(self):
        return self.now


def test_board_schedules_next_et_occurrence():
    clock = Clock()
    board = TaskBoard(now_fn=clock)
    ok, why = board.request("extra_scan", "13:55")   # 13:55 ET today, future
    assert ok
    assert board.due() == []                         # not yet
    clock.now = clock.now.replace(hour=17, minute=56)  # 13:56 ET
    assert board.due() == ["extra_scan"]
    assert board.due() == []                         # popped once


def test_board_rejects_unknown_duplicate_and_bad_time():
    board = TaskBoard(now_fn=Clock())
    assert board.request("place_order", "10:00") == (False, "UNKNOWN_TASK")
    assert board.request("extra_scan", "banana") == (False, "BAD_TIME")
    assert board.request("extra_scan", "13:55")[0] is True
    assert board.request("extra_scan", "14:30") == (False, "DUPLICATE")


def test_board_frequency_guard():
    clock = Clock()
    board = TaskBoard(now_fn=clock)
    board.request("extra_scan", "13:55")
    clock.now = clock.now.replace(hour=18)           # past due -> run
    assert board.due() == ["extra_scan"]
    ok, why = board.request("extra_scan", "14:10")   # 14:10 ET = 10min later
    assert (ok, why) == (False, "TOO_FREQUENT")      # < 60m min interval


def test_board_state_roundtrip():
    clock = Clock()
    b1 = TaskBoard(now_fn=clock)
    b1.request("macro_watch", "13:55")
    b2 = TaskBoard(now_fn=clock)
    b2.restore_state(b1.export_state())
    assert b2.request("macro_watch", "15:00") == (False, "DUPLICATE")
    clock.now += timedelta(hours=8)
    assert b2.due() == ["macro_watch"]
