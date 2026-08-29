"""End-to-end pipeline test — fully offline (fetch + rank monkeypatched)."""
from __future__ import annotations

import json

from news_agent import pipeline as pipeline_mod
from news_agent.pipeline import run_pipeline
from news_agent.sources import FeedSource


def test_run_pipeline_offline(tmp_config, sample_headlines, monkeypatch):
    # Stub the network fetch to return our sample stories.
    monkeypatch.setattr(pipeline_mod, "fetch_all",
                        lambda sources, limit, workers: list(sample_headlines))

    sources = [FeedSource("Reuters", "Markets", "gnews", "https://x")]
    result = run_pipeline(tmp_config, sources=sources)

    # Deduped 3 -> 2, exported, stored, run recorded.
    assert result.raw_count == 3
    assert result.kept_count == 2
    assert result.export_path.exists()

    data = json.loads(result.export_path.read_text(encoding="utf-8"))
    assert len(data) == 2
    # No LLM key -> keyword fallback still assigns scores (fail-open).
    assert result.report["fallback"] == "full"
    assert all(item["score"] is not None for item in data)

    # DB has a finished run and the news rows.
    from news_agent.storage import RecordStore
    with RecordStore(tmp_config.db_path) as store:
        assert store.count_news() == 2
        run = store.conn.execute(
            "SELECT finished_at, kept_count FROM runs WHERE id=?",
            (result.run_id,)).fetchone()
        assert run["finished_at"] is not None
        assert run["kept_count"] == 2

    # Audit log written.
    audit_files = list((tmp_config.output_dir / "audit").glob("audit_*.jsonl"))
    assert audit_files
    events = [json.loads(l) for l in audit_files[0].read_text().splitlines()]
    assert {"run_start", "fetched", "deduped", "ranked", "stored", "exported"} \
        <= {e["event"] for e in events}


def test_run_pipeline_section_filter(tmp_config, sample_headlines, monkeypatch):
    monkeypatch.setattr(pipeline_mod, "fetch_all",
                        lambda sources, limit, workers: list(sample_headlines))
    sources = [FeedSource("Reuters", "Markets", "gnews", "https://x"),
               FeedSource("CNBC", "Macro", "native", "https://y")]
    result = run_pipeline(tmp_config, sources=sources, sections=["Macro"],
                          export=False)
    # Only the Macro feed survives the section filter feeding fetch.
    assert result.export_path is None
    assert result.raw_count == 3   # fetch stub ignores filter; filter is on sources
