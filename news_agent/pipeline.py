"""M0 ingestion pipeline.

    load feeds -> fetch (concurrent) -> age filter -> dedupe -> resolve gnews
    -> (optional) article body -> rank -> persist (SQLite) -> export JSON

Every stage emits an audit event and updates the run record. Returns a
``RunResult`` so callers (CLI now, monitor loop / UI later) get structured
output instead of just a file path.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .article import fetch_articles
from .audit import AuditLog
from .config import Config
from .dedupe import deduplicate
from .export import export_json
from .fetch import fetch_all
from .gnews import resolve_links
from .models import Headline, utcnow
from .rank import rank
from .sources import FeedSource, all_feeds, feeds_for
from .storage import RecordStore

log = logging.getLogger("news_agent.pipeline")


@dataclass
class RunResult:
    run_id: int
    headlines: list[Headline]
    export_path: Path | None
    raw_count: int
    kept_count: int
    report: dict = field(default_factory=dict)
    signals: object | None = None       # signals.engine.EngineResult (M1)
    signals_path: Path | None = None


def _filter_age(headlines: list[Headline], cfg: Config) -> list[Headline]:
    overrides = cfg.vendor_max_age_hours or {}
    kept = []
    for h in headlines:
        limit = overrides.get(h.vendor, cfg.max_age_hours)
        if h.age_hours is None or h.age_hours <= limit:
            kept.append(h)
    return kept


def run_pipeline(cfg: Config | None = None, *, vendors: list[str] | None = None,
                 sections: list[str] | None = None,
                 sources: list[FeedSource] | None = None,
                 export: bool = True, signals: bool = False,
                 preset: str = "normal") -> RunResult:
    cfg = cfg or Config.load()
    audit = AuditLog(cfg.output_dir / "audit")

    if sources is None:
        sources = all_feeds(cfg.user_sources_path)
    sources = feeds_for(sources, vendors=vendors, sections=sections)
    log.info("using %d feeds", len(sources))
    audit.event("run_start", feeds=len(sources),
                vendors=vendors, sections=sections)

    store = RecordStore(cfg.db_path)
    run_id = store.start_run(feeds=len(sources))
    try:
        store.upsert_sources(sources)

        headlines = fetch_all(sources, limit=cfg.per_feed_limit,
                              workers=cfg.fetch_workers)
        raw_count = len(headlines)
        audit.event("fetched", raw=raw_count)

        headlines = _filter_age(headlines, cfg)
        headlines = deduplicate(headlines, threshold=cfg.dedupe_threshold)
        audit.event("deduped", kept=len(headlines))

        if cfg.resolve_gnews:
            resolved = resolve_links(
                headlines, workers=cfg.gnews_workers,
                cache_path=cfg.output_dir / ".gnews_cache.json")
            audit.event("resolved_gnews", resolved=resolved)

        if cfg.fetch_articles:
            got = fetch_articles(headlines, workers=cfg.article_workers,
                                 max_chars=cfg.article_max_chars)
            audit.event("fetched_articles", got=got)

        now = utcnow()
        for h in headlines:
            h.fetched_at = now

        report: dict = {}
        rank(headlines, cfg, report=report)
        audit.event("ranked", scored=report.get("scored"),
                    provider=report.get("provider"), model=report.get("model"),
                    fallback=report.get("fallback"), errors=report.get("errors"))

        stored = store.upsert_headlines(run_id, headlines)
        store.finish_run(run_id, raw_count=raw_count, kept_count=len(headlines),
                         report=report)
        audit.event("stored", rows=stored, db=str(cfg.db_path))

        export_path = None
        if export:
            export_path = export_json(headlines, cfg.output_dir)
            audit.event("exported", path=str(export_path), count=len(headlines))

        signals_result = None
        signals_path = None
        if signals:
            from .signals import run as signals_run  # lazy: M1 chain optional
            sig_report: dict = {}
            signals_result, signals_path = signals_run.analyze_and_signal(
                headlines, cfg, preset=preset, out_dir=cfg.output_dir,
                report=sig_report)
            audit.event("signals",
                        accepted=signals_result.report.get("accepted"),
                        vetoed=signals_result.report.get("vetoed"),
                        preset=preset,
                        path=str(signals_path) if signals_path else None)

        log.info("run %d complete: %d raw -> %d kept", run_id, raw_count,
                 len(headlines))
        return RunResult(run_id=run_id, headlines=headlines,
                         export_path=export_path, raw_count=raw_count,
                         kept_count=len(headlines), report=report,
                         signals=signals_result, signals_path=signals_path)
    finally:
        store.close()
