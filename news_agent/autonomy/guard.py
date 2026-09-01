"""Hard bounds for the autonomy layer (W3-H1, [FABLE]).

Everything here is a module-level constant or a pure function — no config
path, no I/O, no LLM. ``tests/test_guard.py`` pins these invariants; changing
them is a reviewed contract change, not a runtime decision. In particular:

- the task vocabulary is closed and alerts-only (nothing trade-like exists)
- aggressiveness can only be promoted one step, after
  ``PROMOTION_MIN_REPORTS`` consecutive passing backtests with real sample
  size; demotion is always allowed
- focus lists are clamped, never trusted at size
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from ..contracts.schemas import BacktestReport, Directive, PRESETS

# Closed, alerts-only task vocabulary (the only names a directive may schedule)
ALLOWED_TASKS = ("extra_scan", "nightly_backtest", "macro_watch")

MIN_TASK_INTERVAL_MINUTES: dict[str, float] = {
    "extra_scan": 60.0,
    "nightly_backtest": 12 * 60.0,
    "macro_watch": 30.0,
}

MAX_FOCUS_TICKERS = 10
KNOWN_SECTIONS = ("Business", "Technology", "World", "Markets", "Macro", "FX")

# Aggressiveness ladder + promotion gates
PRESET_ORDER = ("conservative", "normal", "aggressive")
PROMOTION_MIN_REPORTS = 3
PASS_MIN_HIT_RATE = 0.45
PASS_MIN_AVG_RR = 0.0
PASS_MIN_IDEAS = 5
PASS_MAX_DD = 0.15

_TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")      # used with fullmatch
_TICKER_RE = re.compile(r"[A-Z0-9.\-]{1,10}")           # used with fullmatch


@dataclass(frozen=True)
class GuardResult:
    ok: bool
    cleaned: Directive | None
    violations: tuple[str, ...]


def validate_directive(d: Directive) -> GuardResult:
    """Clamp what is safely clampable; reject what is not."""
    violations: list[str] = []
    cleaned = d

    if not (d.reason or "").strip():
        violations.append("NO_REASON")
    if not d.evidence_refs:
        violations.append("NO_EVIDENCE")

    if d.aggressiveness_preset is not None and \
            d.aggressiveness_preset not in PRESETS:
        violations.append("BAD_PRESET")          # unreachable via contract,
        # kept for defense in depth

    if d.schedule_task is not None:
        task = d.schedule_task
        if not isinstance(task, dict):          # corrupted/tampered storage
            violations.append("BAD_SCHEDULE")
        else:
            name = str(task.get("name", "") or "")
            when = str(task.get("when", "") or "")
            if name not in ALLOWED_TASKS:
                violations.append("UNKNOWN_TASK")
            if not _TIME_RE.fullmatch(when):
                violations.append("BAD_SCHEDULE")

    # tickers: shape-check first (LLM text is not a symbol), then clamp size
    shaped = tuple(t for t in cleaned.focus_tickers
                   if _TICKER_RE.fullmatch(str(t or "")))
    if shaped != tuple(cleaned.focus_tickers):
        cleaned = replace(cleaned, focus_tickers=shaped)
        violations.append("TICKERS_DROPPED")
    if len(cleaned.focus_tickers) > MAX_FOCUS_TICKERS:
        cleaned = replace(
            cleaned, focus_tickers=cleaned.focus_tickers[:MAX_FOCUS_TICKERS])
        violations.append("TICKERS_CLAMPED")

    kept_sections = tuple(s for s in d.focus_sections if s in KNOWN_SECTIONS)
    if kept_sections != tuple(d.focus_sections):
        cleaned = replace(cleaned, focus_sections=kept_sections)
        violations.append("SECTIONS_DROPPED")

    hard = {"NO_REASON", "NO_EVIDENCE", "BAD_PRESET", "UNKNOWN_TASK",
            "BAD_SCHEDULE"}
    ok = not any(v in hard for v in violations)
    return GuardResult(ok=ok, cleaned=cleaned if ok else None,
                       violations=tuple(violations))


def report_passes(report: BacktestReport) -> bool:
    """A backtest report good enough to count toward promotion."""
    return (report.n_ideas >= PASS_MIN_IDEAS
            and report.hit_rate >= PASS_MIN_HIT_RATE
            and report.avg_rr > PASS_MIN_AVG_RR
            and report.max_dd <= PASS_MAX_DD)


def report_fails(report: BacktestReport) -> bool:
    """Actively bad performance — grounds for immediate demotion.

    Distinct from ``not report_passes``: an EMPTY report (n_ideas == 0, e.g.
    the feed was down) is no evidence in either direction and must neither
    promote nor demote."""
    if report.n_ideas <= 0:
        return False
    return (report.hit_rate < PASS_MIN_HIT_RATE
            or report.avg_rr <= PASS_MIN_AVG_RR
            or report.max_dd > PASS_MAX_DD)


def can_promote(current: str, target: str,
                recent_reports: list[BacktestReport]) -> tuple[bool, str]:
    """Promotion: exactly one step up, backed by N consecutive passing
    reports. Anything else is refused with the reason."""
    if current not in PRESET_ORDER or target not in PRESET_ORDER:
        return False, "unknown preset"
    ci, ti = PRESET_ORDER.index(current), PRESET_ORDER.index(target)
    if ti <= ci:
        return False, "not an upward move"
    if ti - ci != 1:
        return False, "promotion is one step at a time"
    if len(recent_reports) < PROMOTION_MIN_REPORTS:
        return False, (f"needs {PROMOTION_MIN_REPORTS} consecutive passing "
                       f"reports, have {len(recent_reports)}")
    tail = recent_reports[-PROMOTION_MIN_REPORTS:]
    if not all(report_passes(r) for r in tail):
        return False, "a recent report fails the promotion thresholds"
    return True, "ok"


def can_demote(current: str, target: str) -> tuple[bool, str]:
    """Demotion (any step down) is always allowed — safety is never gated."""
    if current not in PRESET_ORDER or target not in PRESET_ORDER:
        return False, "unknown preset"
    if PRESET_ORDER.index(target) >= PRESET_ORDER.index(current):
        return False, "not a downward move"
    return True, "ok"