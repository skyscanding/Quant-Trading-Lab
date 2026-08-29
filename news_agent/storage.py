"""SQLite persistence for runs, sources, and news items.

``news_items`` is keyed by ``content_hash`` (see models.compute_content_hash)
so re-running the same day updates existing rows instead of duplicating. The
DB is the durable store behind the M0 deliverable; the JSON export (export.py)
remains the interchange format for Trading_agent.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from .models import Headline, utcnow
from .sources import FeedSource

log = logging.getLogger("news_agent.storage")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    feeds        INTEGER DEFAULT 0,
    raw_count    INTEGER DEFAULT 0,
    kept_count   INTEGER DEFAULT 0,
    provider     TEXT,
    model        TEXT,
    fallback     TEXT,
    errors       TEXT
);
CREATE TABLE IF NOT EXISTS sources (
    key        TEXT PRIMARY KEY,
    vendor     TEXT NOT NULL,
    section    TEXT NOT NULL,
    mode       TEXT NOT NULL,
    url        TEXT NOT NULL,
    tier       TEXT,
    kind       TEXT,
    enabled    INTEGER DEFAULT 1,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news_items (
    content_hash TEXT PRIMARY KEY,
    first_run    INTEGER,
    last_run     INTEGER,
    title        TEXT NOT NULL,
    url          TEXT,
    vendor       TEXT,
    section      TEXT,
    published    TEXT,
    fetched_at   TEXT,
    summary      TEXT,
    article_text TEXT,
    score        REAL,
    reason       TEXT,
    keyword_hits TEXT,
    affects      TEXT,
    alternates   TEXT
);
CREATE INDEX IF NOT EXISTS idx_news_published ON news_items(published);
CREATE INDEX IF NOT EXISTS idx_news_last_run ON news_items(last_run);
"""


class RecordStore:
    """Thin SQLite wrapper. Open once per run; safe to re-init (idempotent)."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "RecordStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- runs ---------------------------------------------------------------
    def start_run(self, feeds: int = 0) -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (started_at, feeds) VALUES (?, ?)",
            (utcnow().isoformat(), feeds))
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, *, raw_count: int, kept_count: int,
                   report: dict | None = None) -> None:
        report = report or {}
        self.conn.execute(
            "UPDATE runs SET finished_at=?, raw_count=?, kept_count=?, "
            "provider=?, model=?, fallback=?, errors=? WHERE id=?",
            (utcnow().isoformat(), raw_count, kept_count,
             report.get("provider"), report.get("model"),
             report.get("fallback"), json.dumps(report.get("errors", [])),
             run_id))
        self.conn.commit()

    # --- sources ------------------------------------------------------------
    def upsert_sources(self, sources: list[FeedSource]) -> None:
        now = utcnow().isoformat()
        self.conn.executemany(
            "INSERT INTO sources (key, vendor, section, mode, url, tier, kind, "
            "enabled, updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET vendor=excluded.vendor, "
            "section=excluded.section, mode=excluded.mode, url=excluded.url, "
            "tier=excluded.tier, kind=excluded.kind, enabled=excluded.enabled, "
            "updated_at=excluded.updated_at",
            [(s.key(), s.vendor, s.section, s.mode, s.url, s.tier, s.kind,
              int(s.enabled), now) for s in sources])
        self.conn.commit()

    # --- news items ---------------------------------------------------------
    def upsert_headlines(self, run_id: int, headlines: list[Headline]) -> int:
        rows = []
        for h in headlines:
            rec = h.to_record()
            rows.append((
                rec["content_hash"], run_id, run_id,
                rec["title"], rec["url"], rec["vendor"], rec["section"],
                rec["published"], rec["fetched_at"], rec["summary"],
                rec["article_text"], rec["score"], rec["reason"],
                json.dumps(rec["keyword_hits"]), json.dumps(rec["affects"]),
                json.dumps(rec["alternates"]),
            ))
        self.conn.executemany(
            "INSERT INTO news_items (content_hash, first_run, last_run, title, "
            "url, vendor, section, published, fetched_at, summary, article_text, "
            "score, reason, keyword_hits, affects, alternates) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(content_hash) DO UPDATE SET last_run=excluded.last_run, "
            "url=excluded.url, published=COALESCE(excluded.published, news_items.published), "
            "fetched_at=excluded.fetched_at, "
            "summary=CASE WHEN excluded.summary != '' "
            "THEN excluded.summary ELSE news_items.summary END, "
            "article_text=CASE WHEN excluded.article_text != '' "
            "THEN excluded.article_text ELSE news_items.article_text END, "
            "score=excluded.score, reason=excluded.reason, "
            "keyword_hits=excluded.keyword_hits, affects=excluded.affects, "
            "alternates=excluded.alternates",
            rows)
        self.conn.commit()
        return len(rows)

    def recent_headlines(self, limit: int = 50) -> list[dict]:
        cur = self.conn.execute(
            "SELECT title, vendor, section, url, published, score, reason "
            "FROM news_items ORDER BY (score IS NULL), score DESC, published DESC "
            "LIMIT ?", (limit,))
        return [dict(r) for r in cur.fetchall()]

    def count_news(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM news_items").fetchone()[0])
