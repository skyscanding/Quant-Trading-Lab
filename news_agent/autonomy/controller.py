"""Autonomy controller (W3-H2/H3, [FABLE]).

One pure decision function: inputs (backtest reports, preset, macro state,
optionally an LLM focus proposal) -> validated ``Directive`` records. The LLM
never decides anything — its proposal is data that must survive
:func:`guard.validate_directive` or it is dropped. Aggressiveness rules:

- **Demotion is immediate**: the latest report failing the guard thresholds
  steps straight down to conservative.
- **Promotion is earned**: one step up, only with
  ``guard.PROMOTION_MIN_REPORTS`` consecutive passing reports, and never
  inside a macro high-alert window.

Every directive carries a reason and evidence refs; the caller audits them
(``store.save_directives``) before acting.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, replace

from ..contracts.schemas import BacktestReport, Directive
from . import guard

log = logging.getLogger("news_agent.autonomy.controller")


@dataclass(frozen=True)
class ControllerInputs:
    current_preset: str
    reports: tuple[BacktestReport, ...] = ()    # oldest .. newest
    macro_high_alert: bool = False
    now_iso: str = ""
    # ET "HH:MM" scan times before upcoming high-importance events (already
    # offset by the caller, e.g. 13:40 for a 13:55 release)
    upcoming_scan_times_et: tuple[str, ...] = ()


def _preset_view(report: BacktestReport, preset: str) -> BacktestReport:
    """The report as seen through one preset's own stats, when available —
    a blended report must not demote/promote a preset it barely measured.
    NOTE: nightly reports use a rolling window, so consecutive reports
    overlap; PROMOTION_MIN_REPORTS is a persistence check, not independent
    evidence (known limitation, revisit with non-overlapping windows)."""
    stats = (report.per_preset or {}).get(preset)
    if not isinstance(stats, dict) or not stats.get("n"):
        return report
    return replace(report, n_ideas=int(stats.get("n", 0)),
                   hit_rate=float(stats.get("hit_rate", 0.0)),
                   avg_rr=float(stats.get("avg_rr", 0.0)),
                   max_dd=float(stats.get("max_dd", report.max_dd)))


def _make_id(kind: str, payload: str, now_iso: str) -> str:
    day = now_iso[:10]
    digest = hashlib.sha1(f"{kind}|{payload}|{day}".encode()).hexdigest()[:10]
    return f"{kind}-{day}-{digest}"


def _next_step_up(preset: str) -> str | None:
    order = guard.PRESET_ORDER
    i = order.index(preset)
    return order[i + 1] if i + 1 < len(order) else None


def decide(inputs: ControllerInputs, *, focus_fn=None,
           diagnostics: dict | None = None) -> list[Directive]:
    """Emit validated directives for this cycle (possibly none).

    ``diagnostics`` (optional dict) receives ``focus_error`` when the focus
    proposal failed — so a permanently dead focus role is visible upstream.
    """
    directives: list[Directive] = []
    preset = inputs.current_preset
    views = tuple(_preset_view(r, preset) for r in inputs.reports)
    latest = views[-1] if views else None

    # --- aggressiveness (H3) -------------------------------------------------
    # report_fails, not `not report_passes`: an empty report (feed down) is
    # no evidence and must move nothing.
    if (latest is not None and guard.report_fails(latest)
            and preset != "conservative"):
        ok, _ = guard.can_demote(preset, "conservative")
        if ok:
            directives.append(Directive(
                id=_make_id("demote", latest.period, inputs.now_iso),
                reason=(f"latest backtest failed thresholds (n={latest.n_ideas}, "
                        f"hit {latest.hit_rate:.0%}, avg RR {latest.avg_rr:.2f}, "
                        f"maxDD {latest.max_dd:.1%}) — stepping down"),
                evidence_refs=(f"backtest:{latest.period}",),
                aggressiveness_preset="conservative"))
    elif not inputs.macro_high_alert:
        target = _next_step_up(preset) \
            if preset in guard.PRESET_ORDER else None
        if target is not None:
            ok, why = guard.can_promote(preset, target, list(views))
            if ok:
                tail = inputs.reports[-guard.PROMOTION_MIN_REPORTS:]
                directives.append(Directive(
                    id=_make_id("promote", target, inputs.now_iso),
                    reason=(f"{len(tail)} consecutive passing backtests — "
                            f"promoting {preset} -> {target}"),
                    evidence_refs=tuple(f"backtest:{r.period}" for r in tail),
                    aggressiveness_preset=target))
            else:
                log.debug("promotion refused: %s", why)
    else:
        log.debug("macro high-alert window: promotion frozen")

    # --- pre-event scans (H4): extra scan before high-importance releases ----
    if inputs.upcoming_scan_times_et:
        when = inputs.upcoming_scan_times_et[0]
        directives.append(Directive(
            id=_make_id("prescan", when, inputs.now_iso),
            reason=f"extra scan at {when} ET ahead of a high-importance "
                   "macro event",
            evidence_refs=("macro:calendar",),
            schedule_task={"name": "extra_scan", "when": when}))

    # --- LLM focus proposal (optional, validated data only) ------------------
    if focus_fn is not None:
        proposal = _safe_focus(focus_fn, diagnostics)
        if proposal:
            sections = proposal.get("focus_sections")
            tickers = proposal.get("focus_tickers")
            # LLM output: a bare string is iterable — it must not explode
            # into per-character garbage
            sections = sections if isinstance(sections, (list, tuple)) else ()
            tickers = tickers if isinstance(tickers, (list, tuple)) else ()
            candidate = Directive(
                id=_make_id("focus", json.dumps(proposal, sort_keys=True,
                                                default=str),
                            inputs.now_iso),
                reason=str(proposal.get("reason", "") or "").strip()[:300],
                evidence_refs=("llm:focus",),
                focus_sections=tuple(str(s) for s in sections),
                focus_tickers=tuple(
                    str(t).strip().upper()
                    for t in tickers if str(t).strip()))
            result = guard.validate_directive(candidate)
            if result.ok and (result.cleaned.focus_sections
                              or result.cleaned.focus_tickers):
                directives.append(result.cleaned)
            else:
                log.info("focus proposal rejected by guard: %s",
                         result.violations)

    # every emitted directive must survive the guard — belt and braces
    final = []
    for d in directives:
        res = guard.validate_directive(d)
        if res.ok:
            final.append(res.cleaned)
        else:                                    # pragma: no cover (invariant)
            log.error("controller produced an invalid directive %s: %s",
                      d.id, res.violations)
    return final


def _safe_focus(focus_fn, diagnostics: dict | None = None) -> dict | None:
    """Run the focus proposal; any failure or garbage yields None (recorded
    in ``diagnostics['focus_error']`` so callers can track degradation)."""
    def fail(msg: str) -> None:
        log.warning("focus proposal failed: %s", msg)
        if diagnostics is not None:
            diagnostics["focus_error"] = msg

    try:
        raw = focus_fn()
    except Exception as exc:  # noqa: BLE001  (LLM failures never break decide)
        fail(str(exc)[:200])
        return None
    if raw is None:
        return None                     # legitimately no proposal
    if isinstance(raw, dict):
        return raw
    try:
        cleaned = re.sub(r"^```(?:json)?|```$", "", str(raw or "").strip(),
                         flags=re.MULTILINE).strip()
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
        fail("proposal JSON was not an object")
        return None
    except json.JSONDecodeError:
        fail("proposal was not valid JSON")
        return None
