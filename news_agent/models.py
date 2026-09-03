"""Normalized data model shared across the pipeline.

``Headline`` extends the original news-agent record with M0 fields
(``article_text``, ``fetched_at``, ``content_hash``) WITHOUT changing the
legacy ``to_dict()`` shape — ``Trading_agent`` reads that JSON and must keep
working. Richer storage uses :meth:`Headline.to_record`.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

# Portfolio-attribution channels (kept identical to the legacy ranker contract).
CHANNELS = ("direct", "supplier", "customer", "competitor", "macro", "regulatory")

_NORM_RE = re.compile(r"[^a-z0-9 ]+")
_WS_RE = re.compile(r"\s+")


def utcnow() -> datetime:
    """Timezone-aware current UTC (single choke point, easy to patch in tests)."""
    return datetime.now(timezone.utc)


def compute_content_hash(title: str, vendor: str = "") -> str:
    """Stable cross-run identity for a story.

    Normalizes the title (lowercase, alphanumeric-only) so trivial punctuation
    or casing differences collapse to one hash. Used as the SQLite dedupe key
    so re-running the same day inserts nothing new.

    Vendor is intentionally EXCLUDED: after dedup the surviving representative's
    vendor can change between runs, so including it would re-insert the same
    story. The ``vendor`` parameter is kept for call-site compatibility only.
    For non-ASCII titles (e.g. CJK) that normalize to empty, fall back to the
    raw lowered title so distinct stories don't collide on an empty hash.
    """
    norm = _WS_RE.sub(" ", _NORM_RE.sub(" ", (title or "").lower())).strip()
    if not norm:
        norm = (title or "").strip().lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()  # noqa: S324 (non-crypto id)


@dataclass
class Headline:
    title: str
    url: str
    vendor: str
    section: str                       # one of feeds.SECTIONS
    published: datetime | None         # timezone-aware UTC, or None if absent
    summary: str = ""

    # Populated later in the pipeline:
    alternates: list[dict] = field(default_factory=list)   # dupes: {vendor,url}
    score: float | None = None         # 0-10 relevance/materiality from the ranker
    weight_source: str | None = None   # "llm_rank" | "keyword" — who set score
    reason: str = ""                   # one-line justification from the ranker
    keyword_hits: list[str] = field(default_factory=list)  # cheap cross-check
    affects: list[dict] = field(default_factory=list)      # portfolio: {ticker,channel}

    # M0 additions (not part of the legacy to_dict contract):
    article_text: str = ""             # full body text, if fetched
    fetched_at: datetime | None = None  # when this run pulled it

    @property
    def age_hours(self) -> float | None:
        if not self.published:
            return None
        delta = utcnow() - self.published
        return delta.total_seconds() / 3600.0

    @property
    def content_hash(self) -> str:
        return compute_content_hash(self.title, self.vendor)

    def sort_key(self) -> tuple:
        # Higher score first; then newer first. None-safe.
        s = self.score if self.score is not None else -1.0
        ts = self.published.timestamp() if self.published else 0.0
        return (-s, -ts)

    def to_dict(self) -> dict:
        """LEGACY JSON contract consumed by Trading_agent. Do not remove keys."""
        return {
            "title": self.title,
            "url": self.url,
            "vendor": self.vendor,
            "section": self.section,
            "published": self.published.isoformat() if self.published else None,
            "age_hours": self.age_hours,
            "score": self.score,
            "reason": self.reason,
            "keyword_hits": self.keyword_hits,
            "affects": self.affects,
            "alternates": self.alternates,
        }

    def to_record(self) -> dict:
        """Full serializable form for SQLite storage (superset of to_dict)."""
        rec = self.to_dict()
        rec.update(
            content_hash=self.content_hash,
            article_text=self.article_text,
            fetched_at=self.fetched_at.isoformat() if self.fetched_at else None,
            summary=self.summary,
        )
        return rec
