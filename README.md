# Quant Trading Lab

Two independent Python projects share this repository.

- [Grid Agent](Grid_agent/README.md) contains a Webull sandbox application and offline grid, trend and stock selection experiments. Start with the [trend study](Grid_agent/dev/claude/08-result.md).
- [News Agent](#news-agent) monitors news and evaluates market signals. Its package and commands remain at the repository root.

Each project has its own dependencies, tests and configuration. News signals do not route orders into Grid Agent. Published research is historical simulation.

## News Agent

A fused **news → market-signal** agent: it pulls financial news from many
sources, ranks it with LLMs, converts high-conviction stories into directional
long/short **opportunities** (with ATR-based stop-loss / take-profit), runs an
always-on session-aware **monitor** over a watchlist plus macro events, grades
its own alerts with a **backtest engine**, and surfaces everything in a local
PySide6 **desktop app**.

> **Alerts only — it never places trades.** The agent proposes, warns, and
> monitors. Order execution is out of scope, except an opt-in **shadow paper
> track** that mirrors accepted equity ideas to Alpaca's PAPER endpoint.

## Highlights

- **Multi-source ingestion** — curated RSS/Google-News feeds across Business,
  Technology, World, Markets, Macro and FX, plus runtime-registered user
  sources; concurrent fetch, cross-vendor near-duplicate dedupe, Google-News
  link resolution, optional full-article body fetch.
- **LLM analysis & ranking** — multi-provider router (DeepSeek / OpenAI /
  Anthropic / Gemini) driven by a per-role model registry (`llm/models.yaml`)
  with fallback chains and a cost ledger; a ticker-validation gate rejects
  hallucinated symbols; relevance scoring fails open to keyword matching when
  no key is configured.
- **Signal engine** — per-symbol weighted sentiment aggregation (long and
  short paths, FX support), Wilder ATR(14) × preset-multiplier stop/target
  (conservative / normal / aggressive presets), advisory options mapping v1.
- **Risk firewall** — the sole factory for the frozen `Opportunity` contract;
  deterministic and non-bypassable, vetoes and clamps are audited.
- **Always-on monitor** — one asyncio loop whose cadence follows the US
  session (premarket / RTH / after-hours / overnight / weekend), macro-calendar
  high-alert windows (FOMC/NFP/CPI) with surprise detection, price-feed
  co-triggers (price move + fresh same-symbol news ⇒ alert) and Windows toast
  notifications.
- **Autonomy layer** — a guard-audited mission controller turns backtest
  reports + macro state into directives (preset changes, scheduled extra
  scans) that must pass hard, immutable bounds.
- **Backtest engine** — event-ordered, look-ahead-free grading of stored
  opportunities against daily bars (gap-at-open rules, long/short/FX) plus a
  deterministic ATR-multiplier sweep for nightly report-driven preset tuning.
- **Desktop app** — a single qasync event loop hosts Qt and the monitor; the
  UI renders read-only `ApiState` snapshots (no cross-thread traffic) with
  tabs for Opportunities, Watchlist, Macro, Models, Autonomy, Backtest and
  Status, plus Pause/Resume and a Kill switch.

Recent work is on **market-data provenance** (Phase 2): every price `Quote`
now records which producer and symbol it came from, `NewsItem` enrichment is
persisted and resolvable by URL, `Opportunity` rows keep full provenance
without breaking older rows, evidence weight is tracked separately from LLM
relevance, and market-data degradation stages / snapshot budgets / failed
panel reads are surfaced to the UI instead of failing silently.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # fill in whichever provider key you have
```

Minimum requirements: Python ≥ 3.11 (verified on 3.13, Windows).

## Usage

```bash
# One-shot ingestion pipeline: fetch -> dedupe -> resolve -> rank -> store -> export
python -m news_agent.cli run [--sections Markets FX Macro] [--articles] [--signals] [--preset normal]

# Always-on monitor (watchlist + macro + co-trigger alerts)
python -m news_agent.cli monitor [--preset normal] [--sections Markets FX Macro] [--no-signals]

# Desktop app (monitor autostarts; add --no-autostart to launch paused)
start.bat                    # or: python -m news_agent.cli ui

# Backtest stored opportunities (grading) / ATR-multiplier sweep
python -m news_agent.cli backtest [--days 30] [--save]

# Source management & inspection
python -m news_agent.cli sources
python -m news_agent.cli add-source --vendor "My FX Blog" --section FX --url https://site/feed
python -m news_agent.cli show --limit 25
```

Key outputs: `output/news_agent.db` (SQLite store), `output/audit/audit_YYYY-MM-DD.jsonl`
(pipeline audit trail), `output/news_YYYY-MM-DD.json` (headline export),
`output/opportunities_YYYY-MM-DD.json` (signal export). Set `NEWS_AGENT_OUTPUT`
to relocate the output directory.

## Configuration

Environment variables (`.env`, never committed):

| Variable | Meaning |
|---|---|
| `RANK_MODEL` | Model for ranking (provider inferred from the name); default `deepseek-v4-flash` |
| `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` | Provider keys; only the one your model needs is required |
| `NEWS_AGENT_OUTPUT` | Override the `output/` directory |
| `NEWS_AGENT_PAPER_TRACK=1` | Opt in to the Alpaca **paper** mirror track (never the live host — enforced by a test) |

Per-role model settings (which model per role, fallback chains, temperature)
live in `news_agent/llm/models.yaml`; the registry hot-reloads on next launch.
No API keys are stored in the app — keys are read from `.env`.

## Storage & contracts

- Records are immutable, enum-validated, coherence-checked dataclasses in
  `news_agent/contracts/`, exported as JSON Schema to `schemas/`.
- SQLite tables (idempotent migrations): `news_items`, `opportunities`,
  `macro_events`, `watchlist_history`, `directives`, `backtest_reports`,
  `agent_state`, `llm_calls` (cost ledger), plus runs/sources.
- Every market-data record carries provenance (producer + symbol); news and
  opportunity rows are enriched and resolvable (by URL) after the fact without
  rewriting history.

## Desktop app tabs

Opportunities (entry/SL/TP + firewall verdict), Watchlist (lifecycle badges,
add symbol, per-symbol history), Macro (calendar + surprises), Models
(per-role status, connectivity test, cost ledger), Autonomy (presets,
guard-audited directives log), Backtest (report history, run now), Status
(monitor cursor, per-stage failure counters, alert log).

## Project layout

```
news_agent/
  sources.py      builtin + user feed registry (native / gnews / scrape)
  fetch.py        concurrent fetch + normalize
  gnews.py        Google-News redirect-link resolution
  dedupe.py       cross-vendor near-duplicate clustering
  article.py      full-article body fetch
  net.py          URL / anchor validation and allow-listing
  rank.py         LLM relevance ranking (fail-open to keywords)
  analyze.py      per-story LLM analysis + hallucinated-ticker gate
  audit.py        per-day JSONL audit log
  export.py       news_YYYY-MM-DD.json exporter
  pipeline.py     orchestration (ingestion + optional signal chain)
  storage.py      SQLite store: taxonomy, enrichment, provenance
  watchlist.py    WATCH -> FLAGGED -> MONITORING lifecycle (full history)
  contracts/      frozen, validated contracts + JSON-Schema export
  llm/            per-role model registry, multi-provider router, cost ledger
  data/           daily bars + ATR, quotes (provenance-aware), FX rates
  signals/        engine, ATR SL/TP, options mapping, run orchestration
  risk/           deterministic firewall (sole Opportunity factory)
  macro/          economic calendar, high-alert windows, geopolitics pass
  monitor/        asyncio service, sessions, price feed, co-trigger, notify
  autonomy/       guard bounds + mission controller + scheduled tasks
  backtest/       look-ahead-free replay grading + ATR sweep
  paper/          Alpaca paper-track mirror (opt-in)
  ui/             Qt app, headless ApiState builder, charts, theme
  cli.py          command-line entry point
tests/            pytest suite (hermetic, no network / no live keys)
```

`schemas/` at the repo root holds the generated JSON-Schema exports from
`news_agent/contracts/`; `requirements.txt`, `pyproject.toml`, `start.bat`
and `.env.example` live beside `news_agent/`.

## Tests

```bash
python -m pytest tests -q
```

The suite is hermetic: adapters are pinned with fixtures and no test touches
the network or a real provider key. It covers ingestion, dedupe/rank, storage
taxonomy and migrations, contracts, signal engine, firewall invariants
(grep-level "no path around it" checks), monitor scheduling, co-trigger
notifications, backtest replay/sweep, autonomy guard bounds, and the UI state
builder.

## Disclaimer

Educational / research software. It does not execute trades and is not
investment advice. Market data quality degrades gracefully, but verify any
alert before acting on it.
