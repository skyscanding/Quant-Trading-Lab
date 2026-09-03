"""ApiState snapshot builder (W4-J1, headless — no Qt imports).

One read-only pass over the store assembles everything the UI shows into
the frozen ``ApiState`` contract. The Qt layer polls this on a timer and
renders immutable snapshots; it never reaches into the engine or the DB
itself, so the whole surface stays testable without a display.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from ..contracts.schemas import ApiState
from ..models import utcnow
from ..storage import RecordStore

log = logging.getLogger("news_agent.ui.state")

_MONITOR_KEYS = ("session", "updated_at", "preset", "last_news_at",
                 "last_calendar_at", "last_backtest_date", "failures",
                 "notify_sink_failures")


def build_api_state(store: RecordStore, *, extra_status: dict | None = None,
                    now_fn=utcnow) -> ApiState:
    """Assemble the UI snapshot from the store. Never raises — a failing
    section degrades to empty rather than blanking the whole UI."""
    now = now_fn()
    errors: list[str] = []
    monitor = _safe(lambda: store.state_get("monitor", {}) or {}, {},
                    "monitor", errors)
    status = {k: monitor.get(k) for k in _MONITOR_KEYS}
    status.update(extra_status or {})

    watchlist = _safe(lambda: [
        {"symbol": sym, **info}
        for sym, info in sorted(store.watchlist_states().items())], [],
        "watchlist", errors)
    opportunities = _safe(lambda: [
        o.to_dict() for o in store.recent_opportunities(limit=20)], [],
        "opportunities", errors)
    macro = _safe(lambda: [
        e.to_dict() for e in store.macro_events_between(
            (now - timedelta(days=1)).isoformat(),
            (now + timedelta(days=7)).isoformat())], [], "macro", errors)
    return ApiState(
        generated_at=now.isoformat(),
        session=str(monitor.get("session") or "unknown"),
        monitor_status=status,
        watchlist=tuple(watchlist),
        opportunities=tuple(opportunities),
        macro=tuple(macro),
        section_errors=tuple(errors))


def model_registry_rows(cfg) -> list[dict]:
    """Per-role model + key availability for the registry panel (no secrets)."""
    from ..llm import Registry
    from ..llm import providers
    registry = Registry.load(cfg)
    rows = []
    for role in ("rank", "analyze", "thesis", "macro", "focus", "narrate"):
        spec = registry.spec(role)
        rows.append({
            "role": role,
            "model": spec.model,
            "fallbacks": ", ".join(spec.fallbacks),
            "provider": providers.provider_name(spec.model),
            "key_env": spec.api_key_env or providers.env_var_for(spec.model),
            "available": registry.available(role),
        })
    return rows


def cost_ledger_rows(db_path) -> tuple[list[dict], float]:
    """LLM cost table for the registry panel."""
    from ..llm import Ledger
    with Ledger(db_path) as ledger:
        return [dict(r) for r in ledger.stats()], ledger.total_cost()


def _safe(fn, default, section, errors):
    try:
        return fn()
    except Exception:  # noqa: BLE001  (one broken section must not blank the UI)
        log.exception("api-state section %r failed", section)
        errors.append(section)      # surface the break (D19) — empty != quiet
        return default
