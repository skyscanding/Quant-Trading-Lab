# News_agent

A fused daily **news → market-signal** agent. It pulls news from many sources,
and (in later milestones) turns it into daily long/short opportunities with
stop-loss / take-profit, continuously monitors a watchlist and macro events
overnight, and surfaces everything in a local Qt desktop app. **Alerts only —
it never places trades.**

See [`WORKSPACE_INSPECTION.md`](WORKSPACE_INSPECTION.md) for the full
architecture, gap analysis, and the M0–M4 roadmap.

## Status — M4 (desktop app) landed

W4 J/K/L landed (2026-08-29): **PySide6 desktop app** (`start.bat` or
`python -m news_agent.cli ui`). One qasync event loop hosts both Qt and the
asyncio monitor — no cross-thread traffic; the UI polls immutable `ApiState`
snapshots (built headless in `ui/state.py`, zero Qt imports, unit-tested).

Tabs and controls (all live):
- **Opportunities** — accepted ideas with entry/SL/TP, firewall verdict,
  option hint, thesis.
- **Watchlist** — lifecycle badges; add-symbol; per-symbol history dialog.
- **Macro** — calendar + surprises for the coming week.
- **Models** — per-role model/provider/key status; connectivity test;
  key entry saved to `.env` (never displayed); LLM cost ledger.
- **Autonomy** — current preset, guard-audited directives log,
  **Force conservative** override.
- **Backtest** — report history with open/no-data counters; **Run now**.
- **Status** — monitor cursor state, per-stage failure counters, alert log.
- Header: session/preset/running badges, **Pause/Resume**, **Kill switch**
  (stops the monitor + clears scheduled tasks, with confirmation).

**Shadow paper track** (`paper/alpaca_paper.py`): opt-in via
`NEWS_AGENT_PAPER_TRACK=1` — accepted equity ideas mirrored as bracket
orders on Alpaca's PAPER endpoint only (a test asserts the live host never
appears). The agent itself remains alerts-only.

Operator runbook:
- add/change a model: edit `models.yaml` (per-role `model`, `fallbacks`,
  `temperature`) or use the Models tab to store keys; registry hot-reloads
  on next launch.
- read the audit trail: `output/audit/audit_YYYY-MM-DD.jsonl` (pipeline),
  `directives` table (autonomy decisions + reasons), `llm-stats` (cost).
- interpret a directive: every row carries `reason` + `evidence_refs`;
  preset changes also fire a desktop alert.
- offscreen UI check: `python -m news_agent.ui.app --self-test OUT_DIR`
  renders every tab to PNG and writes a control inventory.

## Status — M3 (autonomy + backtests) in progress

W3 G/H/I landed (2026-08-29): **the agent grades and adjusts itself**.

- **Backtest engine** (`backtest/replay.py`) — event-ordered forward-grading
  of stored opportunities (enter next open, no look-ahead; explicit intrabar
  rules: adverse gap at open, stop before target; long+short+FX), plus a
  deterministic ATR-multiplier sweep (`backtest/sweep.py`). CLI:
  `python -m news_agent.cli backtest [--days 30] [--save]`.
- **Autonomy layer** (`autonomy/`) — `guard.py` holds the hard bounds
  (closed alerts-only task vocabulary, one-step promotions needing 3
  consecutive passing backtests, clamped focus lists); `controller.py` turns
  reports + macro state (+ an optional LLM focus proposal, validated as
  data) into audited `Directive` records; `tasks.py` self-schedules from
  templates with dedupe + frequency caps.
- **Monitor wiring** — nightly after-close backtest → report → controller →
  live preset change (alerted + audited), self-scheduled `extra_scan` /
  `macro_watch` tasks execute on the tick loop.
- **Watchlist lifecycle** (`watchlist.py`) — WATCH → FLAGGED → MONITORING
  with full history; news discovery adds, staleness (7d) drops; evidence
  only ever upgrades.

## Status — M2 (continuous monitor) in progress

W2 D/E/F landed (2026-08-29): **always-on session-aware monitor**.

- **Monitor loop** (`monitor/service.py`) — asyncio, cadence follows the US
  session (premarket 10m / RTH 5m / afterhours 15m / overnight 30m / weekend
  60m; macro high-alert halves it), news refreshed *inside* the loop, graceful
  Ctrl+C, crash-restart cursor in SQLite (`agent_state`).
- **Macro** (`macro/`) — Finnhub/FMP economic calendar → `MacroEvent`
  (keys optional, fail-open), FOMC/NFP/CPI high-alert windows, consensus-vs-
  actual surprise detection, geopolitics LLM pass over World/Macro news.
- **Price context** (`monitor/feed.py`) — watchlist + news-ticker snapshots,
  FX majors overnight; per-asset move thresholds (2% equity / 0.5% FX).
- **Co-trigger** (`monitor/cotrigger.py`) — price move + fresh same-symbol
  news ⇒ alert, deduped + throttled; **notifications** (`monitor/notify.py`)
  via Windows toast (plyer, optional) with fail-open to log.
- **Storage taxonomy** (`storage.py`) — `opportunities`, `macro_events`,
  `watchlist_history`, `directives`, `backtest_reports`, `agent_state`
  tables; contract round-trips; idempotent migration.

Run it: `python -m news_agent.cli monitor [--preset normal]
[--sections Markets FX Macro] [--max-ticks N] [--no-signals]`

## Status — M1 (signal engine) in progress

W1-C landed (2026-08-29): **news → directional long/short opportunities**.

- **Analysis role** (`analyze.py`) — per-story sentiment / direction / tickers /
  thesis via the per-role model registry, with a hallucinated-ticker gate
  (every symbol must resolve to a real quote; FX pairs recognized structurally).
- **Signal engine** (`signals/engine.py`) — per-symbol weighted aggregation
  with an explicit SHORT path and FX support.
- **ATR SL/TP** (`signals/sltp.py`) — Wilder ATR(14) × preset multipliers
  (conservative/normal/aggressive), pip-denominated FX display, pct fallback.
- **Risk firewall** (`risk/firewall.py`) — deterministic, non-bypassable; the
  only factory for the frozen `Opportunity` contract; vetoes carry reason
  codes, clamps are recorded (a grep-level test enforces "no path around it").
- **Options mapping v1** (`signals/options.py`) — advisory call/put class +
  expiry/moneyness buckets on high-conviction equity/ETF ideas.

Run it: `python -m news_agent.cli run --sections Markets FX Macro --signals
[--preset aggressive]` → writes `output/opportunities_YYYY-MM-DD.json`.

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
  pipeline.py    orchestration (M0 ingestion + optional --signals chain)
  cli.py         command-line entry point
  analyze.py     M1 LLM analysis role + ticker-validation gate
  contracts/     frozen dataclass contracts + JSON-Schema export
  llm/           per-role model registry, providers, cost ledger
  data/          daily bars + ATR, quotes, FX rates (fail-open adapters)
  signals/       engine, ATR SL/TP, options mapping, run orchestration
  risk/          deterministic firewall (sole Opportunity factory)
  macro/         economic calendar, event windows, geopolitics pass
  monitor/       asyncio service, sessions, price feed, co-trigger, notify
```
