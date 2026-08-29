"""Storage roundtrip + JSON export contract tests."""
from __future__ import annotations

import json
from datetime import date

from news_agent.export import export_json
from news_agent.models import Headline, utcnow
from news_agent.sources import BUILTIN_FEEDS
from news_agent.storage import RecordStore


def test_storage_roundtrip_and_crossrun_dedupe(tmp_path, sample_headlines):
    db = tmp_path / "t.db"
    with RecordStore(db) as store:
        store.upsert_sources(BUILTIN_FEEDS[:3])
        run1 = store.start_run(feeds=3)
        store.upsert_headlines(run1, sample_headlines)
        store.finish_run(run1, raw_count=3, kept_count=3,
                         report={"provider": "none", "fallback": "full"})
        assert store.count_news() == 3
        # Re-running the same stories inserts nothing new (content_hash PK).
        run2 = store.start_run(feeds=3)
        store.upsert_headlines(run2, sample_headlines)
        assert store.count_news() == 3
        rows = store.recent_headlines(limit=10)
        assert len(rows) == 3


def test_storage_preserves_article_text_on_update(tmp_path):
    db = tmp_path / "t.db"
    h = Headline(title="Story", url="u", vendor="V", section="Markets",
                 published=utcnow(), article_text="full body")
    with RecordStore(db) as store:
        r1 = store.start_run()
        store.upsert_headlines(r1, [h])
        # Second run without body must not wipe the stored body.
        h2 = Headline(title="Story", url="u2", vendor="V", section="Markets",
                      published=utcnow(), article_text="")
        r2 = store.start_run()
        store.upsert_headlines(r2, [h2])
        row = store.conn.execute(
            "SELECT article_text, url FROM news_items").fetchone()
        assert row["article_text"] == "full body"   # preserved
        assert row["url"] == "u2"                     # other fields updated


def test_export_json_matches_legacy_contract(tmp_path, sample_headlines):
    for h in sample_headlines:
        h.score = 7.0
        h.affects = [{"ticker": "NVDA", "channel": "direct"}]
    path = export_json(sample_headlines, tmp_path, on_date=date(2026, 8, 29))
    assert path.name == "news_2026-08-29.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, list) and len(data) == 3
    item = data[0]
    # The exact shape Trading_agent/data/news_feed.py consumes.
    assert set(item) == {"title", "url", "vendor", "section", "published",
                         "age_hours", "score", "reason", "keyword_hits",
                         "affects", "alternates"}
    assert item["affects"][0]["ticker"] == "NVDA"
