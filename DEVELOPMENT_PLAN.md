# News_agent — Development Plan v2 (Phase 1: M1 → M4 + Autonomy · Phase 2: market-data provenance)

> Drafted 2026-08-29; **v2 2026-09-02**. Successor document to
> [WORKSPACE_INSPECTION.md](WORKSPACE_INSPECTION.md) (locked decisions + M0–M4 roadmap).
>
> **Phase 1 (M0 → M4) is COMPLETE** (2026-08-29 → 09-02, ahead of the planned
> 09-26 close): 342 tests green, PySide6 desktop app delivered and verified
> function-by-function. Sections 0–6 below are retained as the Phase-1 record.
>
> **Phase 2 (active)**: the market-data provenance restructure specified in
> [RESTRUCTURE_MARKET_DATA.md](RESTRUCTURE_MARKET_DATA.md) — 29 adversarially
> confirmed defects, a new `Quote` contract, and a hermetic test suite. See §7.
> Companion tracker for non-technical review: [DEVELOPMENT_PLAN_SIMPLE.md](DEVELOPMENT_PLAN_SIMPLE.md).
>
> Built with Claude Code — model assignment and effort policy in §0.

---

## 0. Scope recap & new requirements

**Locked (from WORKSPACE_INSPECTION):**
- Alerts-only. The agent never places live trades. Optional shadow *paper* track for track record.
- Asset classes: US equities & ETFs, FX, options on those underlyings.
- Reuse existing keys (Finnhub, DeepSeek, Alpaca, GNews); willing to pay for better data.
- Macro tracking: rates, NFP, CPI/FOMC, wars, geopolitics.
- UI: local Qt desktop app (PySide6, LGPL). OpenBB stays a separate process (AGPL).
- Discipline: **LLM proposes, deterministic firewall disposes.** LLM never in the numeric scoring path. Everything audited.

**New requirements (this plan):**
1. **Multi-LLM support** — pluggable API keys, different models per analysis role, hot-swappable at runtime, per-call cost ledger, fallback chains.
2. **Autonomy layer** — the system deploys its own scheduled tasks, decides what areas to focus on, adjusts analysis/strategy aggressiveness (within hard firewall limits), and runs backtests automatically to validate itself.
3. **One-month cycle**, workload sized for Claude Code multi-agent development (parallel workstreams, not single-developer pacing).

**Model & effort policy** *(regularised in v2 — replaces the Phase-1 marking convention; Phase-1 task tags below are kept as historical record)*:

Every task is tagged `[MODEL/effort]`. The model is chosen by task **category**, the
effort tier by **blast radius** — how expensive a subtle bug is. Neither is ad-hoc
per task; both come from this table:

| Category | Model | Effort | Rationale |
|---|---|---|---|
| Risk/firewall logic, backtest correctness, timezone/session math, concurrency & state machines, cache-poisoning semantics | **Fable 5** (`claude-fable-5`) | **high** | A subtle bug silently corrupts signals or flatters the autonomy dial |
| Data adapters returning contract types; threading provenance through engine/firewall | **Fable 5** | **medium** | Cross-module contract work, but each step is well-specified |
| Contract/schema edits, storage migrations, test-suite refactors, persistence plumbing, UI state | **Opus 4.8** (`claude-opus-4-8`) | **medium** | Mechanical once the schema is frozen; defaults-only rules bound the risk |
| Env/config robustness, date-string fixes, docs, `.env.example`, one-line cross-repo repoints | **Opus 4.8** | **low** | Small, isolated, easily verified |
| Adversarial review of every `[FABLE]` deliverable (2 reviewer agents: python-reviewer + silent-failure-hunter) | **Opus 4.8** | **high** | Independent eyes; findings fixed with regression tests before the gate closes |

Rules: effort tiers are set when the task enters the plan, not renegotiated mid-task;
a task that turns out to straddle categories takes the **higher** model/effort; every
`[FABLE/*]` deliverable still gets the adversarial review pass before its gate.

---

## 1. Architecture additions

Two new subsystems join the M0 pipeline; everything else follows the WORKSPACE_INSPECTION architecture unchanged.

### 1.1 Model Registry (multi-LLM, per-role)

Extends the existing [providers.py](news_agent/providers.py) router (DeepSeek / OpenAI / Anthropic / Gemini, provider inferred from model name — keep this).

```
news_agent/llm/
  registry.py      # role -> ModelSpec {model, api_key_env, temperature, timeout, fallbacks[]}
  providers.py     # moved/extended from news_agent/providers.py (add streaming optional, retry)
  ledger.py        # per-call cost/token ledger -> SQLite llm_calls table
```

**Roles** (each independently configurable in `models.yaml` / env, hot-reloadable):

| Role | Purpose | Suggested default |
|---|---|---|
| `rank` | headline relevance scoring (M0, high volume, cheap) | `deepseek-v4-flash` |
| `analyze` | per-story direction/tickers/thesis extraction (M1) | `deepseek-v4-flash` or `claude-haiku-4-5` |
| `thesis` | deep dive on top-N candidate opportunities | `claude-opus-4-8` / `gpt-*` |
| `macro` | geopolitics / world-news event interpretation | any mid-tier |
| `focus` | autonomy: focus-area allocation + aggressiveness proposals | strongest available |
| `narrate` | human-readable summaries for the UI (never in scoring) | cheapest |

Rules: every role fails open (keyword fallback for `rank`, skip for others); each call logged to the ledger with role, model, tokens, latency, cost estimate; fallback chain tried on 429/5xx/timeout before failing open. **The registry is config, not code** — adding a provider key in `.env` + a line in `models.yaml` is all a user does.

### 1.2 Autonomy layer ("mission controller")

```
news_agent/autonomy/
  controller.py    # the decision loop: reads state -> emits Directives
  directives.py    # typed Directive records (frozen dataclasses)
  aggressiveness.py# 3 presets (conservative/normal/aggressive) -> parameter bundle
  tasks.py         # task templates the controller may schedule (scan, backtest, discover, graph-refresh)
  guard.py         # hard bounds: what the controller may NEVER change
```

Design rules (this is control code — the safety-critical part):
- The controller **emits data, not code**: a `Directive` is a validated record (`focus_sections`, `focus_tickers`, `aggressiveness_preset`, `schedule_task(name, when)`), applied by deterministic code.
- **Aggressiveness is a bounded dial, not free parameters.** Each preset maps to a fixed bundle (score thresholds, max concurrent ideas, ATR SL/TP multipliers, watchlist expansion rate). The firewall's hard limits (max risk per idea, banned instruments, alerts-only) sit **outside** the dial and are not reachable by the LLM or the controller — enforced in `guard.py` and tested.
- **Auto-backtest is the feedback loop**: the controller may only *raise* aggressiveness when the nightly backtest/forward-grade report clears defined gates (hit-rate, drawdown of the shadow track); any degradation auto-steps back to `conservative`. Every directive is written to the JSONL audit log with its justification.
- Scheduling via **APScheduler** (in-process, session-aware cadences); tasks are the fixed templates in `tasks.py` — the controller picks *which and when*, never *what code runs*.

### 1.3 Backtest engine

- Port/extend `Trading_agent/backtest/replay.py` (forward-grading of emitted opportunities: did price hit SL or TP first, N-day horizon).
- Add **vectorbt** for parameter sweeps (vectorized: sweep ATR multipliers, score thresholds across stored history) — vectorbt for research sweeps, the replay engine for honest event-ordered grading ([2026 framework comparison](https://hasanjaved.me/blog/best-python-backtesting-libraries-2026/), [vectorbt](https://vectorbt.dev/)).
- Nightly auto-run; report persisted to SQLite + JSONL; consumed by the autonomy controller.

---

## 2. Contracts (contract-first — freeze before parallel work)

One authoritative artifact: **`news_agent/contracts/schemas.py`** (frozen dataclasses + JSON Schema export via a `contracts export` CLI). Provider (engine) and consumers (Qt UI, Trading_agent, backtester, autonomy controller) all validate against it. Change protocol per `ecc-contract-first`: change the schema first, regenerate, then implement.

| Contract | Producer → Consumer | Key fields |
|---|---|---|
| `NewsItem` v2 | ingestion → analysis/UI | M0 fields + `sentiment`, `direction`, `tickers[]` (validated), `asset_class` |
| `Opportunity` | signal engine → UI/notifier/backtester | `id`, `asset` (`equity\|etf\|fx\|option`), `direction` (`long\|short`), `entry_ref`, `stop`, `target`, `atr`, `score`, `thesis`, `news_ids[]`, `firewall` verdict, `preset` |
| `MacroEvent` | calendar/geo pass → monitor/UI | `when`, `country`, `event`, `importance`, `consensus`, `previous`, `actual`, `scheduled\|surprise` |
| `Directive` | autonomy → engine/scheduler | as §1.2; every directive carries `reason` + `evidence_refs[]` |
| `BacktestReport` | backtester → autonomy/UI | `period`, `n_ideas`, `hit_rate`, `avg_rr`, `max_dd`, per-preset breakdown |
| `ApiState` | engine → Qt UI (poll snapshot) | single serializable dict mirroring `Trading_agent ui/engine.api_state()` |
| `news_YYYY-MM-DD.json` | export → legacy Trading_agent | **unchanged** (existing contract, keep green) |

Nullability, enums, and error shapes explicit in the schema module; UI fixtures generated from it; provider responses runtime-validated at serialization boundaries (tests assert both sides against the same artifact).

---

## 3. Week-by-week plan

Every task lands **TDD-style** (failing test → implement → green; target ≥80% coverage on new modules per `ecc-tdd-workflow`), and each milestone closes with an `ecc-verification-loop` gate: full pytest run, one real end-to-end run with live keys, adversarial review of `[FABLE]` modules, contract validation on both sides.

### Week 0 (weekend 08-30/31, before 09-01) — environment & data foundation  *(added 2026-08-29 after build review)*

Prerequisites the M1 workstreams hard-depend on. The 2026-08-29 build review found these missing; without them Week 1 stalls on day one.

- **W0.1 Dedicated virtualenv** `[OPUS]` — the new package currently borrows `news-agent/.venv` (M0 deps only: feedparser/httpx/rapidfuzz/pytest). Create `D:\Quant\News_agent\.venv` and pin M0 + new deps in `requirements.txt`: `apscheduler`, `vectorbt`, `pandas`, `numpy`, `pyyaml`, `PySide6`, `qasync`, `plyer` (Windows toast), `yfinance`, `alpaca-py`. Verify imports + `pytest tests` green in the new env. (Update README setup + `.venv` path in all run commands.)
- **W0.2 Market-data adapter foundation** `[FABLE]` — port `Trading_agent/trading_agent/data/{daily,extended,finnhub}.py` into `news_agent/data/`: daily OHLCV + ATR inputs (yfinance/Alpaca), single-quote lookup (for the B2 ticker-validation gate), FX rates. **Hard dependency of C2 (ATR SL/TP), B2 (ticker validation), D2 (price feed), G (backtest)** — none land without it. Tests use recorded fixtures (no live network in CI).
- **W0.3 Contract module (freeze first)** `[OPUS]` — create `news_agent/contracts/schemas.py` with the six frozen dataclasses from §2 + a `contracts export` CLI (JSON Schema). **Freeze `NewsItem v2` + `Opportunity` field lists here, before A/B/C branch** (contract-first — moved earlier from the W1 gate). Round-trip + JSON-Schema tests; UI/consumer fixtures generated from it.

**Gate W0:** new venv green; `data/` returns bars+quotes for a known symbol from a fixture; `NewsItem v2` + `Opportunity` schemas frozen and importable. Only then does Week 1 branch into parallel A/B/C.

### Week 1 (09-01 → 09-05) — M1: news → directional ideas, multi-LLM registry

**Workstream A — Model registry** `[OPUS]`
- A1. Extract `providers.py` → `llm/` package; add `registry.py` with per-role `ModelSpec`, `models.yaml` loader, env-var key plumbing, fallback chains. Tests: role resolution, fallback on 429/timeout, fail-open.
- A2. `ledger.py` cost/token ledger + `llm_calls` SQLite table + `cli llm-stats`. Tests: cost math, aggregation.

**Workstream B — Analysis schema extension** `[OPUS]`
- B1. Extend rank prompt/schema: per story emit `sentiment`, `direction`, extracted `tickers[]`, `asset_class`, one-line thesis (relaxes "never invent tickers" — the goal-5 unlock).
- B2. **Ticker validation gate**: every extracted symbol verified against a real quote (Finnhub/Alpaca lookup, cached) before entering the pipeline — hallucinated-ticker firewall. Tests: fixture symbols, cache, unknown-symbol rejection.

**Workstream C — Signal + SL/TP engine** `[FABLE]`
- C1. `signals/` package: port `contrarian.classify()`/`bias_gate` structure from Trading_agent; add the SHORT path (currently a stub there). Property-based tests on classification invariants.
- C2. **ATR/structure-based SL/TP** replacing fixed-%: ATR(14) from daily bars, preset-scaled multipliers, clamped by firewall ranges; FX generalization (pip-denominated, 24/5 sessions). Golden-file tests against hand-computed cases.
- C3. **Risk firewall port** (`risk/firewall.py`): non-bypassable, pure-deterministic; every `Opportunity` passes through or is vetoed with a recorded reason. Tests: veto matrix, clamp behavior, "no path around it" (grep-level test that nothing constructs an Opportunity without the firewall).
- C4. Options mapping v1 `[FABLE]`: thesis-on-underlying → suggested contract *class* only (direction, expiry bucket, moneyness bucket) — no live chain data yet (needs paid OPRA feed; full chains deferred to Week 4 stretch). Emit as advisory field on `Opportunity`.

**Gate W1:** implementations validate against the **W0-frozen** `NewsItem v2` + `Opportunity` contracts (schemas frozen in Week 0, not here); end-to-end run produces a daily long/short list with ATR SL/TP from real news; all tests green; adversarial review of C1–C3. (C2 and B2 consume the W0.2 `data/` adapter.)

### Week 2 (09-08 → 09-12) — M2: always-on monitor, macro calendar, price feeds

**Workstream D — Continuous monitor** `[FABLE]`
- D1. asyncio-based scheduler service (APScheduler + asyncio): session-aware cadences (premarket/RTH/afterhours/overnight), **news refreshed inside the loop** (the key M2 gap), graceful shutdown, crash-restart persistence (`agent_state.json` → SQLite). Tests: fake clock, cadence transitions, wake-on-event.
- D2. Price context feed: daily + intraday bars via Alpaca/yfinance; overnight coverage via **FX (24/5)** + index proxies; optional Alpaca websocket stream for news ([Alpaca streaming docs](https://docs.alpaca.markets/us/docs/websocket-streaming), [real-time news stream](https://docs.alpaca.markets/us/docs/streaming-real-time-news)) behind a feature flag. Tests: reconnect/backoff logic with a fake ws server `[FABLE]` for the reconnect state machine.
- D3. Co-trigger logic: price move + related news within window ⇒ re-rank/alert. Tests: windowing, dedupe of repeated alerts.

**Workstream E — Macro & geopolitics** `[OPUS]`
- E1. Economic calendar adapter: Finnhub economic calendar first (existing key), FMP as alternate ([Finnhub calendar API](https://finnhub.io/docs/api/economic-calendar), [FMP economics calendar](https://site.financialmodelingprep.com/developer/docs/stable/economics-calendar)); normalize to `MacroEvent` (consensus/previous/actual, scheduled-vs-surprise flag). OpenBB stays optional/separate-process.
- E2. FOMC/NFP/CPI awareness in the scheduler: blackout/high-alert windows around scheduled events; surprise detection when `actual` deviates from `consensus`.
- E3. Geopolitics LLM pass (role `macro`) over World-section news → structured `MacroEvent(surprise)` records. Tests: schema validation, fail-open.

**Workstream F — Storage & notification** `[OPUS]`
- F1. SQLite taxonomy extension: `opportunities`, `macro_events`, `watchlist_history`, `directives`, `backtest_reports`, `llm_calls`. Migration script + tests.
- F2. Desktop notification sink (Windows toast via `winrt`/`plyer`) + alert throttling. Keep emitting `news_YYYY-MM-DD.json`.

**Gate W2:** headless agent runs ≥24h through a full session cycle (incl. overnight FX) without manual intervention; macro calendar events visible in DB; alerts fire; verification loop + review of D1/D2.

### Week 3 (09-15 → 09-19) — M3: autonomy layer, auto-backtests, discovery

**Workstream G — Backtest engine** `[FABLE]`
- G1. Port + generalize `backtest/replay.py`: event-ordered forward-grading of stored `Opportunity` records (SL-or-TP-first with intrabar tie rules stated explicitly), long+short, FX. Golden tests with synthetic price paths.
- G2. vectorbt parameter-sweep harness: sweep ATR multipliers / thresholds / presets over stored history; produce `BacktestReport`. Determinism test (same input ⇒ same report).
- G3. Nightly auto-backtest task + report persistence.

**Workstream H — Autonomy controller** `[FABLE]`
- H1. `guard.py` hard-bounds module first (TDD: tests define what can never change) — firewall limits, alerts-only, max task frequency, allowed directive vocabulary.
- H2. `controller.py` decision loop: inputs = last `BacktestReport`, hit-rates, macro calendar, watchlist heat, LLM `focus` proposal; output = validated `Directive`s. LLM proposes JSON; deterministic validator clamps/rejects; every directive audited with reason.
- H3. Aggressiveness presets + auto-step-down rule (any gate failure ⇒ conservative). Tests: promotion requires N consecutive passing reports; demotion is immediate; presets never exceed guard bounds.
- H4. Task self-deployment: controller schedules from `tasks.py` templates via APScheduler (e.g., "extra scan 13:55 before FOMC", "backtest after close", "graph refresh for hot sector"). Tests: schedule dedupe, max-frequency guard.

**Workstream I — Discovery & watchlist** `[OPUS]`
- I1. Persistent watchlist with per-asset lifecycle (WATCH → FLAGGED → MONITORING → dropped), qlib `filter.py`-style time-varying semantics, full add/remove history.
- I2. News-driven asset discovery: validated extracted tickers (B2) + heat expansion promote candidates into WATCH; controller's `focus_tickers` directive consumes this.
- I3. Source self-discovery v1: periodic web-search pass proposes candidate outlets (gnews search primitive + OpenBB registry pattern); new sources land in a *pending* state — auto-enabled only after a quality probation window (fetch success rate, dedupe overlap).

**Gate W3:** run the full loop for 2 days: agent schedules its own tasks, produces a nightly backtest, and (with seeded history) demonstrably changes aggressiveness in both directions with audited reasons; adversarial review of G1/H1–H3 (this is the highest-risk week).

### Week 4 (09-22 → 09-26) — M4: Qt desktop app, packaging, hardening

**Workstream J — PySide6 shell**
- J1. `[FABLE]` Engine↔UI bridge: monitor engine in background thread/loop, UI polls the frozen `ApiState` snapshot. Use **qasync** (or QtAsyncio) to host the asyncio engine loop alongside Qt's ([qasync](https://github.com/CabbageDevelopment/qasync), [QtAsyncio docs](https://doc.qt.io/qtforpython-6/PySide6/QtAsyncio/index.html)); all cross-thread traffic via signals carrying immutable snapshots. Headless-first: `ApiState` produced and tested with zero Qt imports.
- J2. `[OPUS]` Views: Opportunity cards (direction/SL/TP/thesis/firewall verdict), watchlist table with lifecycle badges, macro timeline, monitor/status pane, news feed.
- J3. `[OPUS]` Control panels: source manager (add/remove/probation), **model registry panel** (per-role model + key entry, connectivity test button, cost ledger view), **autonomy panel** (current preset, recent directives with reasons, manual override to conservative, kill-switch pausing all scheduled tasks).
- J4. `[OPUS]` Backtest view: latest `BacktestReport`, per-preset stats, equity-curve sparkline.

**Workstream K — Shadow paper track (optional but planned)** `[OPUS]`
- K1. Alpaca **paper** bracket submission for accepted opportunities behind an explicit opt-in flag; feeds the forward-grade report. Never touches live endpoints (test asserts the base URL).

**Workstream L — Hardening & release**
- L1. `[FABLE]` Failure-mode pass: kill network mid-cycle, poison feeds, malformed LLM JSON, clock jumps, DB lock contention — agent must degrade and recover (silent-failure-hunter review).
- L2. `[OPUS]` Security review (keys never logged, SSRF guard on all new fetch paths, prompt-injection: news text treated as data in all prompts).
- L3. `[OPUS]` Packaging: `start.bat` / optional PyInstaller build, README + operator runbook (how to add a model, read the audit log, interpret directives).
- L4. Full verification loop: entire test suite, 3-day continuous soak run, contract validation both sides, coverage report.

**Gate W4 / Definition of Done:**
1. One command starts the Qt app; engine runs continuously; goals 1–7 of WORKSPACE_INSPECTION demonstrable.
2. Multi-LLM: switching any role's model/key via UI or `models.yaml` takes effect without code changes; cost ledger populated.
3. Autonomy: agent self-schedules tasks, shifts focus, adjusts aggressiveness only via backtest-gated, audited directives; guard bounds proven by tests.
4. All tests green, ≥80% coverage on new code, zero paths to live trading (asserted by test).

---

## 4. Buffer & explicit deferrals

- **Buffer:** 09-27/28 + any slack absorbs slippage; if Week 3 slips, J4/K1 are the first cuts.
- **Deferred beyond the month:** live options chains + greeks (needs paid OPRA data — revisit with [Alpaca options data](https://docs.alpaca.markets/us/docs/real-time-option-data) subscription), true tick-level streaming strategies, non-English sources, mobile/remote notifications, OpenBB MCP integration.

## 5. Key risks (delta to WORKSPACE_INSPECTION §5)

| Risk | Mitigation in this plan |
|---|---|
| Autonomy layer self-amplifies a bad strategy | Directives are bounded data; promotion gated on backtests; instant demotion; guard.py bounds untouchable; kill-switch in UI; everything audited |
| LLM cost blow-up with autonomy scheduling extra tasks | Task max-frequency guard + per-day LLM budget in ledger (controller halts non-essential LLM roles when budget hit) |
| Backtest overfitting → false confidence | Replay engine is event-ordered and pessimistic (tie ⇒ SL first); sweeps report out-of-sample split; forward paper track is the final arbiter |
| Qt/asyncio deadlocks | Headless-first ApiState, immutable snapshots over signals, qasync single-loop design, soak test in L4 |
| Prompt injection via news content | News text quoted as data in prompts; strict-JSON outputs validated; no tool-use given to analysis roles |

## 6. Working agreements

- Skills in force: `ecc-tdd-workflow` (tests first), `ecc-contract-first` (schema before parallel work), `ecc-verification-loop` (every gate), `ecc-python-patterns`/`ecc-python-testing`.
- Each `[FABLE]` module gets: design note in docstring, property/golden tests, adversarial multi-agent review before its gate.
- Daily: run `pytest` + one real pipeline run; append notable decisions to this file's changelog.

---

## 7. Phase 2 — Market-data provenance restructure (2026-09-02 →)

Authoritative spec: [RESTRUCTURE_MARKET_DATA.md](RESTRUCTURE_MARKET_DATA.md)
(29 confirmed defects D1–D29, hazards H1–H12, refuted claims §9.3 — do not
relitigate those). One design change transfers from the Webull inspection:
**data quality as three independent axes** (kind / staleness / coverage) on a
new frozen `Quote` contract. Everything else Webull-shaped was rejected with
evidence.

**Window:** Tue 09-02 → Wed 09-09, buffer to Fri 09-12. Steps run strictly in
order; each ends with a green suite. Steps 8/9 and the Trading_agent repoint are
separate commits/PRs, never mixed into steps 0–7.

**Decisions adopted** (from §10 of the spec, all recommended defaults):
`validate_symbol` stays `bool` (Q1); staleness is **labelled, never gated** in
this phase (Q2); Trading_agent repoint = option (a), separate commit (Q3);
`ApiState` move deferred to its own PR (Q4); keep `CNH`, fix docstring (Q5);
`MAX_STALE_DAYS=4` warning-only (Q6); minimum-viable FX-pair narrowing, majors
only (Q7); **step 0 blocks everything** (Q8).

### Required skill invocations — BLOCKING

> **Suspension rule:** any session that has read the user's Phase-2 prompt and/or
> this plan / RESTRUCTURE_MARKET_DATA.md but has **not yet invoked the required
> skills for the step it is about to execute must SUSPEND** — do no production or
> test edits, state which skills are missing, and invoke them (or wait for the
> user to invoke them) before proceeding. Reading the documents is not a licence
> to start; the skill invocation is.

Baseline for **every** Phase-2 step (invoke before the first edit of the session):
`ecc-tdd-workflow` (failing test → implement → green), `ecc-python-patterns`,
`ecc-python-testing`. Then per step:

| Step(s) | Additional required skills | Why |
|---|---|---|
| P2-0 | `ecc-ai-regression-testing` | hermetic-suite design, sandbox-mode testing, AI-blind-spot regression patterns |
| P2-1, P2-4, P2-4c, P2-4d | `ecc-contract-first` | schema-first change protocol: change `contracts/schemas.py`, regenerate JSON Schemas, then implement |
| P2-2, P2-3, P2-5, P2-5b | *(baseline only — Fable-tier code)* | correctness lives in the tests; TDD baseline covers it |
| P2-R1 + every gate (P2-A/B/C) | `ecc-verification-loop`, `ecc-coding-standards` | gate closure = full verification pass + standards review of the diff |
| P2-8, P2-9, P2-X (separate PRs/commits) | `ecc-contract-first`, `ecc-git-workflow` | boundary changes shipped as isolated, reviewable commits |

Subagents (python-reviewer, silent-failure-hunter, tdd-guide) do **not** inherit
skills — pass the relevant skill's conventions into the agent prompt (per the
global CLAUDE.md rule).

### Task table

| Step | Task (defects closed) | Model/effort | Status |
|---|---|---|---|
| **P2-0** | Hermetic test suite: env snapshot/restore autouse fixture, no-outbound-sockets meta-test, `tests/factories.py` extraction, wiring + `run_backtest` tests (D8, D9, D22, D23, D24) — **tests/ only, blocks all later steps** | `[OPUS/med]` | **done ✅** |
| **P2-1** | `Quote` contract + `DATA_LEVELS`/`QUOTE_STATUS` vocabularies; exporter fixes: null-aware enums, PEP-604 unions (D20, D21); regenerate schemas | `[OPUS/med]` | **done ✅** |
| **P2-2** | Producers return `Quote` with status causes + three axes populated; `get_quote`/`get_fx_rate` keep float shims (D2, D3) | `[FABLE/med]` | **done ✅** (pulled forward w/ P2-1 for TDD) |
| **P2-3** | Definitive-only symbol cache + TTL + `save_key` cache clear (D1); price-stage `_bump` (D2); snapshot budget + `wait_for` tick bound (D16); per-symbol timestamps + snapshot-valued baseline (D28) | `[FABLE/high]` | **done ✅** (`a1c7ad5` RED, `a19d5f0` GREEN; evidence: docs/testing/p2-3.tdd.md) |
| **P2-4** | Persist provenance on `Opportunity` (defaulted fields + idempotent ALTER), `created_at` surfaced, `FIREWALL_VERDICTS` + `firewall_codes`, `levels_source` stored **and rendered** (D5, D10, D18, D25) | `[FABLE/high]` | **done ✅** (`2f04569` RED, `be1a0fd` GREEN; evidence: docs/testing/p2-4.tdd.md) |
| **P2-4b** | `news_enrichment` table + save/lookup, wired from signals run + monitor (D11) | `[OPUS/med]` | **done ✅** |
| **P2-4c** | `weight_source`/`evidence_weight` on `NewsItem`; engine uses LLM weights only; fix zero-score inversion (D17) | `[FABLE/high]` | **done ✅** (`6fde560` RED, `e8ab020` GREEN; evidence: docs/testing/p2-4c.tdd.md) |
| **P2-4d** | `ApiState.section_errors` + UI badge — broken store ≠ quiet market (D19) | `[OPUS/med]` | **done ✅** |
| **P2-5** | Replay grades in the **frame's own calendar** — kills the FX look-ahead that flatters autonomy promotion (D4); sweep key alignment as free cleanup | `[FABLE/high]` | pending |
| **P2-5b** | `sessions.session_instance` ET-anchored baseline key, fail-open to previous key (D13) — **test in EST** | `[FABLE/med]` | pending |
| **P2-5c** | Co-trigger age recomputed from `published` at check time; undated items skipped by default (D14) — **must land before P2-5e** (H12) | `[OPUS/med]` | pending |
| **P2-5d** | FX-pair sanity (reject self-pairs, majors allowlist), no-price streak escalation, implausible-move ceilings (D26, D27) | `[OPUS/low]` | pending |
| **P2-5e** | Persist co-trigger news cache across restarts; rehydrated ages derived from `published`, never stored (D15) | `[OPUS/med]` | pending |
| **P2-6** | `.env` BOM (`utf-8-sig`), CRLF preservation, document market-data vars in `.env.example` (D6) | `[OPUS/low]` | pending |
| **P2-7** | Backtest date window computed in Python, ISO-vs-ISO comparison (D7) | `[OPUS/low]` | pending |
| **P2-R1** | Adversarial review gate: 2-agent review of P2-2/3/4/4c/5/5b, findings fixed + regression-tested | `[OPUS/high]` | pending |
| **P2-8** | *(separate PR)* Move `ApiState` out of `contracts/` (O2) | `[OPUS/low]` | pending |
| **P2-9** | *(separate PR)* Single definition of the legacy wire contract (D29) | `[OPUS/low]` | pending |
| **P2-X** | *(separate commit, other repo)* Repoint `Trading_agent/config.py:112` to `News_agent/output` + `news_export_found` flag on `PremarketReport` (H4/Q3 — currently generating wrong trade ideas) | `[OPUS/low]` | pending |

### Gates

- **Gate P2-A** (after P2-0): full suite green with **zero outbound sockets**; env
  restored between tests; collection survives a file rename. This is the baseline
  every later "suite green" claim depends on (H11).
- **Gate P2-B** (after P2-4d): schemas regenerated twice, `required` unchanged on
  `Opportunity`; a pre-migration 15-column row still deserializes; new fields
  round-trip through SQLite.
- **Gate P2-C** (after P2-7 + P2-R1): full suite green; the D4 tz test proves an
  FX idea created 22:00 ET cannot enter a bar that opened 19:00 ET; one live
  monitor tick with real keys (VPN off) shows the new `prices` degradation stage
  and per-symbol timestamps; adversarial-review findings all closed.

Test-first throughout: every defect row in §7/§7.1 of the spec must **fail before**
its step and **pass after**. Hazards H1 (no baseline shape change without a
schema marker), H8 (append defaulted fields only), H9 (don't tighten read-path
invariants) and H12 (5c before 5e) are standing constraints.

### Changelog
- 2026-08-29: initial plan drafted (M0 complete baseline).
- 2026-08-29: **Build review vs on-disk M0.** Verified baseline: 16 modules under `news_agent/`, 52 tests green, flat layout (no `llm/`, `data/`, `signals/`, `contracts/`, `autonomy/`, `backtest/` yet). Findings → plan changes:
  1. New package had **no dedicated venv** (borrows `news-agent/.venv`, M0 deps only) and **none** of the Week 1–4 deps are installed (`apscheduler`, `vectorbt`, `pandas`, `numpy`, `PySide6`, `qasync`, `pyyaml`, `plyer`, `yfinance`, `alpaca-py`). → **W0.1**.
  2. **No market-data adapter** exists, but ATR SL/TP (C2), ticker validation (B2), price feed (D2) and backtest (G) all depend on one. → **W0.2** (port Trading_agent `data/`).
  3. **Contract-first:** contracts were slated to freeze at the W1 gate, after A/B/C already write to them. → moved to **W0.3** (freeze before parallel work); W1 gate now only *validates* against them.
  Net: added **Week 0** (environment + data foundation + contract freeze) as the Week-1 prerequisite; M0 code itself unchanged and still green.
- 2026-08-29: **Week 0 + W1-A/W1-B landed.** W0.1 dedicated `.venv` + pinned deps; W0.3 frozen contracts (`contracts/schemas.py`, JSON-Schema export); W0.2 market-data adapter (`data/`: daily bars + Wilder ATR, quotes + cached symbol validation, FX) by Claude Fable 5; W1-A multi-LLM per-role registry (`llm/`: registry, ledger, providers, `models.yaml`) + `llm-stats`; W1-B analysis enrichment (`analyze.py`) + ticker-validation gate. Repo initialized (branch `master`): `1a8a3a5` baseline, `50d48f3` W1-B.
- 2026-08-29: **W1-C → M4 landed (ahead of schedule).** Claude Fable 5 delivered the full remaining roadmap in one pass; Opus reviewed and committed it per-milestone:
  - `49b31f4` **W1-C** — `signals/` (engine, ATR sltp, options, run) + `risk/firewall.py` (sole non-bypassable Opportunity factory, hard bounds, evidence-required veto, no live-trade path — verified by read + `test_only_paper_endpoint_exists_in_module`).
  - `903c3f6` **M2** — `monitor/` (asyncio session-aware loop, in-loop news refresh, co-trigger, backoff) + `macro/` (calendar, geo, blackout windows) + storage taxonomy + toast notifications.
  - `5ec007c` **M3** — `backtest/` (event-ordered replay + vectorbt-optional sweep) + `autonomy/` (guard hard-bounds, backtest-gated bounded-dial controller, self-scheduling) + `watchlist.py`.
  - `1d8422a` **M4** — `ui/` (PySide6 over frozen ApiState via qasync; headless-first, `state.py` 100%) + `paper/` (paper-only bracket, endpoint asserted) + CLI subcommands + `start.bat`.
  **342 tests green**, 70% coverage (safety modules 95–100%; GUI 0% by design). `vectorbt` left optional (heavy numba dep; `sweep.py` degrades gracefully). Remaining before Definition-of-Done: an actual **Qt smoke-launch** (UI never run) and any live end-to-end run with real keys.
- 2026-09-02: **Phase 1 closed.** Live-verified W1-C signals (NVDA long / INTC short vetoed at the 0.45 floor / USDJPY FX), monitor ticks with graceful degradation, offscreen Qt self-test (8 tabs rendered, 9 controls enumerated), Sources tab added after the interface-completeness check. 342 tests green. Residuals: L1 chaos pass and 3-day soak not run (soak blocked by VPN fake-IP DNS), PyInstaller optional.
- 2026-09-02: **v2 — Phase 2 added.** [RESTRUCTURE_MARKET_DATA.md](RESTRUCTURE_MARKET_DATA.md) (Webull-binary inspection + 2-pass adversarial adjudication: 29 confirmed defects, 21 refuted claims) adopted as the active workstream (§7). Model/effort policy regularised into the §0 category table (`[MODEL/effort]` tags); all §10 recommended defaults adopted, step 0 blocking. Companion plain-English tracker created: [DEVELOPMENT_PLAN_SIMPLE.md](DEVELOPMENT_PLAN_SIMPLE.md).
- 2026-09-02: **Skill-gating added to §7.** Required ecc-skill invocations mapped per Phase-2 step, with a blocking suspension rule: a session that has read the prompts/plan but not invoked the required skills for its step must suspend and invoke them before any edit.
- 2026-09-02: **P2-0 landed — suite is now hermetic (Gate P2-A closed).** `[OPUS]`, skills `ecc-ai-regression-testing` + TDD/python baselines. Changes (tests/ + root `conftest.py` only, zero production edits):
  - **D8** no-outbound-sockets: autouse `_hermetic` fixture in `conftest.py` blocks `httpx.get`/`post`/`request` (a test needing a response monkeypatches its own fake); `test_conftest_hygiene.py::test_no_outbound_sockets` asserts the block. Fixed the one real leak — `test_signals_run.py` now drives the offline ticker gate with `validate_fn=lambda t: False` instead of the network-hitting default.
  - **D9** env-leak: same fixture no-ops `_load_dotenv` in all four importing modules, `delenv`s the four market-data creds, clears the symbol cache on both sides of the yield, and restores `os.environ` wholesale after every test; a session-scoped `_env_leak_guard` fails the run if a watched credential's presence changed start→end. `test_env_leak_injected`/`test_env_is_restored_between_tests` prove per-test restoration.
  - **D24** collection fragility: shared builders (`make_opp`, `make_item`, `report`, `bars`, `opp`, `CREATED`, `make_rss`) extracted to `tests/factories.py` + `tests/__init__.py`; all 11 sibling `from tests.test_*` / `import conftest` sites repointed; `test_no_sibling_test_imports` meta-test forbids the pattern (assembled needles so it doesn't match itself).
  - **D22/D23** wiring pinned: `test_wiring.py` proves engine/feed/`run_backtest` default (no-kwarg) paths bind the real `data.*` adapters; `test_replay_run.py` proves FX `=X` routing, per-symbol bars caching, `BacktestReport` shape, and no-data tolerance — all offline.
  - **351 passed** (was 342; +9), 9.8s, zero outbound sockets. Gate P2-A green: suite hermetic, env restored between tests, collection survives a test-file rename. Unblocks P2-1.
- 2026-09-02: **P2-1 + P2-2 landed (producers pulled forward for TDD).** Skills `ecc-contract-first` + `ecc-tdd-workflow` + python baselines. Two commits:
  - **P2-1** `[OPUS]` (`contracts/schemas.py` only): `Quote` frozen dataclass — three independent provenance axes (`level`=kind, `delay_minutes`+`as_of`=staleness, `source`=coverage); `price` present iff `status=="ok"`; `.definitive` (only `ok`/`not_found` may be cached — D1 groundwork); `.age_seconds()` measures `as_of` vs `observed_at`, never the local clock. `DATA_LEVELS`/`QUOTE_STATUS` vocabularies + `_ENUM_FIELDS` wiring + `_REGISTRY`. Exporter: **D20** nullable enum fields export `None` among allowed values; **D21** PEP-604 `X | None` handled (not just `typing.Optional`) with a `log.warning` replacing the silent `{}`.
  - **P2-2** `[FABLE-tier]` (`data/quotes.py`, `data/fx.py`, `data/__init__.py`): `_finnhub_quote`/`_alpaca_quote` now return `Quote` with the cause of every miss (`no_provider`/`provider_error`/`not_found`/`ok`) and all three axes populated (`tick`/`close`, `delay_minutes=0` for both providers, `as_of` from Finnhub `t` UNIX→ISO / Alpaca `latestTrade.t`/`dailyBar.t`). `get_quote_result(symbol)` runs Finnhub→Alpaca where a definitive `not_found` outranks a `provider_error`. `fx.get_fx_quote(pair)` carries `df.index[-1]`→`as_of`, `level="close"`, `delay_minutes=None`, warns past `MAX_STALE_DAYS=4`. `get_quote`/`get_fx_rate` are now thin float shims (callers in `feed.py`/`engine.py` unchanged this step). Tests: **D2** cause-distinguishing + rank, **D3** bar-date/staleness.
  - **364 passed** (+13 over P2-0), zero outbound sockets. Next: P2-3 (definitive-only symbol cache + price-stage counter + snapshot budget).
- 2026-09-02: **P2-3 + P2-4 landed** (Claude Fable 5; per-step evidence reports committed separately — `a19d5f0` D1/D2/D16/D28 definitive-only symbol memo + prices degradation stage + snapshot budget + per-symbol provenance; `be1a0fd` D5/D10/D18/D25 provenance persisted on `Opportunity` via defaulted fields + idempotent ALTER, `created_at` surfaced, `firewall_codes`, `levels_source` stored **and** rendered). Verified green on entry to this session: **391 passed**.
- 2026-09-02: **P2-4b landed (D11).** `[OPUS]` verification-loop + TDD. New `news_enrichment` table (keyed by `content_hash`, `idx_enrich_url`); `RecordStore.save_news_items(items)` upserts per-story LLM enrichment; `news_items_by_url(urls)` LEFT-JOINs the base `news_items` row and rehydrates through the frozen `NewsItem` (re-validating the enum vocabulary), failing open to `[]` + warning on a bad row rather than raising into `ui/state.py`. Wired from `signals/run.py` (short-lived store next to the artifact write, fail-open) and `monitor/service.py` (its own `"enrichment"` degradation domain). Tests: `test_news_items_round_trip`, `test_news_items_by_url_bad_vocab_fails_open`, empty/unknown-url guard. **394 passed** (+3), zero outbound sockets; changes additive (4 files, +140 lines). Next: P2-4c (weight_source/evidence_weight on NewsItem — `ecc-contract-first`).
- 2026-09-02: **P2-4c landed (D17)** (Claude Fable 5; `6fde560` RED, `e8ab020` fix, `3de6b05` docs): `weight_source`/`evidence_weight` on `NewsItem`; engine weights direction by LLM evidence only (untagged items uniform), fixing the zero-score inversion (`score is not None`, not truthiness). Verified green on entry: **403 passed**.
- 2026-09-02: **P2-4d landed (D19).** `[OPUS]` `ecc-contract-first` (invoked earlier this session for the ApiState schema change) + TDD. Added defaulted `ApiState.section_errors: tuple[str, ...] = ()`; `ui/state._safe` now takes the section name and appends it on failure (fail-open return unchanged), so `build_api_state` reports exactly which panels' reads broke; `main_window` shows a red ⚠ toolbar badge (hidden when clean) naming them — an empty table from a broken store no longer reads as a genuinely quiet market. Tests: `test_section_error_is_reported`, `test_no_section_errors_when_all_read_ok`; offscreen GUI smoke confirms the badge shows/hides. **405 passed** (+2), zero outbound sockets. Closes the P2-4x family; next: P2-5 (replay tz fix, D4 — `[FABLE/high]`).
