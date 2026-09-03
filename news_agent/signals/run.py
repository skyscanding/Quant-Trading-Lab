"""Orchestration (W1-C4): headlines -> analyze -> signal engine -> artifact.

Bridges M0's ``Headline`` world and the M1 signal chain: runs the ``analyze``
LLM role (with the ticker-validation gate), feeds the resulting NewsItems to
the signal engine, and persists a dated ``opportunities_YYYY-MM-DD.json``
artifact next to the legacy news export. Fail-open end to end: with no LLM
key or no market data this produces an empty (but valid) artifact, never an
exception.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from ..analyze import analyze_headlines
from ..models import Headline, utcnow
from .engine import EngineResult, build_opportunities

log = logging.getLogger("news_agent.signals.run")


def analyze_and_signal(headlines: list[Headline], cfg, *,
                       registry=None, preset: str = "normal",
                       out_dir: Path | None = None,
                       report: dict | None = None,
                       validate_fn=None,
                       **engine_kw) -> tuple[EngineResult, Path | None]:
    """Run the full analyze -> signals chain. Returns (result, artifact path).

    ``registry`` defaults to a ledger-backed ``llm.Registry``; ``validate_fn``
    overrides the ticker-validation gate (``None`` = real quote lookup);
    ``engine_kw`` passes straight to :func:`build_opportunities` (tests inject
    data fns).
    """
    if report is None:
        report = {}

    ledger = None
    if registry is None:
        from ..llm import Ledger, Registry
        ledger = Ledger(cfg.db_path)
        registry = Registry.load(cfg, ledger=ledger)
    analysis_report: dict = {}
    items: list = []
    try:
        items = analyze_headlines(headlines, registry, report=analysis_report,
                                  validate_fn=validate_fn)
        result = build_opportunities(items, preset=preset, **engine_kw)
    except Exception as exc:  # noqa: BLE001  (a signals failure must never
        # kill a pipeline run that already fetched/ranked/stored/exported)
        log.exception("signals chain failed")
        report["error"] = f"{type(exc).__name__}: {exc}"
        result = EngineResult(report={"error": report["error"]})
    finally:
        if ledger is not None:
            ledger.close()

    report.update(analysis=analysis_report, engine=result.report)

    # Persist per-story enrichment so Opportunity.news_ids resolve back to the
    # sentiment/direction/thesis that produced them (D11). Fail-open: a storage
    # hiccup must never sink a run that already analyzed and is about to export.
    if items and getattr(cfg, "db_path", None) is not None:
        try:
            from ..storage import RecordStore
            with RecordStore(cfg.db_path) as store:
                store.save_news_items(items)
        except Exception:  # noqa: BLE001
            log.warning("could not persist news enrichment", exc_info=True)

    path = None
    if out_dir is not None:
        day = utcnow().date().isoformat()
        path = Path(out_dir) / f"opportunities_{day}.json"
        payload = {
            "generated_at": utcnow().isoformat(),
            "preset": preset,
            "opportunities": [o.to_dict() for o in result.opportunities],
            "vetoes": [d.to_dict() for d in result.vetoes],
            "report": report,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, path)   # atomic: never leave a truncated artifact
            log.info("wrote %d opportunit(ies) to %s",
                     len(result.opportunities), path)
        except OSError:
            log.exception("could not write opportunities artifact")
            path = None
    return result, path
