# News_agent — Workspace Inspection & Architecture Plan

> Generated 2026-08-29 by a parallel inspection of every project under `D:\Quant`
> (9 subsystem surveys + architect synthesis). Locked decisions captured at top.

## Locked decisions (2026-08-29)
- **Execution posture: ALERTS ONLY.** Agent surfaces long/short ideas + SL/TP in the app / notifications; user places trades. (Optional shadow *paper* track allowed for track-record, never live orders.)
- **Asset classes:** US equities & ETFs, **FX**, and **options on those underlyings**. (No crypto / futures as primary.)
- **Data:** reuse existing keys (Finnhub, DeepSeek, Alpaca, GNews) **and** willing to pay for better news/market data.
- **Macro tracking required:** rates, NFP, CPI/FOMC, wars, geopolitics.
- **UI target:** local Qt desktop app.

---

## 1. Workspace map

**News_agent** (`D:\Quant\News_agent\news-agent`) — **Working.** An "Economic News Agent": a single-shot daily pipeline that fetches RSS/Google-News from ~11 outlets, age-filters, fuzzy-dedupes (`newsagent\dedupe.py`), resolves Google-News redirect links (`newsagent\gnews.py`), and LLM-ranks each story 0–10 for relevance or portfolio-materiality (`newsagent\rank.py`) via Gemini or DeepSeek with a keyword fallback. Renders a static HTML file or a stdlib SPA (`newsagent\server.py` + `webapp.py`), and exports `news_YYYY-MM-DD.json` for a downstream trading agent. Its crown jewel is the portfolio **exposure graph** (`newsagent\portfolio.py`) mapping holdings to suppliers/customers/competitors/macro/regulatory neighbors. No price data, no directional signals, no scheduling, no continuous monitoring. Everything fails open.

**Trading_agent** (`D:\Quant\Trading_agent`) — **Working prototype (Phase 1); the strongest reuse base.** A US-equity, long-only, alerts-only decision-support engine. It *consumes* News_agent's JSON export (`data\news_feed.py`) to compute per-ticker "heat", joins overnight/pre-market price context (`data\daily.py`, `data\extended.py`), runs a two-layer confluence score (`signals\confluence.py`), passes it through a non-bypassable risk firewall (`risk\firewall.py`), and builds share-denominated trade plans with fixed-% stop/target (`planning\plan.py`). Has a SCAN/LOCK state machine + stdlib HTML dashboard on port 8768, an optional Alpaca **paper** bracket-order harness (`paper\alpaca_paper.py`), a Qlib-ported Alpha158+LightGBM ML layer honestly reported as no-edge and gated off (`ml_gate_live=False`), and forward-grading/backtest tooling (`backtest\replay.py`, `store\records.py`). DeepSeek is narration-only, never in the scoring path.

**ai_qt_stock** (`D:\Quant\ai_qt_stock`) — **Working prototype; pattern donor. NOT Qt** ("qt" = quant); the UI is a **Streamlit** web app on port 8503. Its real value is the **decision-safety spine**: `indicator_snapshot.py` (frozen snapshot + hash) → `alpaca_ai_decision.py` (LLM proposal) → `hard_decision_firewall.py` (deterministic clamp/veto) → `trade_state_machine.py` → `audit_logger.py` (per-day JSONL). Trading_agent's firewall + DeepSeek plumbing are ported from here. Caveats: manual "AI Decision" path bypasses the firewall; extended hours firewall-blocked by default; carries dead A-share config keys.

**OpenBB-develop** (`D:\Quant\OpenBB-develop`) — **Reference / candidate data backend (external, AGPL-3.0).** "Connect once, consume everywhere" data layer (v4.7.x): standardized Pydantic models + 33 vendor adapters + asset-class routers. Directly useful: `standard_models\world_news.py`, `company_news.py`, and especially `economic_calendar.py` (date/country/event/importance/consensus/previous/actual — serves macro goal). Ships an MCP server exposing news/price/macro as LLM tools. Pure data layer — no signals, scheduling, or discovery. **AGPL ⇒ run as a separate process, don't import into the Qt app.**

**qlib-main** (`D:\Quant\qlib-main`) — **Reference only (architecture donor).** Microsoft Qlib, offline numeric-factor quant platform. Zero news/text/LLM, no SL/TP/short concept. Borrow *patterns* not code: the `Signal → Strategy.generate_trade_decision → Order` seam, the pluggable collector contract, the time-varying universe filter (`qlib\data\filter.py`), and `init_instance_by_config`. Do **not** port its `.bin` store, Cython engine, mlflow, or China-A-share rules.

---

## 2. Gap analysis vs the 7 goals

| Goal | Closest existing code | What's missing |
|---|---|---|
| 1. Daily news from many platforms | `newsagent\main.py` pipeline; `feeds.py`; `dedupe.py`; `gnews.py`; `finnhub.py` | Static ~11-vendor English-financial registry; serial fetch; no full-article body; no non-US/non-English sources |
| 2. LONG+SHORT ideas w/ SL/TP across asset classes | `contrarian.classify()` + `bias_gate`; `planning\plan.py`; `risk\firewall.py`; `paper\alpaca_paper.submit_bracket` | Long-only (short is a stub); SL/TP fixed-% not volatility/structure-derived; equities-only (no FX/options); LLM not in idea generation; direction inferred from price gap, not news sentiment |
| 3. Fully automated overnight price+news monitoring | `ui\server.py` `_loop`/`_wake`; `cmd_scan --loop`; `detect_session`; `agent_state.json`; `data\extended.py` | News loaded once at premarket, never refreshed in loop; extended hours firewall-blocked; daily/5-min cadence, no streaming; equities go idle overnight |
| 4. Many sources, user OR self-discovered | `feeds.py` + `gnews_url()`; OpenBB Fetcher/registry pattern | No web-search discovery of new outlets; no runtime add-feed; no generic RSS/HTML-scraper adapter for arbitrary URLs |
| 5. Recommend NEW off-watchlist assets | `contrarian.run_premarket()` heat-expansion; `expansion_plan.md` MarketMovers | Prompts forbid inventing tickers; no NER/entity extraction of novel tickers from text; discovery is price-driven not news-driven |
| 6. Monitor related news/correlated assets | `portfolio.py` exposure graph (SEED + LLM enrich + cache) | Graph built once per rank, not a live loop; no event-propagation / sympathy monitoring |
| 7. Track macro events/policy | `portfolio.py` macro/regulatory channels; `get_market_context`; OpenBB `economic_calendar.py` | No integrated economic calendar; no scheduled-vs-surprise distinction; no structured geopolitics/war event model |

---

## 3. Recommended architecture

Build at `D:\Quant\News_agent\` as a new fused package — a **single always-on application** fusing news + price + signal + monitoring, replacing the current two-process file-drop handoff. Keep the discipline all three prototypes share: **LLM proposes, deterministic firewall disposes; LLM out of numeric scoring; everything audited; alerts-only.**

- **Ingestion** — *Borrow + refactor from News_agent.* Reuse `feeds.py`, `fetch.py`, `dedupe.py`, `gnews.py`, `models.Headline`, `providers.complete_json`. Make fetch concurrent, add a generic RSS/HTML-scraper source mode (paste arbitrary outlet URLs), add full-article fetch.
- **Source discovery** — *Build new*, using the OpenBB adapter/registry pattern + `gnews_url()` as the search primitive. A periodic WebSearch pass proposes candidate outlets; new sources self-register.
- **NLP/LLM analysis** — *Borrow spine from News_agent + ai_qt_stock.* Reuse `rank.py` + strict-JSON prompt conventions. **Extend schema** to emit per story: sentiment/direction, extracted tickers/assets (relax "never invent tickers" — the goal-5 unlock), affected-asset attribution, thesis.
- **Signal + SL/TP engine** — *Borrow structure, build new sides.* Reuse `contrarian.classify()`/`bias_gate` + `planning\plan.py` (long) + the bracket shape for expected levels. **Build:** SHORT path, volatility/ATR-based SL/TP, and FX + options generalizations. Wrap every idea in the firewall. LLM stays out of the numeric score.
- **Watchlist + asset discovery** — *Borrow from qlib + Trading_agent.* Persistent, time-varying watchlist (qlib `filter.py` semantics) with add/remove history + a per-asset lifecycle map (WATCH → FLAGGED → MONITORING) — note the existing SCAN/LOCK machine allows only one position; you need a per-asset map.
- **Macro-event tracker** — *Borrow OpenBB, build interpreter.* Pull scheduled calendar from OpenBB `economic_calendar.py` (FMP/FRED/Nasdaq/TradingEconomics). Add a scheduler that knows FOMC/NFP/CPI times + scheduled-vs-surprise flag, plus an LLM pass over World news for geopolitics/war/policy.
- **Continuous monitor / scheduler** — *Borrow the loop, upgrade it.* Start from `ui\server.py` `_loop`/`_wake` + `detect_session` (fixed version). **Refresh news inside the loop** (key gap), session-aware cadences, prefer APScheduler/asyncio over a raw thread. Persist each cycle.
- **Storage** — SQLite `RecordStore` + per-day JSONL audit. Extend taxonomy with `news_items`, `opportunities`, `sources`, `macro_events`, `watchlist_history`. Optionally keep emitting `news_YYYY-MM-DD.json` so the existing Trading_agent still plugs in.
- **Qt UI** — *Build new; nothing reusable exists.* **PySide6 (LGPL)** with a thin poll-and-render client over a single serializable snapshot, mirroring `ui\engine.api_state()`. Run the monitor engine on a background QThread / in-process asyncio loop; QWidgets/QML render the same state dict the headless layer produces (build & test headless first). Consume OpenBB as a **separate MCP/REST process**, not an import (AGPL).

---

## 4. Phased roadmap

- **M0 — Fuse into one package & harden ingestion.** New `News_agent` package, lift the pipeline, concurrent fetch, generic user-RSS/scraper sources, full-article fetch, SQLite + JSONL audit. → durable daily news store.
- **M1 — News → directional ideas with SL/TP (headless).** Extend LLM schema (direction + tickers + thesis); port firewall; generalize `build_plan` to ATR-based SL/TP; add SHORT via `bias_gate`; off-watchlist ticker extraction. Validate with `backtest\replay.py` before trusting. → daily long/short list with levels.
- **M2 — Continuous monitor + macro calendar.** Wrap M1 in the `_loop`/`_wake` monitor with in-loop news refresh + session-aware cadence; add a price feed so overnight moves co-trigger with news; integrate `economic_calendar.py` + geopolitics LLM pass; live correlated-asset loop. → headless always-on agent, goals 1–7 at prototype level.
- **M3 — Source self-discovery + dynamic watchlist.** WebSearch outlet discovery (OpenBB registry pattern) + persistent promote/demote watchlist lifecycle. → goals 4 & 5 self-driving.
- **M4 — Qt desktop app.** PySide6 shell against the frozen `api_state()` snapshot: watchlist, opportunity cards (direction/SL/TP/thesis), macro timeline, monitor status, source manager. Optional shadow paper track. → the local Qt app.

---

## 5. Key risks & watch-outs

- **Auto-trading danger.** Every existing project deliberately stops at alerts/paper. Keep it alerts-only; the ML is honestly no-edge (`ml_gate_live=False`, ICIR ≈ 0) and the gap-fade finding is a 3–5 session swing, not a day-1 bounce. Forward-validate before trusting; never wire live execution.
- **LLM reliability for SL/TP + direction.** LLMs are unreliable at numeric levels. Keep the LLM as advisory proposer; derive SL/TP numerically (ATR/structure) with the firewall clamping ranges. Relaxing "never invent tickers" for discovery raises hallucinated-ticker risk — validate every extracted symbol against a real quote before it enters the watchlist.
- **Data/API cost & paywalls.** Richest news (Benzinga, FMP, Intrinio, Tiingo) and best macro are paid; FT/WSJ/Bloomberg yield only what a subscription allows. Free tier = yfinance + biztoc + Google-News RSS + scrapers.
- **Rate limits & fragility.** Google-News link resolution reverse-engineers an internal `batchexecute` handshake and can break; Finviz/Yahoo movers are HTML scrapes. Keep disk-cache + fail-open + per-source try/except; design DOM-agnostic parsers with fallbacks.
- **Overnight-monitoring feasibility.** US equities have little live off-hours price data and the firewall blocks extended-hours action by default — genuine overnight coverage realistically means **FX (24/5) + futures (ES/NQ/VIX) + news**, with equities/options waking near the open. True tick streaming needs a websocket feed (Alpaca/Polygon) none of the current projects implement. **FX being in-scope is what makes overnight monitoring actually feasible.**
- **Options add real complexity.** Chains, expiries, IV/greeks, and liquidity — needs an options-quote source (paid) and a mapping from an underlying thesis to a specific contract + its own SL/TP semantics.
- **Licensing.** OpenBB is AGPL-3.0 (separate process). Prefer PySide6 (LGPL) over PyQt (GPL/commercial).
- **Architecture debt to NOT inherit.** The firewall-bypassing manual path + dead A-share keys in `ai_qt_stock`; qlib's China rules and `.bin`/mlflow infra; the single-position SCAN/LOCK assumption; forward-dated/aspirational model IDs in docs (`gemini-3.5-flash`, `deepseek-v4`) that may not exist. Unify the two divergent DeepSeek clients before building.
