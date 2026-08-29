# News_agent

A fused daily **news → market-signal** agent. It pulls news from many sources,
and (in later milestones) turns it into daily long/short opportunities with
stop-loss / take-profit, continuously monitors a watchlist and macro events
overnight, and surfaces everything in a local Qt desktop app. **Alerts only —
it never places trades.**

See [`WORKSPACE_INSPECTION.md`](WORKSPACE_INSPECTION.md) for the full
architecture, gap analysis, and the M0–M4 roadmap.

## Status — M0 (ingestion + storage)

Implemented now:

- **Concurrent multi-source ingestion** — builtin curated feeds across
  Business / Technology / World / Markets / **Macro** / **FX**, plus
  **user-added sources** you register at runtime (RSS, Google-News topic, or
  a best-effort HTML scraper).
- **Dedup + Google-News link resolution + optional full-article body fetch.**
- **Multi-provider LLM ranking** — DeepSeek / OpenAI / Anthropic / Gemini,
  chosen by model name, fail-open to keyword scoring when no key is set.
- **SQLite storage** (`output/news_agent.db`) with cross-run dedupe, a per-day
  **JSONL audit log**, and the stable **`news_YYYY-MM-DD.json`** export that the
  sibling `Trading_agent` already consumes.

Not yet (later milestones): directional long/short + ATR-based SL/TP (M1),
continuous overnight monitor + macro calendar via OpenBB (M2), source/asset
self-discovery (M3), PySide6 desktop UI (M4).

## Setup

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env    # then add whichever provider key you have
```

## Usage

```bash
# Full ingestion: fetch -> dedupe -> resolve -> rank -> store -> export JSON
python -m news_agent.cli run

# Focus on the user's asset classes / macro
python -m news_agent.cli run --sections Markets FX Macro

# Also download full article bodies (slower; richer LLM context)
python -m news_agent.cli run --articles

# Manage sources
python -m news_agent.cli sources
python -m news_agent.cli add-source --vendor "My FX Blog" --section FX --url https://site/feed

# Inspect what's stored
python -m news_agent.cli show --limit 25
```

## Tests

```bash
python -m pytest tests -q
```

## Layout

```
news_agent/
  sources.py     builtin + user feed registry (native / gnews / scrape)
  fetch.py       concurrent fetch + normalize + HTML scrape
  gnews.py       Google-News redirect-link resolution
  dedupe.py      cross-vendor near-duplicate clustering
  article.py     full-article body fetch
  providers.py   multi-provider LLM router (deepseek/openai/anthropic/gemini)
  rank.py        relevance ranking (fail-open to keywords)
  storage.py     SQLite store (runs / sources / news_items)
  audit.py       per-day JSONL audit log
  export.py      news_YYYY-MM-DD.json (Trading_agent contract)
  pipeline.py    M0 orchestration
  cli.py         command-line entry point
```
