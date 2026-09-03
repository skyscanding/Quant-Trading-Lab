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

-- W2-F1 taxonomy extension. CREATE IF NOT EXISTS doubles as the migration:
-- opening an M0-era DB adds the new tables without touching existing rows.
CREATE TABLE IF NOT EXISTS opportunities (
    id          TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    asset       TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    direction   TEXT NOT NULL,
    entry_ref   REAL NOT NULL,
    stop        REAL NOT NULL,
    target      REAL NOT NULL,
    atr         REAL,
    score       REAL NOT NULL,
    thesis      TEXT,
    news_ids    TEXT,
    firewall    TEXT NOT NULL,
    preset      TEXT NOT NULL,
    option_hint TEXT,
    entry_as_of    TEXT,
    entry_level    TEXT,
    entry_source   TEXT,
    levels_source  TEXT,
    firewall_codes TEXT
);
CREATE INDEX IF NOT EXISTS idx_opps_symbol ON opportunities(symbol);
CREATE INDEX IF NOT EXISTS idx_opps_created ON opportunities(created_at);
CREATE TABLE IF NOT EXISTS macro_events (
    key        TEXT PRIMARY KEY,     -- when|country|event
    event_time TEXT NOT NULL,
    country    TEXT,
    event      TEXT NOT NULL,
    importance TEXT,
    consensus  REAL,
    previous   REAL,
    actual     REAL,
    kind       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_macro_time ON macro_events(event_time);
CREATE TABLE IF NOT EXISTS watchlist_history (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    state  TEXT NOT NULL,            -- WATCH | FLAGGED | MONITORING | DROPPED
    reason TEXT,
    at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_watch_symbol ON watchlist_history(symbol);
CREATE TABLE IF NOT EXISTS directives (
    id                    TEXT PRIMARY KEY,
    created_at            TEXT NOT NULL,
    reason                TEXT,
    evidence_refs         TEXT,
    focus_sections        TEXT,
    focus_tickers         TEXT,
    aggressiveness_preset TEXT,
    schedule_task         TEXT
);
CREATE TABLE IF NOT EXISTS backtest_reports (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    period     TEXT,
    n_ideas    INTEGER,
    hit_rate   REAL,
    avg_rr     REAL,
    max_dd     REAL,
    per_preset TEXT
);
CREATE TABLE IF NOT EXISTS agent_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,        -- JSON
    updated_at TEXT NOT NULL
);
-- P2-4b: per-story LLM enrichment, keyed by content_hash so it attaches to the
-- same logical story as the news_items row; url index lets Opportunity.news_ids
-- (bare URLs) resolve back to the sentiment/direction/thesis that produced them.
CREATE TABLE IF NOT EXISTS news_enrichment (
    content_hash TEXT PRIMARY KEY,
    url          TEXT,
    sentiment    REAL,
    direction    TEXT,
    tickers      TEXT,               -- JSON array
    asset_class  TEXT,
    thesis       TEXT,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_enrich_url ON news_enrichment(url);
"""


class RecordStore:
    """Thin SQLite wrapper. Open once per run; safe to re-init (idempotent)."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        # additive migrations (idempotent: existing columns raise + are ignored)
        for column in ("n_open", "n_no_data"):
            try:
                self.conn.execute(f"ALTER TABLE backtest_reports "
                                  f"ADD COLUMN {column} INTEGER DEFAULT 0")
            except sqlite3.OperationalError:
                pass
        for column in ("entry_as_of", "entry_level", "entry_source",
                       "levels_source", "firewall_codes"):    # P2-4 provenance
            try:
                self.conn.execute(f"ALTER TABLE opportunities "
                                  f"ADD COLUMN {column} TEXT")
            except sqlite3.OperationalError:
                pass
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

    # --- news enrichment (P2-4b, D11) ---------------------------------------
    def save_news_items(self, items: list) -> int:
        """Upsert per-story LLM enrichment (sentiment/direction/tickers/…).

        Keyed by ``compute_content_hash(title)`` so it attaches to the same
        story as the ``news_items`` row; accepts contract ``NewsItem``s.
        """
        from .models import compute_content_hash
        now = utcnow().isoformat()
        rows = [(compute_content_hash(it.title), it.url, it.sentiment,
                 it.direction, json.dumps(list(it.tickers)), it.asset_class,
                 it.thesis, now) for it in items]
        self.conn.executemany(
            "INSERT INTO news_enrichment (content_hash, url, sentiment, "
            "direction, tickers, asset_class, thesis, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(content_hash) DO UPDATE SET url=excluded.url, "
            "sentiment=excluded.sentiment, direction=excluded.direction, "
            "tickers=excluded.tickers, asset_class=excluded.asset_class, "
            "thesis=excluded.thesis, updated_at=excluded.updated_at",
            rows)
        self.conn.commit()
        return len(rows)

    def news_items_by_url(self, urls: tuple) -> list:
        """Rehydrate enriched ``NewsItem``s for the given URLs, joining the base
        ``news_items`` row when present.

        Reconstructs through the frozen ``NewsItem`` constructor so the enum
        vocabulary is re-validated on read. Fail-open: any bad row (e.g. an
        out-of-vocabulary ``direction``) degrades the whole call to ``[]`` with
        a warning rather than raising into ``ui/state.py``.
        """
        from .contracts.schemas import NewsItem
        if not urls:
            return []
        try:
            placeholders = ",".join("?" * len(urls))
            cur = self.conn.execute(
                "SELECT e.url AS url, e.sentiment AS sentiment, "
                "e.direction AS direction, e.tickers AS tickers, "
                "e.asset_class AS asset_class, e.thesis AS thesis, "
                "n.title AS title, n.vendor AS vendor, n.section AS section, "
                "n.published AS published, n.score AS score "
                "FROM news_enrichment e LEFT JOIN news_items n "
                "ON e.content_hash = n.content_hash "
                f"WHERE e.url IN ({placeholders})", tuple(urls))
            out = []
            for r in cur.fetchall():
                d = dict(r)
                out.append(NewsItem(
                    title=d["title"] or "", url=d["url"], vendor=d["vendor"] or "",
                    section=d["section"] or "", published=d["published"],
                    age_hours=None, score=d["score"], sentiment=d["sentiment"],
                    direction=d["direction"],
                    tickers=tuple(json.loads(d["tickers"] or "[]")),
                    asset_class=d["asset_class"], thesis=d["thesis"] or ""))
            return out
        except Exception as exc:  # noqa: BLE001  (fail-open into the read path)
            log.warning("news_items_by_url failed: %s", exc)
            return []

    # --- opportunities (W2-F1) ----------------------------------------------
    def save_opportunities(self, opps: list) -> int:
        """Upsert contract Opportunity records by id."""
        now = utcnow().isoformat()
        rows = []
        for o in opps:
            d = o.to_dict()
            rows.append((d["id"], now, d["asset"], d["symbol"], d["direction"],
                         d["entry_ref"], d["stop"], d["target"], d["atr"],
                         d["score"], d["thesis"], json.dumps(d["news_ids"]),
                         d["firewall"], d["preset"],
                         json.dumps(d["option_hint"]),
                         d.get("entry_as_of"), d.get("entry_level"),
                         d.get("entry_source"), d.get("levels_source"),
                         json.dumps(d.get("firewall_codes") or [])))
        self.conn.executemany(
            "INSERT INTO opportunities (id, created_at, asset, symbol, "
            "direction, entry_ref, stop, target, atr, score, thesis, news_ids, "
            "firewall, preset, option_hint, entry_as_of, entry_level, "
            "entry_source, levels_source, firewall_codes) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET entry_ref=excluded.entry_ref, "
            "stop=excluded.stop, target=excluded.target, atr=excluded.atr, "
            "score=excluded.score, thesis=excluded.thesis, "
            "news_ids=excluded.news_ids, firewall=excluded.firewall, "
            "preset=excluded.preset, option_hint=excluded.option_hint, "
            "entry_as_of=excluded.entry_as_of, entry_level=excluded.entry_level, "
            "entry_source=excluded.entry_source, "
            "levels_source=excluded.levels_source, "
            "firewall_codes=excluded.firewall_codes",
            rows)
        self.conn.commit()
        return len(rows)

    @staticmethod
    def _decode_opportunity_row(row) -> "object":
        """DB row -> Opportunity. NULLs in the P2-4 provenance columns are
        DROPPED (not passed as None) so the contract's defaults apply — this
        is what keeps every pre-migration row deserializable (D5)."""
        from .contracts.schemas import Opportunity
        d = dict(row)
        d["news_ids"] = json.loads(d["news_ids"] or "[]")
        d["option_hint"] = json.loads(d["option_hint"] or "null")
        d["firewall_codes"] = json.loads(d.get("firewall_codes") or "[]")
        for k in ("created_at", "entry_as_of", "entry_level", "entry_source",
                  "levels_source"):
            if d.get(k) is None:
                d.pop(k, None)
        return Opportunity.from_dict(d)

    def recent_opportunities(self, limit: int = 50) -> list:
        cur = self.conn.execute(
            "SELECT * FROM opportunities ORDER BY created_at DESC, score DESC "
            "LIMIT ?", (limit,))
        return [self._decode_opportunity_row(r) for r in cur.fetchall()]

    def opportunities_since_days(self, days: int) -> list:
        """(Opportunity, created_at) pairs stored in the last ``days`` —
        the backtest replay's input. The record also carries ``created_at``
        (D10); the pair shape is kept for existing consumers."""
        cur = self.conn.execute(
            "SELECT * FROM opportunities WHERE created_at >= "
            "datetime('now', ?) ORDER BY created_at", (f"-{int(days)} days",))
        out = []
        for r in cur.fetchall():
            record = self._decode_opportunity_row(r)
            out.append((record, dict(r)["created_at"]))
        return out

    # --- macro events (W2-F1/E1) --------------------------------------------
    def upsert_macro_events(self, events: list) -> int:
        """Upsert MacroEvent records keyed by (when, country, event) so a
        later fetch that fills in ``actual`` updates rather than duplicates."""
        now = utcnow().isoformat()
        rows = []
        for e in events:
            d = e.to_dict()
            key = f"{d['when']}|{d['country']}|{d['event']}"
            rows.append((key, d["when"], d["country"], d["event"],
                         d["importance"], d["consensus"], d["previous"],
                         d["actual"], d["kind"], now))
        self.conn.executemany(
            "INSERT INTO macro_events (key, event_time, country, event, "
            "importance, consensus, previous, actual, kind, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET importance=excluded.importance, "
            "consensus=excluded.consensus, previous=excluded.previous, "
            "actual=excluded.actual, kind=excluded.kind, "
            "updated_at=excluded.updated_at",
            rows)
        self.conn.commit()
        return len(rows)

    def macro_events_between(self, start: str, end: str) -> list:
        """MacroEvents with event_time in [start, end) (ISO prefixes ok)."""
        from .contracts.schemas import MacroEvent
        cur = self.conn.execute(
            "SELECT event_time, country, event, importance, consensus, "
            "previous, actual, kind FROM macro_events "
            "WHERE event_time >= ? AND event_time < ? ORDER BY event_time",
            (start, end))
        return [MacroEvent.from_dict({"when": r["event_time"], **{
            k: r[k] for k in ("country", "event", "importance", "consensus",
                              "previous", "actual", "kind")}})
            for r in cur.fetchall()]

    def get_macro_event(self, when: str, country: str, event: str):
        """One stored MacroEvent by its identity key, or None."""
        from .contracts.schemas import MacroEvent
        row = self.conn.execute(
            "SELECT event_time, country, event, importance, consensus, "
            "previous, actual, kind FROM macro_events WHERE key=?",
            (f"{when}|{country}|{event}",)).fetchone()
        if row is None:
            return None
        return MacroEvent.from_dict({"when": row["event_time"], **{
            k: row[k] for k in ("country", "event", "importance", "consensus",
                                "previous", "actual", "kind")}})

    def geo_event_seen(self, country: str, event: str, since: str) -> bool:
        """Whether a surprise with this country+event text was already stored
        since ``since`` — dedupe for geo events, whose ``when`` is detection
        time and therefore never a stable identity."""
        row = self.conn.execute(
            "SELECT 1 FROM macro_events WHERE kind='surprise' AND country=? "
            "AND event=? AND event_time>=? LIMIT 1",
            (country, event, since)).fetchone()
        return row is not None

    # --- watchlist lifecycle (W2-F1, consumed by W3-I) ----------------------
    def watchlist_set(self, symbol: str, state: str, reason: str = "",
                      at: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO watchlist_history (symbol, state, reason, at) "
            "VALUES (?,?,?,?)",
            (symbol.strip().upper(), state, reason,
             at or utcnow().isoformat()))
        self.conn.commit()

    def watchlist_current(self) -> dict[str, str]:
        """Latest non-DROPPED state per symbol."""
        cur = self.conn.execute(
            "SELECT symbol, state FROM watchlist_history w "
            "WHERE id = (SELECT MAX(id) FROM watchlist_history "
            "            WHERE symbol = w.symbol)")
        return {r["symbol"]: r["state"] for r in cur.fetchall()
                if r["state"] != "DROPPED"}

    def watchlist_states(self) -> dict[str, dict]:
        """Latest state + timestamp per symbol, excluding DROPPED."""
        cur = self.conn.execute(
            "SELECT symbol, state, at FROM watchlist_history w "
            "WHERE id = (SELECT MAX(id) FROM watchlist_history "
            "            WHERE symbol = w.symbol)")
        return {r["symbol"]: {"state": r["state"], "at": r["at"]}
                for r in cur.fetchall() if r["state"] != "DROPPED"}

    def watchlist_history(self, symbol: str) -> list[dict]:
        cur = self.conn.execute(
            "SELECT symbol, state, reason, at FROM watchlist_history "
            "WHERE symbol=? ORDER BY id", (symbol.strip().upper(),))
        return [dict(r) for r in cur.fetchall()]

    # --- directives + backtest reports (W2-F1, consumed by W3) --------------
    def save_directives(self, directives: list) -> int:
        now = utcnow().isoformat()
        rows = []
        for d in directives:
            dd = d.to_dict()
            rows.append((dd["id"], now, dd["reason"],
                         json.dumps(dd["evidence_refs"]),
                         json.dumps(dd["focus_sections"]),
                         json.dumps(dd["focus_tickers"]),
                         dd["aggressiveness_preset"],
                         json.dumps(dd["schedule_task"])))
        self.conn.executemany(
            "INSERT OR REPLACE INTO directives (id, created_at, reason, "
            "evidence_refs, focus_sections, focus_tickers, "
            "aggressiveness_preset, schedule_task) VALUES (?,?,?,?,?,?,?,?)",
            rows)
        self.conn.commit()
        return len(rows)

    def recent_directives(self, limit: int = 50) -> list:
        from .contracts.schemas import Directive
        cur = self.conn.execute(
            "SELECT * FROM directives ORDER BY created_at DESC LIMIT ?",
            (limit,))
        out = []
        for r in cur.fetchall():
            d = dict(r)
            d.pop("created_at", None)
            for k in ("evidence_refs", "focus_sections", "focus_tickers",
                      "schedule_task"):
                # explicit None check: a stored-but-falsy value ({} or [])
                # must round-trip, not collapse to the default
                val = json.loads(d[k]) if d[k] not in (None, "") else None
                if val is None:
                    val = None if k == "schedule_task" else []
                d[k] = val
            out.append(Directive.from_dict(d))
        return out

    def save_backtest_report(self, report) -> None:
        d = report.to_dict()
        self.conn.execute(
            "INSERT INTO backtest_reports (created_at, period, n_ideas, "
            "hit_rate, avg_rr, max_dd, per_preset, n_open, n_no_data) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (utcnow().isoformat(), d["period"], d["n_ideas"], d["hit_rate"],
             d["avg_rr"], d["max_dd"], json.dumps(d["per_preset"]),
             d.get("n_open", 0), d.get("n_no_data", 0)))
        self.conn.commit()

    def recent_backtest_reports(self, limit: int = 20) -> list:
        from .contracts.schemas import BacktestReport
        cur = self.conn.execute(
            "SELECT period, n_ideas, hit_rate, avg_rr, max_dd, per_preset, "
            "n_open, n_no_data "
            "FROM backtest_reports ORDER BY id DESC LIMIT ?", (limit,))
        return [BacktestReport.from_dict(
            {**dict(r), "per_preset": json.loads(r["per_preset"] or "{}"),
             "n_open": r["n_open"] or 0, "n_no_data": r["n_no_data"] or 0})
            for r in cur.fetchall()]

    # --- agent state (W2-D1 crash-restart persistence) ----------------------
    def state_set(self, key: str, value) -> None:
        self.conn.execute(
            "INSERT INTO agent_state (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (key, json.dumps(value), utcnow().isoformat()))
        self.conn.commit()

    def state_get(self, key: str, default=None):
        row = self.conn.execute(
            "SELECT value FROM agent_state WHERE key=?", (key,)).fetchone()
        return default if row is None else json.loads(row["value"])

    def recent_headlines(self, limit: int = 50) -> list[dict]:
        cur = self.conn.execute(
            "SELECT title, vendor, section, url, published, score, reason "
            "FROM news_items ORDER BY (score IS NULL), score DESC, published DESC "
            "LIMIT ?", (limit,))
        return [dict(r) for r in cur.fetchall()]

    def count_news(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM news_items").fetchone()[0])
