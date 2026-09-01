"""W3-H1 [FABLE]: guard.py hard bounds — these tests define what the autonomy
layer can NEVER do, regardless of what any LLM proposes."""
from __future__ import annotations

import pytest

from news_agent.autonomy import guard
from news_agent.contracts.schemas import BacktestReport, Directive


def directive(**overrides) -> Directive:
    base = dict(id="d1", reason="test reason", evidence_refs=("bt:1",))
    base.update(overrides)
    return Directive(**base)


def report(hit=0.6, rr=1.2, n=10, dd=0.05, period="p") -> BacktestReport:
    return BacktestReport(period=period, n_ideas=n, hit_rate=hit, avg_rr=rr,
                          max_dd=dd)


# --- directive validation ----------------------------------------------------

def test_valid_directive_passes_unchanged():
    d = directive(focus_sections=("Markets",), focus_tickers=("NVDA",),
                  aggressiveness_preset="normal")
    res = guard.validate_directive(d)
    assert res.ok and res.violations == ()
    assert res.cleaned == d


def test_directive_without_reason_rejected():
    res = guard.validate_directive(directive(reason="  "))
    assert not res.ok and "NO_REASON" in res.violations


def test_directive_without_evidence_rejected():
    res = guard.validate_directive(directive(evidence_refs=()))
    assert not res.ok and "NO_EVIDENCE" in res.violations


def test_unknown_task_name_rejected():
    res = guard.validate_directive(directive(
        schedule_task={"name": "place_live_order", "when": "09:30"}))
    assert not res.ok
    assert "UNKNOWN_TASK" in res.violations


def test_allowed_tasks_are_alerts_only():
    """The task vocabulary itself must never contain anything trade-like."""
    forbidden = ("order", "trade", "buy", "sell", "execute", "submit")
    for name in guard.ALLOWED_TASKS:
        assert not any(word in name.lower() for word in forbidden)


def test_focus_tickers_clamped_to_max():
    many = tuple(f"SYM{i}" for i in range(guard.MAX_FOCUS_TICKERS + 5))
    res = guard.validate_directive(directive(focus_tickers=many))
    assert res.ok                                # clamped, not rejected
    assert len(res.cleaned.focus_tickers) == guard.MAX_FOCUS_TICKERS
    assert "TICKERS_CLAMPED" in res.violations


def test_unknown_sections_dropped():
    res = guard.validate_directive(directive(
        focus_sections=("Markets", "Astrology")))
    assert res.ok
    assert res.cleaned.focus_sections == ("Markets",)
    assert "SECTIONS_DROPPED" in res.violations


def test_bad_schedule_shape_rejected():
    res = guard.validate_directive(directive(schedule_task={"name": "extra_scan"}))
    assert not res.ok and "BAD_SCHEDULE" in res.violations    # missing "when"
    res2 = guard.validate_directive(directive(
        schedule_task={"name": "extra_scan", "when": "25:99"}))
    assert not res2.ok and "BAD_SCHEDULE" in res2.violations


# --- aggressiveness transitions ---------------------------------------------

def test_promotion_needs_consecutive_passing_reports():
    passing = [report() for _ in range(guard.PROMOTION_MIN_REPORTS)]
    ok, why = guard.can_promote("conservative", "normal", passing)
    assert ok

    short = passing[:-1]
    ok2, why2 = guard.can_promote("conservative", "normal", short)
    assert not ok2 and "consecutive" in why2


def test_promotion_blocked_by_any_failing_report():
    reports = [report(), report(hit=0.3, rr=-0.2), report()]
    ok, why = guard.can_promote("conservative", "normal", reports)
    assert not ok


def test_promotion_only_one_step():
    passing = [report() for _ in range(guard.PROMOTION_MIN_REPORTS)]
    ok, why = guard.can_promote("conservative", "aggressive", passing)
    assert not ok and "one step" in why


def test_promotion_needs_sample_size():
    thin = [report(n=2) for _ in range(guard.PROMOTION_MIN_REPORTS)]
    ok, why = guard.can_promote("conservative", "normal", thin)
    assert not ok


def test_demotion_always_allowed():
    ok, _ = guard.can_demote("aggressive", "conservative")
    assert ok
    ok2, _ = guard.can_demote("normal", "conservative")
    assert ok2


def test_promotion_downward_is_not_promotion():
    ok, why = guard.can_promote("aggressive", "normal", [])
    assert not ok


def test_report_passes_thresholds():
    assert guard.report_passes(report()) is True
    assert guard.report_passes(report(hit=0.3)) is False
    assert guard.report_passes(report(rr=-0.5)) is False
    assert guard.report_passes(report(n=1)) is False     # too thin to trust


def test_empty_report_neither_passes_nor_fails():
    empty = report(hit=0.0, rr=0.0, n=0)
    assert guard.report_passes(empty) is False
    assert guard.report_fails(empty) is False    # no evidence != bad evidence
    assert guard.report_fails(report(hit=0.2)) is True
    assert guard.report_fails(report()) is False


def test_schedule_time_regex_rejects_trailing_newline():
    res = guard.validate_directive(directive(
        schedule_task={"name": "extra_scan", "when": "09:30\n"}))
    assert not res.ok and "BAD_SCHEDULE" in res.violations


def test_schedule_task_must_be_a_dict():
    res = guard.validate_directive(directive(schedule_task=["extra_scan"]))
    assert not res.ok and "BAD_SCHEDULE" in res.violations


def test_malformed_tickers_dropped_not_passed():
    res = guard.validate_directive(directive(
        focus_tickers=("NVDA", "not a ticker!", "x" * 40)))
    assert res.ok
    assert res.cleaned.focus_tickers == ("NVDA",)
    assert "TICKERS_DROPPED" in res.violations


# --- task frequency ----------------------------------------------------------

def test_min_interval_known_for_every_task():
    for name in guard.ALLOWED_TASKS:
        assert guard.MIN_TASK_INTERVAL_MINUTES[name] > 0
