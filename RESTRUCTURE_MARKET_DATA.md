# Restructure: market-data provenance contract

**Status:** plan, not yet implemented. **Written:** 2026-09-02. **Target repo:** `D:/Quant/News_agent`.

---

## 1. Purpose & how to use this document

This document is a self-contained handoff. It describes one change: **make market-data quality a first-class contract field** instead of letting every producer return a bare `float | None`. Read sections 2–3 to understand the current path and the verified defects, section 5 for the new contract, then execute section 6 step by step. Every defect is numbered `D1…D29` and referenced from the migration and test plans. **Start at §3.0 (security), then §6 step 0** — the suite is not hermetic today and cannot baseline this change until it is. Nothing here assumes knowledge of a prior conversation.

```bash
# Orient (Git Bash on Windows; the repo is NOT a git repo at the time of writing)
cd /d/Quant/News_agent
ls news_agent/data/            # __init__.py daily.py fx.py quotes.py
sed -n '1,40p' news_agent/contracts/__init__.py   # the change protocol

# Run the suite (30 test modules, pytest configured in pyproject.toml: testpaths=tests, addopts=-q)
.venv/Scripts/python.exe -m pytest

# Run only the modules this change touches
.venv/Scripts/python.exe -m pytest tests/test_data.py tests/test_contracts.py \
    tests/test_monitor_feed.py tests/test_signals_engine.py tests/test_replay.py \
    tests/test_storage_taxonomy.py tests/test_ui_state.py

# Regenerate JSON Schemas (step 2 of the repo's own change protocol)
.venv/Scripts/python.exe -m news_agent.contracts.export            # print
.venv/Scripts/python.exe -m news_agent.contracts.export --out schemas/
```

The repo states its own change protocol in `news_agent/contracts/__init__.py:4-6`:

> Change protocol (ecc-contract-first): change the schema here first, regenerate JSON Schemas (`python -m news_agent.contracts.export`), then implement.

Section 6 follows exactly that order.

---

## 2. Current state: the market-data path

### 2.1 Producers — the entire surface

| Function | File:line | Signature | Returns |
|---|---|---|---|
| `get_quote` | `news_agent/data/quotes.py:90` | `(symbol: str) -> float \| None` | bare float, no source, no timestamp |
| `validate_symbol` | `news_agent/data/quotes.py:106` | `(symbol: str) -> bool` | memoized forever, hits **and** misses |
| `clear_symbol_cache` | `news_agent/data/quotes.py:124` | `() -> None` | **zero production callers** |
| `get_fx_rate` | `news_agent/data/fx.py:31` | `(pair: str) -> float \| None` | last **daily bar close** from a 5d/1d yfinance history |
| `is_fx_pair` | `news_agent/data/fx.py:21` | `(symbol: str) -> bool` | pure structural, 6 letters over a 16-code set |
| `get_daily_bars` | `news_agent/data/daily.py:22` | `(symbol, lookback_days=60) -> DataFrame \| None` | OHLCV, tz-aware index in the **listing exchange's** tz |
| `compute_atr` | `news_agent/data/daily.py:51` | `(bars, period=14) -> float \| None` | bare float |

Package contract, `news_agent/data/__init__.py:12`:

> Every function fails open: `None` (or `False`) on any error, never an exception to the caller.

Two independent data planes exist and are never reconciled:

- **Plane A** (`quotes.py:100-103`): Finnhub `/quote` → Alpaca snapshot fallback. Equity prices.
- **Plane B** (`daily.py`, `fx.py`): yfinance. Daily bars, ATR, **and all FX prices**.

The signal engine takes the *entry price* from Plane A and the *ATR that sizes the stop around it* from Plane B (`news_agent/signals/engine.py:154-163`), with no cross-check.

### 2.2 Consumers

| Consumer | File:line | What it consumes | Provenance retained |
|---|---|---|---|
| `snapshot_prices` | `monitor/feed.py:42-67` | `get_quote`, `get_fx_rate` | stamps one pre-loop `utcnow()` on every symbol (`feed.py:52`) |
| `detect_moves` | `monitor/feed.py:70-86` | `dict[str, float]` baseline | none — bare floats |
| `MonitorService._tick` | `monitor/service.py:264-273` | `snapshot_prices` | `baseline.setdefault(sym, snap.price)` (`service.py:269`) — discards `asset` and `at` |
| `build_opportunities` | `signals/engine.py:124-177` | all four producers | none; `entry` is a bare float |
| `compute_levels` | `signals/sltp.py:58-86` | `entry`, `atr` | records `Levels.source` (`"atr"` \| `"fallback_pct"`) |
| `Firewall.vet` | `risk/firewall.py:79-170` | `Candidate` | **drops `levels_source`** at `firewall.py:163` |
| `analyze_headlines` | `analyze.py:138-144` | `validate_symbol` | `is_fx_pair(t) or quotes.validate_symbol(t)` |
| `run_backtest` | `backtest/replay.py:177-195` | `get_daily_bars` only | grades with an ET date cutoff (`replay.py:91-99`) |
| Qt quote panel | `ui/main_window.py:528-562` | `get_daily_bars` only | labels a **daily close** as "Last"; "As of" is `str(bars.index[-1])[:10]` |
| `ui/chart.py:53-58` | — | `get_daily_bars` columns | second independent binding of the lowercase column contract |
| `backtest/sweep.py:65-66` | — | `opp.entry_ref`, `opp.atr` read back **out of SQLite** | provenance already lost twice |
| `autonomy/controller.py:84-107` | — | `BacktestReport` stats | mutates `service.preset` (`service.py:443`) → changes future ATR multipliers |

`ApiState` (`contracts/schemas.py:185-191`) has **no price, quote, or snapshot field** — the monitor polls quotes every tick and none of it reaches the UI.

### 2.3 Data flow

```mermaid
flowchart TD
    subgraph PlaneA["Plane A — quotes.py (keyed)"]
        FH["Finnhub /quote<br/>quotes.py:43"]
        AL["Alpaca snapshot<br/>quotes.py:65"]
        FH -->|None| AL
    end
    subgraph PlaneB["Plane B — yfinance (unkeyed, no timeout)"]
        FX["get_fx_rate<br/>fx.py:31<br/>DAILY CLOSE"]
        BARS["get_daily_bars<br/>daily.py:22<br/>exchange-local tz"]
        ATR["compute_atr<br/>daily.py:51"]
        BARS --> ATR
    end

    FH --> GQ["get_quote -> float | None<br/>quotes.py:90"]
    AL --> GQ
    GQ --> VS["validate_symbol -> bool<br/>PERMANENT MEMO  quotes.py:117"]
    VS --> AN["analyze_headlines ticker gate<br/>analyze.py:144"]
    AN --> WL["watchlist.py:51"]
    WL --> UNI["_universe<br/>service.py:481"]

    GQ --> SNAP["snapshot_prices<br/>feed.py:42"]
    FX --> SNAP
    UNI --> SNAP
    SNAP --> BASE["baseline: dict[str,float]<br/>service.py:269 — provenance dies here"]
    BASE --> DM["detect_moves<br/>feed.py:70"]
    DM --> CT["CoTrigger.check -> Alert<br/>cotrigger.py:47"]
    CT --> NOTIFY["Notifier.send"]

    GQ --> ENG["build_opportunities<br/>engine.py:154-163"]
    FX --> ENG
    ATR --> ENG
    ENG --> SLTP["compute_levels<br/>sltp.py:58 (Levels.source)"]
    SLTP --> FW["Firewall.vet<br/>firewall.py:163 — DROPS levels_source"]
    FW --> OPP["Opportunity<br/>schemas.py:107 — no as_of, no source"]
    OPP --> DB[("opportunities table<br/>storage.py:68 — 15 fixed columns")]
    DB --> RP["run_backtest<br/>replay.py:177"]
    DB --> SW["sweep.py:65"]
    DB --> UIS["build_api_state -> ApiState<br/>ui/state.py:36"]
    RP --> CTRL["autonomy/controller.py:88"]
    CTRL -->|"mutates preset<br/>service.py:443"| ENG
```

---

## 3. Confirmed defects

**Coverage / provenance — read this before trusting the count.** Inspection surfaced **85** candidate defects. Adjudication ran in two adversarial passes, each pitting a verifier prompted to *refute* the claim against the live code:

| Pass | Scope | Adjudicated | Confirmed | Refuted | Duplicates |
|---|---|---|---|---|---|
| 1 | first 85 in order, **cut short by a cap in the harness** | 10 | **7** (D1–D7) | **3** (§9.3) | 0 |
| 2 | the high- and medium-severity backlog | **58 of 58** | **38** | **18** (§9.3) | 2 |
| — | low-severity tail, never examined | 0 of 17 | — | — | — |

**68 of 85 have now been adjudicated; the 17 low-severity tail was never looked at.** Pass 2 has *run* — an earlier revision of this document said it returned an empty result set and told the reader to treat its 58 items as unadjudicated. **That note is obsolete and has been deleted.** Of pass 2's 38 confirmations, 28 came back with full verification traces and are folded in below as **D8–D29**: four of the 28 restate `D1`, `D2`, `D7` or hazard `H4` and were *not* renumbered, and two share one root cause and were merged. `D1`–`D7` keep their numbers and content. Pass 2 also settled three items that §3.2 had been carrying as unverified: **O1 and O4 are confirmed** (now `D25` and `D26`) and **O5 is refuted** (now in §9.3).

Every defect below survived a verifier explicitly prompted to refute it. The **21** refuted candidates are in §9.3 with their counter-evidence so nobody relitigates them.

### 3.0 Security / credential findings — read first

These are the only findings in this document with a credential dimension. Neither produces a wrong alert; both make the suite untrustworthy as a before/after baseline for this restructure, which is why they are called out ahead of the numbered list rather than buried in it.

| # | Finding | File:line | Why it is urgent |
|---|---|---|---|
| **D8** | The test suite makes a **live, fully credentialed HTTPS request** to `data.alpaca.markets` using the real `.env` keys. Reproduced under an httpx-intercepting plugin: `pytest tests/test_signals_run.py` → `7 passed` plus `GET https://data.alpaca.markets/v2/stocks/NVDA/snapshot`. Blocking the call failed **no** assertion. | `tests/test_signals_run.py:43` (`validate_fn=None` → `analyze.py:137-144` builds the real gate → `quotes.validate_symbol` → `_alpaca_quote`) | The suite is not hermetic, so it cannot baseline this change; it spends the user's rate limit, and on a keyless CI box a materially different branch runs green. |
| **D9** | `config._load_dotenv()` uses `os.environ.setdefault`, which `monkeypatch` cannot undo because it never recorded the change — so real `.env` values leak process-wide for the rest of the session. Verified: `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `ALPACA_API_KEY`, `ALPACA_API_SECRET` first leak at `tests/test_macro.py:24` and are **still set at session end**. | `tests/test_paper.py:19` (`paper_track_enabled()` → unguarded `_load_dotenv`); first leak is alphabetically earlier, at `tests/test_macro.py:24` | Every later module that does not use `tmp_config` runs against real credentials, and `tmp_config` deletes only the four LLM vars — never `FINNHUB_*`/`ALPACA_*`. Renaming or reordering test files during the restructure silently changes which branch executes, with no failure to signal it. |

**Operator note — not a work item, and not our code.** Webull Desktop writes a live bearer-equivalent refresh credential **unredacted in the URL query string** of a logged `POST …/login/refreshToken` into `%APPDATA%/Webull Desktop/…/log/` (plaintext, ~7-day retention). No value is reproduced here. Deleting that log directory and re-authenticating in Webull rotates it — a user action on a third-party closed-source binary. The in-scope analogue was checked and does **not** hold: `quotes.py:53` does pass the Finnhub token as a query param, but neither failure branch logs the URL (symbol + status code only), Alpaca uses headers, and `net.py`'s URL logging covers only article fetches, which carry no credentials.

### D1 — `validate_symbol` permanently memoizes transient failures
**File:** `news_agent/data/quotes.py:117-121` · **Severity: high**

`_symbol_cache` (`quotes.py:30`) stores a bare `bool` with no TTL and no hit/miss distinction. `clear_symbol_cache` (`quotes.py:124`) has **zero production callers** — grep finds it only in `tests/test_data.py:32,34`.

Failure scenario: the monitor is a long-lived process (`service.py:172` `run()`, re-entering `analyze_headlines` every `news_refresh_minutes=30`). One network blip, provider 5xx, or HTTP 429 during any single refresh makes `get_quote("NVDA")` return `None` → `validate_symbol` caches `False` **for the life of the process**. `analyze._gate_tickers` then strips NVDA from every subsequent `NewsItem`, so it never reaches `watchlist.py:51`, never enters `_universe` (`service.py:484`), never gets a price snapshot, and can never fire a co-trigger alert. `tests/test_data.py:247` already proves a 429 returns `None` fail-open, indistinguishable at `quotes.py:119` from a genuinely nonexistent ticker.

Scope corrections carried from verification: FX pairs are immune (`analyze.py:144` short-circuits on `is_fx_pair`); the one-shot CLI path is immune (cache dies with the process). The damage is confined to the long-lived monitor/UI mode — the product's primary mode. **Partial** poisoning is entirely silent: `analyze.py:186` only warns when `tickers_kept == 0` for the whole cycle.

Compounding: `ui/app.py:172` sets `os.environ[env_var]` directly, which *does* take effect for `_env` (because `config.py:37` uses `setdefault`), so `get_quote` recovers after a mid-session key paste — but nothing clears the poisoned memo.

### D2 — `get_quote` collapses "no key", "unknown symbol", and "provider errored" into one `None`, and the price stage has no degradation counter
**Files:** `news_agent/data/quotes.py:100-103`, `news_agent/monitor/service.py:268` · **Severity: high**

There are eight `return None` sites in `quotes.py` (lines 50, 57, 59, 62, 71, 79, 84, 87). All collapse to one sentinel before any caller sees them.

`MonitorService` has a per-stage degradation escalator, `_bump` (`service.py:299`), whose docstring says *a permanently dead feed must not look like a quiet market*. It is wired into seven stages: news (242, 249), calendar (226, 253), autonomy (262), watchlist (369, 372), persist (383, 386), geo (402, 405), focus (434). **The price-snapshot stage at `service.py:268` is the one stage with no `_bump` call.**

Failure scenario: keys are revoked or absent. `get_quote` returns `None` for every equity, `snapshot_prices` drops each at `log.debug` (`feed.py:62-64`), `snaps` is empty, `detect_moves` returns `[]`, and the monitor logs nothing above DEBUG. The UI shows a healthy service. An alerts-only product stops alerting on price indefinitely.

Verified narrowing: during overnight/weekend sessions `_universe` adds `OVERNIGHT_FX` (`service.py:485-486`) which resolves through unkeyed yfinance, so the snapshot is partially populated then. During regular hours the watchlist is all equities and the dict is genuinely empty.

D2 is the *cause* of D1's worst behaviour: `get_quote` cannot tell `validate_symbol` "this was transient, do not cache" versus "this symbol is fake, caching is correct".

### D3 — `get_fx_rate` discards the bar date, so a frozen series is indistinguishable from a live one
**File:** `news_agent/data/fx.py:49` · **Severity: medium**

`fx.py:45` fetches `period="5d", interval="1d"`; `fx.py:49` takes `df["Close"].iloc[-1]` and never reads `df.index[-1]`. The only guard is `df.empty` (`fx.py:46`), which catches total absence, not an old last bar.

Two claims were **corrected during verification and must not be restated**:
- Yahoo emits an in-progress bar for the current day, so during the 24/5 session `iloc[-1]` is a live partial bar, *not* a stale close. The staleness window is Fri ~22:00 UTC → Sun ~21:00 UTC.
- The weekend alert path is provably inert: `service.py:265-270` re-keys and seeds the baseline from the *same* frozen value, so `pct_change` is exactly `0.0`, and `cotrigger.py:64-66` requires sub-90-minute same-symbol news anyway. **Staleness in this system produces silence, never a false alert.**

What survives: if a pair's series freezes mid-week (feed outage, pegged/thin pair, market holiday), `get_fx_rate` returns a bar up to ~5 days old with full confidence. Because the monitor compares it against a baseline drawn from the same function, a genuinely moving pair whose feed has died looks perfectly calm — a false negative, and the opposite of the fail-open-and-log posture the rest of `data/` maintains. Secondary: an FX `Opportunity` built in the weekend window takes `entry_ref` from Friday's close (`engine.py:155`) and is later graded forward from post-gap bars.

The codebase already knows bar dates matter where it bothers to look: `ui/main_window.py:562` renders `str(bars.index[-1])[:10]` as an "As of" label — and truncates the timezone doing it.

### D4 — Replay grades FX with an ET date cutoff against London-dated bars → look-ahead
**File:** `news_agent/backtest/replay.py:99` · **Severity: high**

yfinance labels each daily bar with midnight in the **listing exchange's** timezone (`.venv/Lib/site-packages/yfinance/scrapers/history.py:497`). Verified live: `AAPL`/`SPY` → `America/New_York`; `EURUSD=X`/`USDJPY=X` → `Europe/London`. `get_daily_bars` passes the index through verbatim (`daily.py:41-45`) and its docstring promises only "an ascending DatetimeIndex" (`daily.py:26-27`). A grep for `tz_convert|tz_localize|index.date` across `news_agent/` finds only the buggy lines themselves.

`grade_levels` converts `created_at` to ET (`replay.py:91-98`, with a comment explicitly reasoning about "exchange (ET) trading days") and filters `bars[bars.index.date > created_date]`. Correct for equities. `run_backtest` then applies the identical function to FX frames fetched as `f"{opp.symbol}=X"` (`replay.py:188-191`), whose labels are **London** dates.

Reproduced with real bars:

| Idea created (ET) | Bar selected | That bar actually opens | Look-ahead? |
|---|---|---|---|
| 2026-09-01 10:00 | 2026-09-02 | 2026-09-01 19:00 ET | no |
| 2026-09-01 22:00 | 2026-09-02 | 2026-09-01 19:00 ET | **yes** |

London midnight is 19:00 ET, so any FX idea created between 19:00 and 23:59 ET enters a bar that opened up to five hours *before the idea existed*. `_walk_exit` (`replay.py:58-71`) then scans that bar's high/low — hours of pre-signal tape that can register a phantom stop or target. The window shifts to 18:00 or 20:00 ET during the ~3-week ET/London DST desync in late March and late October.

The bias is **optimistic**, not random: the news that generated the idea landed after the bar opened, so the entry is systematically favourable. `build_report`'s `hit_rate`/`avg_rr` feed `guard.report_passes`/`can_promote` (`autonomy/guard.py:101-122`), which push the autonomy controller toward *more* aggressive presets.

No test catches this: `tests/test_data.py:154` hardcodes `tz="America/New_York"`, `test_data.py:172` asserts only `isinstance(bars.index, pd.DatetimeIndex)`, `make_bars` at `test_data.py:39` is tz-naive, and every frame in `test_replay.py`/`test_sweep.py` is tz-naive. `sweep.py` reuses `grade_levels` and inherits the bug.

### D5 — The `opportunities` table pins the contract to 15 columns; a required new field breaks every stored row
**Files:** `news_agent/storage.py:68-84`, `:236-244`, `:260-265` · **Severity: high (blocks this restructure)**

Verified by execution against the real `RecordStore`: after adding two required provenance fields to `Opportunity`, reading a pre-existing row raises `TypeError: OpportunityV2.__init__() missing 2 required positional arguments`, while **writing** a v2 record succeeds and silently persists none of the new fields. The asymmetry loses provenance forever.

`save_opportunities` builds a hardcoded positional 15-tuple from `o.to_dict()` (`storage.py:236-244`) — any field outside the 15 columns is dropped with no error and no log. `_Contract.from_dict` (`schemas.py:60-66`) silently discards unknown keys and then calls `cls(**kwargs)`, so a schema/DB mismatch surfaces only as a `TypeError` about missing arguments, never as a named migration error.

Blast radius differs by caller, which is the dangerous part:
- `ui/state.py:36-37` wraps it in `_safe` (`state.py:77`), so the UI renders an **empty opportunities panel** — indistinguishable from "no opportunities yet".
- `cli.py:131` calls `run_backtest` unguarded → the CLI **crashes**.
- `service.py:459` swallows it and reports an **"autonomy" stage failure** — the wrong operator diagnosis for a deserialization bug.

The correct precedent already exists in this repo twice: `storage.py:146-151` adds columns via `try/ALTER/except sqlite3.OperationalError`, and `BacktestReport` gained `n_open`/`n_no_data` **with defaults** (`schemas.py:178-179`) so old rows still deserialize.

### D6 — `_load_dotenv` reads `.env` as `utf-8`, so a BOM mangles the first key
**File:** `news_agent/config.py:32` · **Severity: medium**

Verified by execution: the project-root `.env` begins with a UTF-8 BOM (`b'\xef\xbb\xbf'`). `config.py:32` reads with `encoding="utf-8"` rather than `"utf-8-sig"`, so a key on line 1 lands in `os.environ` under a mangled `'\ufeffNAME'` and is invisible to every lookup.

**Latent, not currently firing \u2014 do not chase a symptom.** Re-verified against the live file: the BOM *does* defeat the comment guard (`'\ufeff'` is not whitespace, so `line.strip().startswith("#")` is `False` on line 1), but line 1 is a comment containing no `=`, so the second guard skips it harmlessly. Simulating the loader over the real `.env` yields exactly `['GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'ALPACA_API_KEY', 'ALPACA_API_SECRET']` \u2014 nothing is mangled today. The bug arms itself the moment anyone adds a `KEY=value` line at the top of the file, which is precisely what step 6 and the `.env.example` work invite. Fix it before documenting the market-data variables, not after.

Compounding on this machine: the real `.env` contains **no** `FINNHUB_API_KEY` at all and supplies the Alpaca secret under the legacy `ALPACA_API_SECRET` name. `.env.example` documents **zero** market-data variables (`grep -c "FINNHUB\|ALPACA" .env.example` → 0) even though `config.py:83-91` and `quotes.py:5-7` both require them. `macro/calendar.py:9` is a second consumer of `FINNHUB_API_KEY` and introduces a third undocumented variable, `FMP_API_KEY`, via its own divergent `_env` helper (`calendar.py:29`).

Consequence today: Finnhub is dead, the Alpaca `dailyBar.c` fallback is the *primary* equity price source, and the economic calendar is a silent no-op.

Also: `ui/app.py:168` rewrites `.env` with `splitlines()` + `"\n".join`, silently converting CRLF→LF on Windows, and its dedupe test (`l.startswith(f"{env_var}=")`) cannot match a BOM-prefixed or indented key line.

### D7 — `opportunities_since_days` compares ISO-8601 text against SQLite `datetime('now')` text
**File:** `news_agent/storage.py:271-274` · **Severity: low**

`created_at` is written as `utcnow().isoformat()` → `2026-09-02T02:36:56.634857+00:00`. The `WHERE` clause compares it as TEXT against `datetime('now', ?)` → `2026-08-03 02:36:56`. Different separator, precision, and timezone. Because `'T'` (0x54) sorts above `' '` (0x20), **every row stamped on the cutoff calendar day passes regardless of its time**. Verified: a row stamped `2026-08-03T00:05Z` is returned by a 30-day window whose cutoff is `2026-08-03 02:36:56`. Over-inclusion only; it silently widens the backtest sample by up to one day. **Independently re-confirmed in pass 2** (byte-wise: `'T'` 0x54 vs `' '` 0x20 at index 10) with the impact re-graded to low — at the default `days=30` the over-inclusion is ≤24 h of 720 h and adds only the oldest ideas; it bites at small hand-passed `--days` (`--days 1` becomes up to a 39-hour window labelled "last-1d").

### 3.1 D8–D29 — pass-2 confirmations

`D8` and `D9` are the credential findings in §3.0. `D10`–`D29` follow, medium severity first. Each survived a verifier prompted to refute it; where a claim's stated impact was overstated, the corrected version is what is recorded here.

| # | Defect | File:line | Sev | Concrete failure | Fix |
|---|---|---|---|---|---|
| **D10** | `Opportunity` carries **no timestamp and no price provenance** — 14 fields, no `created_at`, no as-of, no source. `created_at` *is* a DB column (`storage.py:68`) but `recent_opportunities` discards it (`storage.py:262` `d.pop("created_at", None)`), and `grep created_at` across `ui/` and `monitor/` returns zero hits. | `contracts/schemas.py:109-123`, `storage.py:262` | med | Three ideas/day → `recent_opportunities(limit=20)` returns ~a week of rows and `ui/state.py:37` strips the stamp from all of them. The Qt table (`main_window.py:323`) has no date column, so Monday's row renders identically above Friday's and the operator acts on a five-day-old `entry_ref`. Independently: when Finnhub is down and `_alpaca_quote` falls through to `dailyBar.c` (`quotes.py:82-83`), the prior session close is recorded as `entry_ref` with nothing on the record to distinguish it from a live print. | Step 4 (already planned) — plus **stop popping `created_at`** and add a "when" column to `main_window.py:323` and the alert detail. |
| **D11** | **`NewsItem` v2 enrichment has no persistence path.** The `news_items` DDL has 16 columns matching `Headline.to_record()` and none for `sentiment`/`direction`/`tickers`/`asset_class`/`thesis`; `upsert_headlines` is typed on `list[Headline]`; `grep NewsItem` across `news_agent/` finds no storage call site. Worse than filed: the dated artifact (`signals/run.py:62-70`) carries only Opportunities, so **nothing** persists a NewsItem. | `storage.py:45-62`, `:198-227` | med | Analyze attributes sentiment −0.7 to NVDA from three stories at 09:35; the monitor restarts at 11:00. The Opportunity row survives; the NewsItems that justified it exist nowhere (`_items_cache` re-inits to `[]` at `service.py:73`). When the nightly backtest grades it a loss there is no way to ask why the model called it short — `news_ids` are bare URLs and `RecordStore` has no url lookup. | New **step 4b**: sibling `news_enrichment` table keyed by `compute_content_hash`, `save_news_items` / `news_items_by_url`, rehydrate through the frozen constructor, read wrapped fail-open. |
| **D12** | Baseline and current price are **bare floats with no source or level**, so a within-Alpaca provenance flip between ticks is invisible. `service.py:270` keeps only `snap.price`; `detect_moves` divides one float by another. | `monitor/feed.py:80`, `service.py:270` | med | Alpaca-only config (this machine has no `FINNHUB_API_KEY`). Tick 1 at 09:31 is the first of the `<date>:regular` key, Alpaca's snapshot has no `latestTrade`, so `quotes.py:82-83` seeds the baseline from `dailyBar.c` = yesterday's close 100.00. Tick 2 at 09:36 gets a real IEX print of 103.00 → `detect_moves` computes +3.0% ≥ `EQUITY_MOVE_PCT` and, with same-symbol news in cache, fires "SYM +3.0% on news". Nothing moved intraday. The inverse suppresses a genuine 3% move at `log.debug`. | Steps 2 + 4: carry `level`/`source`/`as_of` on the snapshot and persist the baseline as observations, then **skip** (log-and-continue) when the two observations disagree on `(source, level)`. **FX is not a false-alert path** — both legs come from `get_fx_rate`, so a frozen series yields exactly 0.0 (D3). |
| **D13** | `baseline_key` mixes a **UTC date** with an **ET session label**, resetting the baseline mid-session. `now` is `models.utcnow()`; `session` is computed after conversion to `America/New_York` (`sessions.py:32-34`). | `monitor/service.py:265` | med | Verified by execution: UTC `2026-11-18T23:30` → key `2026-11-18:afterhours`; UTC `2026-11-19T00:00` → `2026-11-19:afterhours` — same ET session, new key, so `service.py:266-267` wipes the baseline one hour early. A stock at 100.00 (16:05 ET) → 98.20 (18:55) → 96.30 (close) is measured as −1.8% then −1.9% and never alerts, though the true afterhours move is −3.7%. **EST-only (Nov–Mar); dormant in a summer test.** Weekend sessions are split in both DST regimes. | New **step 5b**: `sessions.session_instance(now_utc)` returning an ET-anchored `<anchor_date>:<session>`; fail-open to the previous key on any zoneinfo error. |
| **D14** | `CoTrigger` treats `age_hours=None` as fresh **and** the age is frozen at `NewsItem` construction (`analyze.py:115`), so it never advances between news refreshes. | `monitor/cotrigger.py:56-57` | med | No outage required. `news_refresh_minutes=30`, regular cadence 5 min, `WINDOW_MINUTES=90`. A story published 07:56 ET is analyzed in the 09:25 refresh with `age_hours=1.48` frozen in. The cache is not replaced until 09:55, so the 09:50 tick reads 1.48 for a story that is really 114 minutes old and emits "SYM +2.1% on news" citing a story that left the window 24 minutes earlier. The effective window is silently `90 + news_refresh_minutes`. | New **step 5c**: recompute age in `check()` from `item.published` against the injected clock, use the frozen field only as fallback, and add keyword-only `allow_undated: bool = False` — here fail-open means *firing* an alert, the opposite of `pipeline.py:48`'s keep-rule, which stays as is. |
| **D15** | **`_items_cache` is not persisted**, so a restart blinds the co-trigger for up to a full news cadence. `run()` *does* restore `last_news` (`service.py:174`), so `_due` stays False until the original cadence elapses. | `monitor/service.py:73`, `:276-290` | med | Refresh completes 09:32 ET; the Qt app is restarted 09:37. `last_news=09:32` is restored, so no refresh until 10:02. From 09:37–10:02 `cotrigger.check(moves, [])` builds an empty `fresh` map and `continue`s on every move with **no log line** (`cotrigger.py:84-86` logs only when alerts is non-empty). A 6% gap at 09:45 on the very story refreshed at 09:32 produces no toast. Two filed impacts are **wrong**: news-derived tickers *do* survive (they are in `watchlist_current`, `service.py:481-486`) and baselines *do* survive (`service.py:176-179`). | Serialize a compact `{tickers,title,published}` list into the state blob and rehydrate next to `last_news`, dropping entries past the window. **Cheaper alternative:** if the restored cache is empty, treat `last_news` as `None` so the first tick re-refreshes. |
| **D16** | The price stage has **no per-tick time budget and no concurrency**, and it runs inside a single `asyncio.to_thread` that cannot be interrupted — the loop re-reads `self._stop` only *after* `_tick` returns. The cadence sleep is also issued *after* the tick, so the real period is `tick + cadence`. | `monitor/feed.py:42-67`, `service.py:192`, `:211`, `:268` | med | Cadence 5 min, ~60 symbols. The network path blackholes, so each symbol burns Finnhub's 10 s then Alpaca's 10 s (`quotes.py:26`) → one `snapshot_prices` takes ~20 min. The user hits the kill switch: `killed=True` is written but the loop is parked in the `await`, `controller.running` still reports True, and the next poll is ~25 min later. **Three premises of the incoming claim were refuted:** yfinance 1.7.0 defaults `timeout=30` (not untimed); a 429 is a fast rejection, not a stall; and the universe is 7 symbols today with `WATCH` dropped after `STALE_DAYS=7`, so growth is slow, not unbounded. | New **step 3b**: `SnapshotBudget(max_symbols, stage_deadline_s)` returning a partial dict fail-open, `asyncio.wait_for(..., cadence*0.5)` around the `to_thread`, feeding the same `_bump(failures, "prices", …)` added in step 3. |
| **D17** | A **relevance score is reused as the trade-direction evidence weight.** `rank._apply_keyword_scores` fills `h.score` with `min(10.0, 2.0*len(hits))` whenever the LLM path returns nothing; `analyze.py:115` copies it into `NewsItem.score`; `engine._aggregate` uses it as `weight`. The guard is also inverted: `it.score if it.score and it.score > 0 else DEFAULT_WEIGHT` weights a zero-hit story **5.0**, above a one-hit story's 2.0. | `signals/engine.py:80`, `rank.py:38-51` | med | Reproduced with the real engine. Two NVDA stories, sentiment +0.8 (1 keyword hit → weight 2.0) and −0.8 (5 hits → 10.0): net −0.533, score 0.453 clears the firewall's 0.45 gate, and a SHORT is emitted at entry 100.0 / stop 103.0 / target 95.0. The same pair weighted equally lands in `report["no_consensus"]`. Reachable with the default single-provider config via `rank.py:210`'s `fallback="partial"`. | New **step 4c**: `weight_source` / `evidence_weight` on `NewsItem` (defaulted, `WEIGHT_SOURCES = ("llm_rank","keyword","default")`); `_aggregate` uses the weight only when `weight_source == "llm_rank"`; test `it.score is not None`, not truthiness. |
| **D18** | `Opportunity.firewall` is stringly-typed with an **unreachable documented value**, no enum in the exported schema, and its structured twin dropped at the boundary. All three veto exits return `Decision(opportunity=None, …)`, so the record can only ever carry `pass` or `clamped:<CODES>`; `"veto:<reason>"` in the field comment is unreachable and `main_window.py:594`'s `startswith("veto")` branch is dead. `Decision.codes` (`firewall.py:57`) is never copied onto the record. | `contracts/schemas.py:121`, `risk/firewall.py:163-168` | med | A stop clamp fires. The stored record carries `firewall="clamped:STOP_CLAMPED"`. The Qt detail panel renders it in the neutral grey used for "–"/no selection, because the negative branch it should hit can never execute. External consumers get `firewall` as an unconstrained string and cannot ask "was the stop clamped?" without substring matching. **Corrected:** the alert toast and CLI *do* print the raw string, so the operator is not blind — the gap is the Qt colour and the missing vocabulary. | Step 4: add `FIREWALL_VERDICTS = ("pass","clamped")`, validate `firewall.split(":",1)[0]`, add `firewall_codes: tuple[str, ...] = ()`, delete the dead `startswith("veto")` branch and the unreachable docstring value. |
| **D19** | `ApiState`'s `_safe` wrapper makes a **broken store indistinguishable from a quiet market** — the contract has no per-section status field. | `ui/state.py:36-37`, `:77-82` | med | A field is added to `Opportunity` without an `ALTER TABLE`. `from_dict` raises `TypeError` inside `recent_opportunities`; `_safe` swallows it; `ApiState.opportunities` is `()`; the Qt table and detail panel render empty **while watchlist, macro and monitor badges render normally**. The operator reads "no ideas today" off a broken read path, evidence being one `log.exception`. **Alerting is unaffected** — the notifier does not go through `ApiState`. | New **step 4d**: `section_errors: tuple[str, ...] = ()` on `ApiState`; `_safe` takes a section name and records it (fail-open unchanged); badge in `main_window` when non-empty. |
| **D20** | Optional enum fields export a JSON Schema `enum` that **excludes `null`**, so records the producer legally emits fail their own schema. `json_schema` overlays `{**prop, "enum": …}` without consulting whether `type` is a list containing `"null"`. | `contracts/schemas.py:230-231` | med | Confirmed by executing `export_all()`: `NewsItem.direction` exports as `{"type":["string","null"],"enum":["long","short"]}`. `type` and `enum` are independent assertions, so `null` fails — yet `analyze.py:166-173` emits `NewsItem(direction=None, asset_class=None)` on every headline whenever the analyze role is unavailable (the documented keyword-fallback mode). Same for `Directive.aggressiveness_preset`. Nothing in-repo validates against the artifact, so the damage is confined to the published schema. | `vals = list(_ENUM_FIELDS[f.name]); if isinstance(prop.get("type"), list) and "null" in prop["type"]: vals.append(None)`. |
| **D21** | **PEP-604 unions (`str \| None`) silently export as an untyped `{}`.** `get_origin(str\|None)` is `types.UnionType`, which `is not` `typing.Union`, so the branch is skipped and the hint falls through to `return {}`. | `contracts/schemas.py:209`, `:220` | med | Latent today (every field in `schemas.py` uses `Optional[...]`), but the house style elsewhere *is* PEP-604 (`models.py:52`, `engine.py:125`). A developer adds `entry_as_of: str \| None = None` to `Opportunity`, regenerates, and ships `"entry_as_of": {}` — a property accepting a number, array or object. `test_json_schema_export_shapes` only asserts `required ⊆ properties` and checks `direction`'s enum, so it stays green. This is the exact field the restructure exists to add. | One line: `if origin is Union or origin is types.UnionType:`, plus a `log.warning` on the fallthrough instead of a silent `return {}`. §5.1 correction 1 (use `Optional[...]`) dodges it; this **fixes** it. |
| **D22** | The **real-adapter wiring branches are unreachable from the suite** — every consumer test injects all callables, and the fallback imports are function-local, so an import that only exists inside them is never resolved under test. | `signals/engine.py:135-142`, `monitor/feed.py:47-51`, `backtest/replay.py:178-182` | med | A restructure splits `data/fx.py`, updates `data/__init__.py` and `tests/test_data.py` (suite green), but leaves `engine.py:137`'s `from ..data.fx import get_fx_rate` on the old path. `signals/run.py:50-55` catches the `ImportError` by design, so every run writes an `opportunities_*.json` with an empty list and one log line — the agent emits zero alerts indefinitely while `pytest` reports all green. **Corrected:** `tests/test_data.py` *does* import the modules by name, so a rename turns the suite red; the unguarded part is that nothing asserts the **defaults bind the real adapters**. | Three tests (§7): monkeypatch the source-module attribute, call with **no** `fn` kwargs, assert the probe fired. |
| **D23** | `replay.run_backtest` — the autonomy loop's `backtest_fn` — is **entirely untested**, and so is `storage.opportunities_since_days`, the only Opportunity read path with a `(Opportunity, created_at)` tuple shape. `grep` finds zero references to either in `tests/`. | `backtest/replay.py:169-195`, `storage.py:268-282` | med | A column is added to `opportunities` and `recent_opportunities` is updated while `opportunities_since_days`' `pop("created_at")` + `from_dict` path is missed. The suite stays green. In production the nightly cycle raises `TypeError`; `MonitorService` catches it and retries the same day, so the autonomy dial never advances — no report is persisted, no promotion or demotion ever fires, and the only signal is a log line. | §7: `tests/test_replay_run.py` covering the `=X` routing, the per-symbol frame cache, a `None` frame → `n_no_data>0`, plus one direct round-trip test for `opportunities_since_days`. |
| **D24** | **Six test modules import helpers from sibling test modules**, resolving only through the root-`conftest` `sys.path` prepend; `tests/__init__.py` does not exist. Confirmed sites: `test_sweep.py:7`, `test_watchlist.py:10-11`, `test_paper.py:9`, `test_ui_state.py:12`, `test_controller_tasks.py:10`, `test_monitor_service.py:164,243,293,315`, and `test_ingest.py:4`'s bare `import conftest`. | `tests/test_sweep.py:7` (+8 more) | med | Rename or relocate `test_replay.py`, `test_storage_taxonomy.py`, `test_signals_engine.py` or `test_guard.py` — the first move in a restructure — and pytest raises `ImportError` **during collection**, which aborts the whole session: verified, an unrelated import failure produced `Interrupted: 1 error during collection` with **zero** tests executed. Nothing points at the cause. | Extract `make_opp`/`make_item`/`report`/`bars`/`opp`/`CREATED`/`make_rss` into `tests/factories.py`, expose via fixtures, add `tests/__init__.py`, and add a meta-test asserting no file contains `from tests.test_` or `import conftest`. |
| **D25** | *(was O1)* `levels_source` is set on `Candidate` (`firewall.py:40`, threaded at `engine.py:177`) and **discarded** by the sole `Opportunity` factory. | `risk/firewall.py:163-168` | low | yfinance is rate-limited, `get_daily_bars` returns `None` fail-open, `atr` is `None`, `compute_levels` takes the fallback branch and returns `Levels(source="fallback_pct")` with a stop at 3% of entry. The toast reads "stop 97.00 target 105.00 [pass]" — structurally identical to an ATR-derived idea on every rendered surface. **Corrected:** the distinction is *not* lost in the contract — `atr is None` is a reliable proxy (`sweep.py:52-55` already relies on it). This is a **presentation** gap. | Step 4 already adds `levels_source` to `Opportunity`; also surface it — `" (pct)"` in the alert detail (`service.py:381`) and CLI line (`cli.py:50-52`), and a column in `main_window.py:323`. |
| **D26** | *(was O4)* `is_fx_pair`'s 16×16 cross-product accepts **256 strings** including `USDUSD`, `JPYJPY`, `NOKDKK`, `HKDMXN`, and `analyze.py:144` short-circuits `validate_symbol` on it, so those never reach a network check. `grep is_fx_pair tests/` returns **nothing** — no direct test exists for a gate used at four call sites. | `data/fx.py:21-28`, `analyze.py:144` | low | The analyze LLM emits `USDUSD` on a macro story. It is admitted with zero validation, `watchlist.py:53` records it `WATCH`, it enters `_universe`, and `feed.py:58` routes it to `get_fx_rate` forever after. yfinance returns an empty frame, `fx.py:47` logs at warning, `feed.py:63` drops it at debug — ~340 wasted round-trips over the 7-day `WATCH` life, a permanent phantom watchlist row, and no escalation. **Corrected on three points:** it is *not* polled for the process lifetime (`STALE_DAYS=7`), yfinance is *not* untimed (default 30 s), and pairs that genuinely trade (`EURCNH`) would pass a quote gate too — the real hole is the non-tradeable subset. **No wrong alert is produced**; `fx_fn` returning `None` short-circuits before any level computation. | Step 5d: reject degenerate pairs (`s[:3] != s[3:]`) and replace the cross-product with an explicit `_PAIRS` frozenset; escalate a per-symbol no-price streak from `log.debug` to a one-shot `log.warning` and stop polling. Plus the missing direct test (§7). |
| **D27** | **No upper bound on an accepted move** — `feed.py:62` admits any price `> 0`, `detect_moves` tests only `abs(pct) >= threshold`, and `service.py:270`'s `setdefault` never revises a poisoned session anchor. | `monitor/feed.py:83` | low | A vendor returns an erroneous 0.01 print for a $200 equity. `detect_moves` computes −99.995%, and with same-symbol news the user gets a 3 a.m. toast "SYM −100.0% on news". Worse variant: the bad print lands on the **first** tick after a `baseline_key` change, anchoring the session at 0.01, after which every legitimate $200 quote computes as ≈+1,999,900%, throttled to one alert per hour for the rest of the session. **Graded low:** the trigger is a third-party bad print, plausible but not observed from this codebase's data. | `MAX_MOVE_PCT = 25.0` / `MAX_FX_MOVE_PCT = 5.0` as keyword-only params; breach → `log.warning` + `continue` (bad data, not a signal). Also refuse to seed a baseline from a print deviating more than the ceiling from the prior session's last snapshot. |
| **D28** | `PriceSnapshot.at` is a **single pre-loop timestamp stamped on every symbol**, and **no consumer reads it** — the only readers of a snapshot are `service.py:270` (`.price`) and `feed.py:80-85` (`.price`, `.asset`). The field is both dead and wrong. | `monitor/feed.py:52`, `:65-66` | low | **No runtime consequence today.** The wrong behaviour arrives with the obvious fix for the staleness defects: a developer adds `if (now - fromisoformat(snap.at)).total_seconds() > 60: continue`. With 60 symbols at ~0.5 s each, every snapshot carries the same pre-loop stamp, so the guard reads ~0 s of age for a symbol whose data is 30 s old and rejects nothing — an inert check that reads as implemented and tested. Filed as a **precondition** for the guards D12/D16 need. | Step 2/3: move `at=utcnow().isoformat()` inside the loop at the point of a successful fetch, and store the whole snapshot in the baseline map rather than only `.price`. |
| **D29** | The legacy Trading_agent wire contract is **defined twice and the tested definition never runs.** `grep to_legacy_dict` finds its definition plus two test call sites — **zero** production callers. The file Trading_agent actually reads is produced by `export.py:26` from `models.Headline.to_dict` (a hand-written second copy of the same 11 keys). Stronger than filed: `pipeline.py` exports at line 110 but does not reach analyze/signals until 118, so no `NewsItem` even exists at export time. | `contracts/schemas.py:102`, `models.py:83-97` | low | A developer follows `contracts/__init__.py:4` ("change the schema here first"), edits `_LEGACY_KEYS` and `to_legacy_dict` to add a field for Trading_agent, regenerates, and ships. The exported `news_*.json` is unchanged because `export.py:26` still serializes `Headline.to_dict`. The failure is **loud** — `test_contracts.py:28` asserts set equality across both copies — but the developer's model of which object owns the wire format was wrong, and the dead method taught it to them. | Collapse to one source: have `Headline.to_dict` build from the imported `_LEGACY_KEYS`, and either delete `to_legacy_dict` or make `export.py` its sole caller. Keep the `test_contracts.py:28` cross-check as the guard. See also `H4` and `Q3`. |

### 3.2 Observed but NOT adversarially verified

**Count: 4 (O2, O3, O6, O7), down from 7.** Pass 2 adjudicated three of the original seven: **O1 → confirmed, now `D25`**; **O4 → confirmed, now `D26`**; **O5 → refuted, now in §9.3**. The four below still have **no verdict** — do not treat them as confirmed; re-verify before acting.

| # | Observation | File:line | Note |
|---|---|---|---|
| O2 | `ApiState` — the UI view-model — lives in the cross-consumer contracts package, so a cosmetic Qt change bumps a schema Trading_agent is pinned to | `contracts/schemas.py:184` | step 8 addresses it regardless |
| O3 | The Qt "Quote" panel labels a **daily bar close** as "Last" and its "Chg %" is day-over-day, not the intraday move the 2.0%/0.5% thresholds measure | `ui/main_window.py:266,540-541` | — |
| O6 | `sweep_atr_multipliers` and `submit_shadow_orders` have no production callers (tests only) | `backtest/sweep.py:41`, `paper/alpaca_paper.py:42` | the *grep fact* was corroborated in passing by four pass-2 verifiers; it was never adjudicated as a **defect** |
| O7 | Both SQLite connections open bare — no WAL, no `busy_timeout`, while four worker threads open their own connections to the same file | `storage.py:142`; `service.py:102,120,139,147` | see H7 |

---

## 4. Webull patterns: what transfers and what does not

The prior session asked whether News_agent should imitate Webull Desktop's architecture. **Conclusion: reject wholesale imitation; adopt exactly one pattern — quality as a *document with independent axes*, not a flag.**

### 4.1 Provenance of this evidence

Webull Desktop is an **installed, compiled application** — there was never any reason to expect its source in `D:/Quant`. A dedicated inspector agent analysed the real binaries and produced 64 evidenced facts. Sources, all re-verified while writing this section:

| Source | What was read | Verified |
|---|---|---|
| `D:/Webull/Webull Desktop/*.dll`, `wbplugins/*.dll` | PE export + string tables (mangled C++ symbols, format strings, IID literals) | 19 plugin DLLs present in `wbplugins/` |
| `D:/Webull/Webull Desktop/cache/` | shipped cold-start **seed** JSON: `rule.json`, `screener/stockscreenerconfig.json`, `portfoliosstore/*.data`, `msgcenter/*.json` | present |
| `%APPDATA%/Webull Desktop/Webull Desktop/config/*.ini` | `mqttServer.ini`, `quotecommon.ini`, `region_ids.ini`, … | present |
| `%APPDATA%/Webull Desktop/Webull Desktop/log/hk_9.3.7_*.log` | **plaintext runtime quote log**, 415,869 bytes | **123** `[datalevel]` lines, **95** `[askbid]` lines (`grep -c`) |

**There is no Webull source code, and none is needed** — the entitlement documents are logged verbatim on the wire. (The sibling `Trade_hk_*.log` is 100% base64 ciphertext; nothing from it is used or reproduced here, and no account identifier from any log appears in this document.)

> **Correction.** An earlier revision of this section carried an "Honest note on evidence quality" asserting *"There is no Webull code anywhere in this workspace"* and downgrading `datalevel` to an unsourced design opinion. **That note was wrong** — it grepped `D:/Quant`, the wrong location. It has been deleted. Everything below is cited to a real artefact.

### 4.2 The recovered artefact: `GET api/purchase/exchange/datalevel`

`WBExchangeDataLevelStore` (`wbplugins/stockstore.dll`; exports `loadExchangeDataLevel(QString, bool)`, `refreshAllExchange()`) issues this **once per exchange code** (18 codes at boot; NYSE/NSQ/OPRA lazily when a US ticker is opened), and re-issues the whole batch ~1.08 s later the moment identity changes at login. Response `data` object, verbatim from the log:

```json
{"exchangeCode":"NYSE","currentDataLevel":20,"didDown":false,"purchaseDataLevels":[20,10],
 "askbidSize":50,"srcDelayTime":0,"purchaseStatus":2,"anonymousDataLevel":0,
 "supportNbbo":true,"supportNtv":true,"hasNtv":true,
 "overNight":{"currentDataLevel":10,"askbidSize":1,"hasNtv":false},"anonymous":false}
```

**The three axes are orthogonal — this is the load-bearing finding.**

| Axis | Field | Observed values | Meaning |
|---|---|---|---|
| **How stale** | `srcDelayTime` | `0` (×19), `10` (×16), `15` (×4) | source delay **in minutes** |
| **How deep** | `askbidSize` | `0` (×8), `1` (×25), `10` (×2), `50` (×6) | depth-of-book **rows** you may see |
| **Which instruments** | `greyTickerIds` | present on 6 documents (e.g. HKG: 3 ids) | per-exchange **denylist** inside an otherwise-granted level |

They do not co-vary. Proof from four documents in one log:

| Exchange | `currentDataLevel` | `askbidSize` | `srcDelayTime` |
|---|---|---|---|
| `XHKFO` | 0 | **0** | 0 |
| `ASXW` | 0 | **50** | 0 |
| `XCBTO` | −100 | 1 | **10** |
| `XTKS` | −100 | 1 | **15** |

Same level (`0`) with depth 0 *and* depth 50; same level (`−100`) with two different delays. A single enum cannot express this. Two further structural points: `overNight` is a **nested per-session** re-statement of the same axes (NYSE day 20/50 → overnight 10/1), and `currentDataLevel` is computed **server-side** from identity — HKG returns `currentDataLevel:5` with no `userDataLevel` key when anonymous and `currentDataLevel:10, userDataLevel:10` after login, for the byte-identical request. The client never derives entitlement locally; it refetches the document.

### 4.3 Adopt / reject

| Webull pattern | Transfer? | Evidence |
|---|---|---|
| **Quality as a first-class, multi-axis field** on every observation | **YES — this is the whole change** | `api/purchase/exchange/datalevel` (4.2): `srcDelayTime` / `askbidSize` / `greyTickerIds` are three independent fields on one document, 123 `[datalevel]` log lines. Locally, D1–D4 all trace to producers returning an undated, unattributed scalar; `quotes.py:91` already concedes the return is "Last/close price" with no discriminator. |
| **Separating staleness from source-kind** | **YES — forces a change to §5** | Same document. Directly invalidates the single-enum `Quote.level` sketch; see §5.1 correction 5. |
| **Store layer as the contract boundary** | **YES — extend what exists** | `WBTickerMapStore` (`stockstore.dll`) owns *both* `loadStockRTListByHttp` and `loadStockRTListByGrpc` — the store, not the caller, is where transport and shape are decided. Locally `ui/state.py:36` already does this for the UI via `build_api_state`; it simply does not extend to market data — `ApiState` (`schemas.py:185-191`) has no price field at all. |
| 19-plugin DLL system, string-IID service locator | **NO** | Real and large: `wbstorecommon.dll` holds only abstract `IWB*Store` interfaces; each of the 19 DLLs in `wbplugins/` registers a concrete store under a literal IID string (`IIWBUserInfoNbboPredicateStore_IID` in `usercenterstore.dll`). It exists so separately-compiled C++ binaries from different teams can resolve each other. Python has imports; News_agent is one package in one process. |
| Three transports (gRPC + MQTT + REST) with server-chosen protocol | **NO** | Confirmed at `quotes-grpc-gw.webullfintech.com:443` (`/gateway.v1.Gateway/Request`), two MQTT brokers, and 30 s REST polls — with `api/router/configs` able to move an endpoint between HTTP and gRPC without a client release (`api/bgw/quote/realtime portocol: "HTTP"`). That is a fleet-migration tool. News_agent is alerts-only on a 5–60 min cadence (`sessions.py:21-27`), and `backoff.run_with_reconnect` — reconnect machinery that already exists here — has **zero production callers** (`tests/test_backoff.py` only). |
| Entitlement/upsell machinery | **NO** | `purchaseDataLevels`, `purchaseStatus`, `openBuyExchangeDataLevelUrl`, `WBJpDataLevelTipFrame::updateText`. We want the quality *tagging*; the commerce half is irrelevant to a single-user tool with two free API keys. |
| CEF webview, `.rcc` resource bundles, region-variant layouts | **NO** | `libcef.dll` present; `:/res/config/servercfg_hk.ini` + `hk-fixed-tickerids.txt` (4217 entries) are resource-embedded; screener copy lives in a sibling `i18n` map keyed by rule id. Native Qt widgets are already in place here (`ui/main_window.py`, 683 lines) and there is no i18n requirement. |

**Secondary, in-workspace precedent.** Trading_agent's `ExtendedQuote` (`../Trading_agent/trading_agent/data/extended.py:27`) is a frozen-ish dataclass that already carries `prev_close`, `gap_pct`, `session_low`, `session_high`, `extended_volume`, `stabilizing`, and — the relevant part — **`source: str = "yfinance"`** (`extended.py:35`). It is a useful shape precedent and shows the convention is already live next door, but it models exactly **one** axis (who told us) and none of the other two. Cite it for house style; cite §4.2 for the design.

**Further transferable patterns identified by the inspector are deliberately *not* in this change** — they are listed in §9.2 with their evidence.

---

## 5. The proposed contract

Add to `news_agent/contracts/schemas.py`, in house style: frozen dataclass, `_Contract` mixin, `_require` validation in `__post_init__`, vocabularies wired into `_ENUM_FIELDS` and `_REGISTRY`.

### 5.1 Corrections to the original proposal

The prior session's sketch is broadly right. Five evidence-driven corrections:

1. **Use `Optional[X]`, not `X | None`.** `_json_type` (`schemas.py:199-219`) tests `get_origin(hint) is Union`. On Python 3.13 a PEP-604 union returns `types.UnionType`, not `typing.Union`, so `float | None` silently exports as `{}`. Every existing field uses `Optional[...]` — match it. Pass 2 promoted this from a style rule to a defect (**D21**), fixed in step 1; keep using `Optional[...]` here anyway, so the contract does not depend on the exporter fix having landed.
2. **`price` must stay `Optional[float]` and `get_quote` must keep its `float | None` shim.** `feed.py:44-45` and `engine.py:126-128` type the injected producers as `Callable[[str], float | None]`. Changing the return type in place would break both call sites and every test stub.
3. **Add a `definitive` property.** This is what actually fixes D1: `validate_symbol` must cache only answers *about the symbol* (`ok`, `not_found`), never answers about our plumbing (`no_provider`, `provider_error`).
4. **Distinguish two timestamps explicitly.** `observed_at` = when *we* fetched (what `PriceSnapshot.at` already means, `feed.py:52`). `as_of` = the venue/bar timestamp (Finnhub `t`, Alpaca `latestTrade.t`, `df.index[-1]` for FX). Conflating them is precisely D3.
5. **Split `level`: it conflated staleness with source-kind. — CHOSEN: option (a), split the field.** The sketch's `DATA_LEVELS = ("realtime", "delayed", "close", "unknown")` puts three different questions on one axis, and §4.2 proves they are independent in practice. The tell is inside this very document: 5.3 originally justified `level="delayed"` for Alpaca `latestTrade` with *"free plan is the IEX feed, ~2–3% of consolidated volume"* — that is a **coverage** claim (which venues), written into a **staleness** word. Alpaca's IEX trades are not delayed; they are partial. One enum forced a false statement.
   **New shape:** `level` keeps only the **kind of observation** — `DATA_LEVELS = ("tick", "close", "unknown")`, i.e. a trade/quote print vs a period-bar close vs unknown. Staleness moves to two explicit fields: `delay_minutes: Optional[int]` (the provider's *declared* delay — Webull's `srcDelayTime`, `None` when the provider declares nothing) and the already-present `as_of`, from which measured age is derived by `age_seconds()`.
   **Why this and not option (b).** News_agent consumes a price in exactly two ways, and both need staleness *separately* from kind: (i) `feed.detect_moves` compares a price to a baseline and fires on a 2.0%/0.5% threshold — a bar close that is 4 days old and a bar close that is 4 minutes old are the same `level` and completely different alerts (that gap **is** D3); (ii) `engine.build_opportunities` takes `entry` from Plane A and the ATR sizing its stop from Plane B — reconciling those needs an age, not a category. A single enum can express "this is a close" or "this is 15 minutes late" but not both, and D3/D4 are both staleness bugs, so collapsing the axis would leave the plan unable to state its own fix.
   **Deliberately *not* adopted:** the depth axis (`askbidSize`) — News_agent reads no order book, so depth rows have no consumer — and the exclusion axis (`greyTickerIds`) — there is no entitlement denylist here. Webull's fourth distinction, venue coverage (`supportNbbo`), is carried implicitly by `source` and documented in 5.3 rather than given a field; promote it only if a second consolidated-tape provider is ever added (§9.2).

One thing the sketch got wrong by omission: **`Quote` must not become a required field on `Opportunity`.** See D5 and section 6 step 4.

### 5.2 Code

```python
# --- Enum vocabularies (append near schemas.py:15-20) ------------------------
# `level` is the KIND of observation only. Staleness is delay_minutes + as_of,
# and coverage is carried by `source`. Three axes, three fields (section 4.2).
DATA_LEVELS = ("tick", "close", "unknown")
QUOTE_STATUS = ("ok", "no_provider", "not_found", "provider_error")

# --- append to _ENUM_FIELDS (schemas.py:23-31) -------------------------------
#   "level": DATA_LEVELS,
#   "status": QUOTE_STATUS,


# --- Quote (NEW) -------------------------------------------------------------
@dataclass(frozen=True)
class Quote(_Contract):
    """One price observation, with its provenance.

    ``price`` is present iff ``status == "ok"`` — a caller can therefore branch
    on the CAUSE of a miss instead of a bare ``None``.

    Three INDEPENDENT axes, never collapsed into one enum (section 4.2):
      * WHAT KIND of observation  -> ``level``        ("tick" | "close")
      * HOW STALE                 -> ``delay_minutes`` (declared) and
                                     ``as_of`` vs ``observed_at`` (measured)
      * WHO/WHAT COVERAGE         -> ``source``
    ``observed_at`` is when we fetched; ``as_of`` is the venue/bar timestamp
    the provider reported (or ``None`` when it supplied none).
    """
    symbol: str
    asset: str                      # equity | etf | fx | option
    status: str                     # ok | no_provider | not_found | provider_error
    level: str                      # tick | close | unknown  -- KIND only
    observed_at: str                # ISO8601 UTC — our fetch time
    price: Optional[float] = None   # present iff status == "ok"
    as_of: Optional[str] = None     # ISO8601 UTC — venue/bar time, if reported
    delay_minutes: Optional[int] = None   # provider-DECLARED delay; None = undeclared
    source: str = ""                # "finnhub" | "alpaca" | "yfinance" | ""
    detail: str = ""                # short human note, e.g. "HTTP 429"

    def __post_init__(self) -> None:
        _require(self.asset, ASSET_CLASSES, "asset")
        _require(self.status, QUOTE_STATUS, "status")
        _require(self.level, DATA_LEVELS, "level")
        if self.status == "ok":
            if not isinstance(self.price, (int, float)) or not (self.price > 0):
                raise ValueError("status 'ok' requires a positive price")
        elif self.price is not None:
            raise ValueError("price must be None unless status == 'ok'")
        if self.delay_minutes is not None:
            if not isinstance(self.delay_minutes, int) or self.delay_minutes < 0:
                raise ValueError("delay_minutes must be None or a non-negative int")

    @property
    def definitive(self) -> bool:
        """True when the answer is about the SYMBOL, not about our plumbing.

        Only definitive answers may be memoized by ``validate_symbol`` — a 429
        or a missing key must never blacklist a real ticker (D1).
        """
        return self.status in ("ok", "not_found")

    def age_seconds(self, now_iso: Optional[str] = None) -> Optional[float]:
        """MEASURED age of ``as_of``, or ``None`` when no venue time exists.

        Defaults to measuring against ``observed_at`` — the age the provider
        actually served us — so the local clock never enters the comparison.
        (Webull persists a measured server-vs-client offset for exactly this
        reason; see section 9.2.) Pass ``now_iso`` only to age a stored Quote.

        Independent of ``delay_minutes``, which is what the provider CLAIMS.
        """
        if not self.as_of:
            return None
        from datetime import datetime
        a = datetime.fromisoformat(self.as_of.replace("Z", "+00:00"))
        n = datetime.fromisoformat((now_iso or self.observed_at).replace("Z", "+00:00"))
        return (n - a).total_seconds()


# --- _REGISTRY (schemas.py:195-196) ------------------------------------------
_REGISTRY = {c.__name__: c for c in
             (NewsItem, Opportunity, MacroEvent, Directive, BacktestReport,
              ApiState, Quote)}
```

### 5.3 Axis assignment, per provider

Each column is one axis; read across, never collapse.

| Producer | `source` | `level` (kind) | `delay_minutes` (declared) | `as_of` (measured) | Coverage note |
|---|---|---|---|---|---|
| Finnhub `/quote` | `"finnhub"` | `"tick"` | `0` | `t` field (UNIX → ISO) | consolidated; `t` currently discarded at `quotes.py:58` |
| Alpaca `latestTrade` | `"alpaca"` | `"tick"` | `0` | `latestTrade.t` | **not delayed — partial.** Free plan is the IEX feed, ~2–3% of consolidated volume (`quotes.py:7`). This row is why the single enum had to be split (§5.1.5). |
| Alpaca `dailyBar.c` fallback | `"alpaca"` | `"close"` | `0` | `dailyBar.t` if present | the fallback at `quotes.py:83`; **not** a defect on its own (see 9.3) but must be labelled |
| `get_fx_rate` | `"yfinance"` | `"close"` | `None` (undeclared) | `df.index[-1]` | fixes D3; age comes from `as_of`, since yfinance declares no delay |
| no keys configured | `""` | `"unknown"` | `None` | `None` | `status="no_provider"` |

`delay_minutes=0` from Finnhub and from Alpaca means the same thing (*nothing is being withheld for time*) and says nothing about coverage — which is exactly the separation §4.2 recovered.

### 5.4 `PriceSnapshot` — additive only

`monitor/feed.py:25-30` is a frozen dataclass constructed positionally in `tests/test_monitor_service.py:138,267,280`. Add **defaulted** fields only:

```python
@dataclass(frozen=True)
class PriceSnapshot:
    symbol: str
    price: float
    asset: str                  # "equity" | "fx"
    at: str                     # ISO8601 UTC — poll time (unchanged)
    # NEW, defaulted so positional construction in tests keeps working:
    as_of: str | None = None            # venue/bar time when the provider reported one
    level: str = "unknown"              # DATA_LEVELS — kind only
    delay_minutes: int | None = None    # provider-declared delay
    source: str = ""
```

(PEP-604 unions are safe *here*: `PriceSnapshot` lives in `monitor/feed.py`, is not a `_Contract`, and is never passed through `_json_type` — correction 1 applies only to `contracts/schemas.py`.)

---

## 6. Migration plan

Ordered. Each step ends with a green suite. Follow the repo's protocol: **schema → regenerate → implement**. Steps `4b`–`5e` and `9` are new, added for pass-2 defects that no existing step covered; every other new defect was folded into the step that already opens the same file.

### Step 0 — Make the suite hermetic and pin the wiring (D8, D9, D22, D23, D24) — **do this first**
Nothing downstream can be trusted as a before/after baseline until the suite stops reaching the network with real credentials and stops aborting collection on a rename.
- **Changes:**
  1. Autouse fixture in the **root** `conftest.py`: snapshot `dict(os.environ)` and restore it wholesale after each test; monkeypatch `_load_dotenv` to a no-op in each importing module (`news_agent.config`, `news_agent.data.quotes`, `news_agent.paper.alpaca_paper`, `news_agent.macro.calendar`); `delenv` `FINNHUB_API_KEY`, `ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `ALPACA_API_SECRET` (`raising=False`); call `quotes.clear_symbol_cache()` on both sides of the yield. Extend `tmp_config`'s `delenv` list with the same four. The two tests that genuinely exercise dotenv parsing opt back in via an explicit fixture. **(D9)**
  2. `tests/test_signals_run.py:43` — pass `validate_fn=lambda t: False` and assert `result.opportunities == ()`, so the offline gate is exercised deliberately rather than by accident. **(D8)**
  3. Extract `make_opp`, `make_item`, `report`, `bars`, `opp`, `CREATED`, `make_rss` into `tests/factories.py`, expose them as fixtures, replace all nine `from tests.test_*` / `import conftest` sites, add `tests/__init__.py`, and add a meta-test forbidding the pattern. **(D24)**
  4. Add the three wiring tests and `tests/test_replay_run.py` from §7. **(D22, D23)**
- **Files:** `conftest.py`, `tests/` only. **No production file changes.**
- **Tests green:** full suite, and now with **zero** outbound sockets.
- **Do not** commit any real key value; never assert on one.

### Step 1 — Schema first (contracts only, + exporter fixes D20/D21)
- **Changes:** add `DATA_LEVELS`, `QUOTE_STATUS`, the `_ENUM_FIELDS` entries, the `Quote` dataclass, and `Quote` in `_REGISTRY`. In the same pass, fix the exporter **before** anything is regenerated: make the enum overlay nullability-aware (`schemas.py:230-231`, **D20**) and widen the union test to `origin is Union or origin is types.UnionType`, replacing the silent `return {}` at `:220` with a `log.warning` (**D21**).
- **Files:** `news_agent/contracts/schemas.py` only.
- **Tests green:** `tests/test_contracts.py` (all 14). `test_all_schemas_exportable` (`:141`) and `test_json_schema_export_shapes` (`:132`) iterate `_REGISTRY`, so `Quote` is picked up automatically — confirm `required` ⊆ `properties` still holds.
- **Shim:** none needed. Nothing imports `Quote` yet.
- **Then:** `python -m news_agent.contracts.export --out schemas/` and commit the regenerated files.

### Step 2 — Producers return `Quote`, with float shims (fixes D2, D3)
- **Changes:**
  - `quotes.py`: `_finnhub_quote` / `_alpaca_quote` return `Quote`. Map line 50 → `no_provider`; 57/79 → `provider_error` (carry the status code in `detail`); 59/84 → `not_found`; 62/87 → `provider_error`. Add `get_quote_result(symbol) -> Quote` holding the current Finnhub→Alpaca order; a definitive `not_found` from either provider outranks a `provider_error`; all-`no_provider` stays `no_provider`. Keep every existing `log.warning` verbatim.
  - `fx.py`: add `get_fx_quote(pair) -> Quote | None` reading `df.index[-1]` into `as_of` with `level="close"` and `delay_minutes=None` (yfinance declares no delay — the age is measured, not claimed); log a warning past a `MAX_STALE_DAYS = 4` threshold (Fri close → Sun poll is the widest normal gap).
  - Populate all three axes per 5.3: `level` from the kind of payload branch taken, `delay_minutes` from the provider (`0` for Finnhub and Alpaca), `as_of` from the provider's timestamp. Do **not** infer any one from another.
  - Keep `get_quote` and `get_fx_rate` as one-line float shims so `feed.py:59,61` and `engine.py:155,158` need **no change this step**.
- **Files:** `news_agent/data/quotes.py`, `news_agent/data/fx.py`, `news_agent/data/__init__.py` (`__all__` at `:21` — add the two new names; note `is_fx_pair` is deliberately absent there today).
- **Tests green:** all of `tests/test_data.py`. The float shims mean the existing assertions (`:216`, `:221`, `:235`, `:245`, `:249`) are untouched.

### Step 3 — Fix D1, wire the price-stage counter (D2), bound the stage (D16), stamp per symbol (D28)
- **Changes:**
  - `quotes.py:117-121` — cache only `result.definitive`; log a warning and skip the memo otherwise. Give the memo a bounded life anyway: store `(bool, datetime)` and re-check past `SYMBOL_CACHE_TTL_HOURS`. **(D1)**
  - `ui/app.py` `save_key`, after `os.environ[env_var] = value` (`:172`): if the var starts with `FINNHUB_`/`ALPACA_`, call `clear_symbol_cache()` — giving the function its first production caller. **(D1)**
  - `service.py:268` — wrap the snapshot and add `self._bump(failures, "prices", ok, now)`, where `ok = bool(snaps) or not universe`. This is the missing eighth stage. **(D2)**
  - Same call site: `snaps = await asyncio.wait_for(asyncio.to_thread(...), timeout=self._cadence_seconds(now, session) * 0.5)`, catching `TimeoutError` → `log.warning` + `snaps = {}` (which then feeds the same `_bump`). Add a `SnapshotBudget(max_symbols, stage_deadline_s)` in `feed.py` that returns a **partial** dict on exhaustion with a `log.warning` (fail-open, matching the per-symbol skip at `feed.py:62-64`), and cap `_universe` at a module constant `MAX_UNIVERSE`, most-recently-affirmed first. **(D16)** This does **not** make the stage interruptible mid-symbol; it bounds how long uninterruptible can last.
  - `feed.py:52` — move `at=utcnow().isoformat()` **inside** the loop, to the point of each successful fetch, and change `service.py:270` to store the whole `PriceSnapshot` in the baseline map rather than only `.price`, so a staleness or cross-vendor check becomes expressible without another schema change. **(D28, prerequisite for D12)** Guard the shape change per **H1** — write a `"schema": 2` key and read both forms.
- **Files:** `news_agent/data/quotes.py`, `news_agent/ui/app.py`, `news_agent/monitor/service.py`, `news_agent/monitor/feed.py`.
- **Tests green:** `tests/test_data.py`, `tests/test_monitor_service.py`, `tests/test_monitor_feed.py`. Note `service.py:276-290` persists `failures`; a new `"prices"` key appears in the state blob — harmless, `_bump` reads with `.get`.
- **Shim:** none. `validate_symbol` keeps its `bool` return.

### Step 4 — Persist provenance without breaking old rows (D5, D10, D18, D25)
- **Changes, in this exact order:**
  0. Also add `created_at: Optional[str] = None` and **stop discarding the stamp** at `storage.py:262` (`recent_opportunities`), then add a "when" column to the Qt `opp_table` header list (`main_window.py:323`) and its row builder (`:482-490`), and to the alert detail (`service.py:380-381`). Render `–` when `None`. **(D10)** Add `FIREWALL_VERDICTS = ("pass", "clamped")` beside the other vocabularies, a `firewall_codes: tuple[str, ...] = ()` field fed from `Decision.codes` (`firewall.py:57`), validate `self.firewall.split(":", 1)[0]`, drop the unreachable `"veto:<reason>"` from the `schemas.py:121` comment, and delete the dead `startswith("veto")` branch at `main_window.py:594` — colour a `clamped:` verdict with an explicit warning colour instead of the grey fallback. **(D18)**
  1. Add **defaulted** fields to `Opportunity` (`schemas.py:109`) — e.g. `entry_as_of: Optional[str] = None`, `entry_level: str = "unknown"`, `entry_source: str = ""`, `levels_source: str = ""` (the last one closes **D25**, ex-O1). Defaults are mandatory: `json_schema` derives `required` from the absence of a default (`schemas.py:233`), and required fields break `from_dict` on every stored row.
  2. Extend `_SCHEMA` (`storage.py:68-84`) **and** add the idempotent `try/ALTER/except sqlite3.OperationalError` loop for the new columns, copying the existing precedent at `storage.py:146-151`.
  3. Update the `save_opportunities` tuple and INSERT (`storage.py:236-249`) and the `ON CONFLICT DO UPDATE` clause.
  4. `firewall.py:163-168` — pass the new fields into `Opportunity(...)`, including `levels_source=cand.levels_source` (`Candidate` already carries it at `firewall.py:40`).
  5. `engine.py:154-177` — thread the `Quote` through: call `get_quote_result`/`get_fx_quote`, keep `entry = q.price`, and pass `q.as_of`/`q.level`/`q.source` into the `Candidate`.
- **Not persisted:** `delay_minutes`. It is constant per `source` (5.3), so storing `entry_source` + `entry_as_of` recovers it; adding a fourth column buys nothing. Revisit only if a provider ever varies its declared delay per request, as Webull's `srcDelayTime` does per exchange (§4.2).
- **Files:** `contracts/schemas.py`, `storage.py`, `risk/firewall.py`, `signals/engine.py`.
- **Tests green:** `tests/test_contracts.py`, `tests/test_storage_taxonomy.py`, `tests/test_firewall.py`, `tests/test_signals_engine.py`, `tests/test_ui_state.py`, `tests/test_replay.py`.
- **Shim:** the defaults *are* the shim. An old row deserializes with `entry_level="unknown"`.
- **Then:** regenerate schemas again — `Opportunity`'s `properties` changed, `required` must not have.
- **Also surface `levels_source`,** not just store it: append `" (pct)"` to the alert detail (`service.py:381`) and the CLI line (`cli.py:50-52`) when it is `"fallback_pct"`, and add a column at `main_window.py:323`. Storing it alone does not fix D25 — the defect is a presentation gap.

### Step 4b — Persist the NewsItem enrichment (D11)
- **Changes:** append a sibling table to `_SCHEMA` (`CREATE TABLE IF NOT EXISTS` is already the migration mechanism, `storage.py:64-66`): `news_enrichment(content_hash TEXT PRIMARY KEY, url TEXT, sentiment REAL, direction TEXT, tickers TEXT, asset_class TEXT, thesis TEXT, updated_at TEXT NOT NULL)` plus `idx_enrich_url`. Add `RecordStore.save_news_items(items: list[NewsItem])` keyed by `models.compute_content_hash(item.title)` so it joins the existing `news_items` row, and `news_items_by_url(urls)` so `Opportunity.news_ids` (bare URLs, `engine.py:109`) resolves back. Rehydrate through the frozen `NewsItem` constructor so `_require(..., optional=True)` re-validates the vocabulary on read; wrap the read in `try/except Exception → log.warning; return []` (fail-open, house style) so schema drift degrades to empty rather than raising into `ui/state.py`. Call `save_news_items` from `signals/run.py` next to the artifact write and from `service.py:359`.
- **Files:** `news_agent/storage.py`, `news_agent/signals/run.py`, `news_agent/monitor/service.py`.
- **Tests green:** `tests/test_storage_taxonomy.py`, `tests/test_signals_run.py`, `tests/test_monitor_service.py`.

### Step 4c — Separate relevance from evidence weight (D17)
- **Changes:** add defaulted `weight_source: Optional[str] = None` and `evidence_weight: Optional[float] = None` to `NewsItem`, validated with `_require(..., WEIGHT_SOURCES, optional=True)` against a new `WEIGHT_SOURCES = ("llm_rank", "keyword", "default")`. `rank._apply_keyword_scores` tags `"keyword"`; `_rank_with_llm` tags `"llm_rank"`. `engine._aggregate` (`engine.py:80`) uses `evidence_weight` only when `weight_source == "llm_rank"`, else `DEFAULT_WEIGHT`; on a mixed batch, `log.warning` and fall back to uniform weights. Fix the inversion by testing `it.score is not None` rather than truthiness, so `0.0` means "scored zero", not "unscored". Record `report["weight_source"] = sorted(set(...))`.
- **Files:** `news_agent/contracts/schemas.py`, `news_agent/rank.py`, `news_agent/analyze.py`, `news_agent/signals/engine.py`.
- **Tests green:** `tests/test_contracts.py`, `tests/test_rank.py`, `tests/test_signals_engine.py`. **Then:** regenerate schemas.

### Step 4d — Make a failed panel read visible (D19)
- **Changes:** add `section_errors: tuple[str, ...] = ()` to `ApiState`; `_safe` (`ui/state.py:77-82`) takes a section name and records it on failure (`log.warning` + default return — fail-open unchanged); render a badge in `main_window` when it is non-empty, so an empty table caused by a read failure never looks like an empty market.
- **Files:** `news_agent/contracts/schemas.py` (or `ui/state.py` if step 8 lands first), `news_agent/ui/state.py`, `news_agent/ui/main_window.py`.
- **Tests green:** `tests/test_ui_state.py`, `tests/test_contracts.py`.

### Step 5 — Fix the replay timezone bug (D4)
- **Changes:** `replay.py:91-99` — compare in the frame's **own** calendar, falling back to ET so the tz-naive test frames keep passing:

```python
# Bar labels carry the listing exchange's calendar: America/New_York for US
# equities, Europe/London for Yahoo's <PAIR>=X FX bars (whose day D opens
# 19:00 ET on D-1). Compare in THAT calendar, or an FX idea created after
# 19:00 ET enters a bar that already opened -> look-ahead.
from ..monitor.sessions import ET
created_dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
if created_dt.tzinfo is None:
    from datetime import timezone
    created_dt = created_dt.replace(tzinfo=timezone.utc)
frame_tz = getattr(bars.index, "tz", None) or ET
created_date = created_dt.astimezone(frame_tz).date()
after = bars[bars.index.date > created_date]
```

- Also document the index timezone in `get_daily_bars`' docstring (`daily.py:26-27`), which currently promises only "an ascending DatetimeIndex".
- Also align `sweep.py:73` — it looks up `bars_by_symbol.get(opp.symbol)` while `replay.py:188` keys by the `=X`-suffixed symbol. **Ex-O5, now refuted as a defect** (§9.3: `sweep_atr_multipliers` has no production caller and `frames` is a function-local `replay.py` never exposes, so no code can pass one to the other). Do it anyway as a free hazard-note cleanup while the file is open; do **not** treat it as a defect fix.
- **Files:** `news_agent/backtest/replay.py`, `news_agent/data/daily.py`, `news_agent/backtest/sweep.py`.
- **Tests green:** `tests/test_replay.py`, `tests/test_sweep.py`.

### Step 5b — Make `baseline_key` an ET session instance (D13)
- **Changes:** add `sessions.session_instance(now_utc: datetime) -> str` computing `local = now_utc.astimezone(ET)` and returning `f"{anchor_date}:{session}"`, where `anchor_date` rolls back one ET day for sessions that begin the previous evening (overnight before 04:00 ET; weekend on Sat/Sun anchored to the Friday). Validate the label with `_require(session, SESSIONS, "session")` against a new `SESSIONS` vocabulary so a typo cannot mint a fresh key. `service.py:265` calls it. **Fail-open:** wrap the zoneinfo conversion so any exception does `log.warning("session key unavailable; keeping previous baseline")` and returns the **existing** `baseline_key` rather than wiping the baseline.
- **Files:** `news_agent/monitor/sessions.py`, `news_agent/monitor/service.py`, `news_agent/contracts/schemas.py`.
- **Tests green:** `tests/test_sessions.py`, `tests/test_monitor_service.py`. **Test in EST** — the bug is dormant under EDT.

### Step 5c — Recompute co-trigger age at check time (D14)
- **Changes:** in `CoTrigger.check`, derive age from `getattr(item, "published", None)` against the injected clock with `datetime.fromisoformat` inside a `try`; on `TypeError`/`ValueError` do `log.warning("unparseable published %r for %r", …)` and fall through to unknown. Use the frozen `age_hours` only as a fallback when `published` is `None`. Add keyword-only `allow_undated: bool = False` on `__init__` and skip undated items by default — **here** fail-open means *emitting* an alert, the inverse of everywhere else. Leave `pipeline.py:48`'s opposite keep-rule untouched. No contract change needed: `NewsItem.published` already exists (`schemas.py:81`).
- **Files:** `news_agent/monitor/cotrigger.py`.
- **Tests green:** `tests/test_cotrigger.py`, `tests/test_monitor_service.py`.

### Step 5d — Input sanity guards (D26, D27)
- **Changes:** `fx.py` — reject degenerate pairs (`s[:3] != s[3:]`) and replace the 16×16 cross-product with an explicit `_PAIRS: frozenset[str]` of pairs Yahoo actually quotes; `is_fx_pair` keeps its `bool` return so `analyze.py:144`, `feed.py:58`, `engine.py:115` and `replay.py:188` are unchanged. **(D26)** `feed.py` — track consecutive no-price ticks per symbol and, past `NO_PRICE_STRIKES`, escalate the `log.debug` at `:63` to a one-shot `log.warning` and stop polling that symbol. **(D26)** `feed.detect_moves` — add keyword-only `MAX_MOVE_PCT = 25.0` / `MAX_FX_MOVE_PCT = 5.0` ceilings; a breach is bad data, not a signal: `log.warning(...)` + `continue`. In `service.py`, refuse to seed a baseline from a print deviating more than the ceiling from the prior session's last snapshot — `log.warning` and leave the symbol unbaselined for that tick rather than anchoring on garbage. **(D27)**
- **Files:** `news_agent/data/fx.py`, `news_agent/monitor/feed.py`, `news_agent/monitor/service.py`.
- **Tests green:** `tests/test_data.py`, `tests/test_monitor_feed.py`, `tests/test_analyze.py` (`:99-110` pins `USDJPY`/`EURUSD` accept, `FAKEXY` reject — keep both currencies in `_PAIRS`).
- **Decision needed:** the `_PAIRS` contents. See **Q7**.

### Step 5e — Persist the co-trigger's news view (D15)
- **Changes:** serialize `_items_cache` into the `state_set` payload (`service.py:276-290`) as a compact `[{tickers, title, published}]` and rehydrate it in `run()` next to `last_news` (`service.py:174`) into a small frozen `CachedItem` exposing `tickers`, `title` and an `age_hours` **derived from `published`** (never a frozen snapshot value — that is D14). Skip any row that fails to parse with `log.warning` and continue; drop entries already past `CoTrigger.window_minutes`. Guard the restore per **H2**.
- **Cheaper alternative in the same style** if the state blob should stay small: at startup, if the restored cache is empty, treat `last_news` as `None` so the first tick re-refreshes news immediately. This closes the 25-minute blind window without growing the payload.
- **Files:** `news_agent/monitor/service.py`.
- **Tests green:** `tests/test_monitor_service.py`, `tests/test_cotrigger.py`.

### Step 6 — Environment robustness (D6)
- **Changes:** `config.py:32` → `read_text(encoding="utf-8-sig")`. `ui/app.py:168` → strip a leading BOM and match `l.lstrip().startswith(...)`; preserve the file's existing line ending. Add `FINNHUB_API_KEY`, `ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `FMP_API_KEY` to `.env.example` with empty values and a one-line comment each.
- **Files:** `news_agent/config.py`, `news_agent/ui/app.py`, `.env.example`.
- **Tests green:** full suite.
- **Do not** commit any real key value.

### Step 7 — Fix the backtest date window (D7)
- **Changes:** `storage.py:271-274` — compute the cutoff in Python (`utcnow() - timedelta(days=days)`, `.isoformat()`) and bind it, so both sides of the comparison are ISO-8601 with the same separator and offset.
- **Files:** `news_agent/storage.py`.
- **Tests green:** `tests/test_storage_taxonomy.py`, `tests/test_replay.py`.

### Step 8 (optional, separate PR) — Move `ApiState` out of `contracts/` (O2)
`ApiState` is a Qt view-model living in the cross-consumer contracts package, so a cosmetic UI change bumps a schema Trading_agent is pinned to. `Quote` moving **in** and `ApiState` moving **out** are the same correction. Move it to `news_agent/ui/state.py` and drop it from `_REGISTRY` (`schemas.py:195`), `contracts/__init__.py:9-13`, and the `__all__`. `tests/test_contracts.py:141` and `tests/test_ui_state.py` must be updated together. **Keep this out of steps 0–7** — it is a separate blast radius.

### Step 9 (housekeeping, separate PR) — One definition of the legacy wire contract (D29)
Keep `_LEGACY_KEYS` in `contracts/schemas.py` as the single tuple and have `models.Headline.to_dict` build from it (`{k: _to_jsonable(getattr(self, k)) for k in _LEGACY_KEYS}`, importing the tuple rather than re-listing the 11 keys). Then either delete `NewsItem.to_legacy_dict` (`schemas.py:102`, zero production callers) or make `export.py` its sole caller once `pipeline.py` is reordered so signals run before export at `:110`. Keep the `tests/test_contracts.py:28` cross-check as the guard — it is what makes the divergence loud today. Depends on **Q3**.

---

## 7. Test plan

Test-first. Each test below must **fail before** the corresponding step and **pass after**.

| Defect | New test (file) | Assertion | Fixtures to reuse |
|---|---|---|---|
| D1 | `tests/test_data.py::test_validate_symbol_does_not_cache_transient_failure` | With `FINNHUB_API_KEY` set and `_fake_httpx` queued `[_FakeResp(429), _FakeResp(payload={"c": 101.5})]`, the first `validate_symbol("AAPL")` is `False` and the second is **`True`** (today it stays `False`). | `isolated_env` autouse (`test_data.py:25`), `_fake_httpx`, `_FakeResp` (`:44`) |
| D1 | `tests/test_data.py::test_validate_symbol_caches_not_found` | Finnhub `{"c": 0}` twice; second call issues **no** HTTP request — `not_found` is definitive and stays cached. | same |
| D2 | `tests/test_data.py::test_quote_result_distinguishes_causes` | `status == "no_provider"` with no keys; `"provider_error"` on HTTP 429; `"not_found"` on `c=0`; `"ok"` with `source == "finnhub"`, `level == "tick"`, `delay_minutes == 0` on a good payload. | `isolated_env`, `_fake_httpx` |
| D2 | `tests/test_monitor_service.py::test_price_stage_bumps_degradation` | A `snapshot_fn` returning `{}` for a non-empty universe on three consecutive ticks fires the "Monitor degraded" alert. | existing `MonitorService` harness and fake store in `test_monitor_service.py` |
| D3 | `tests/test_data.py::test_get_fx_quote_carries_bar_date` | `_FakeTicker` frame whose last index is 4 days old → `as_of` equals that date, `level == "close"`, `delay_minutes is None`, and a warning is logged. | `_FakeTicker`, `_fake_yf` (`test_data.py:~140`), `yahoo_frame` (`:154`) |
| D3 | `tests/test_data.py::test_get_fx_rate_shim_unchanged` | `get_fx_rate` still returns the bare float — proves the shim. | same |
| **D4** | `tests/test_replay.py::test_fx_entry_bar_is_not_before_creation` | Build a frame with `tz="Europe/London"` (mirror `yahoo_frame`'s `tz=` kwarg, `test_data.py:154`). Grade an idea created **22:00 ET**. Assert the selected entry bar's UTC start is **≥** `created_at`. Fails today: it selects a bar opening 19:00 ET the prior day. | `test_replay.py` frame builders; `yahoo_frame` pattern for tz-aware index |
| D4 | `tests/test_replay.py::test_equity_grading_unchanged_by_tz_fix` | Same scenario with `tz="America/New_York"` → identical outcome to today. Regression guard. | same |
| D4 | `tests/test_data.py::test_get_daily_bars_preserves_index_tz` | `yahoo_frame` built with `tz="Europe/London"` → `bars.index.tz` is preserved. Pins the contract `daily.py:26-27` omits; `test_data.py:172` asserts only `DatetimeIndex`-ness. | `yahoo_frame(n, tz=...)` — parametrize the existing helper |
| **D5** | `tests/test_storage_taxonomy.py::test_old_row_still_deserializes` | Insert a row with the *pre-migration* 15 columns via raw SQL, then `recent_opportunities()` returns an `Opportunity` with `entry_level == "unknown"` and raises nothing. | `RecordStore` on `tmp_path` (existing pattern at `test_storage_taxonomy.py:44`) |
| D5 | `tests/test_storage_taxonomy.py::test_new_fields_round_trip` | Save an `Opportunity` carrying `entry_source="finnhub"`, read it back, assert the value survives. Fails today — silently dropped at `storage.py:236`. | same |
| D5 | `tests/test_ui_state.py::test_opportunities_panel_not_silently_empty` | With one valid stored row, `build_api_state(...).opportunities` is non-empty — guards against `_safe` (`state.py:77`) masking a future contract break. | existing `test_ui_state.py` store fixture |
| D6 | `tests/test_config.py` (**new file**) `::test_load_dotenv_handles_bom` | Write a `tmp_path/.env` starting with `\ufeff` and monkeypatch `PROJECT_ROOT`; assert the first key lands under its clean name. | `tmp_path`, `monkeypatch` |
| D7 | `tests/test_storage_taxonomy.py::test_since_days_excludes_older_same_day` | Insert rows at cutoff-day 00:05 and 23:00; assert only rows strictly newer than the cutoff **instant** are returned. | same store fixture |
| Contract | `tests/test_contracts.py::test_quote_price_iff_ok` | `Quote(status="ok", price=None)` raises `ValueError`; `Quote(status="provider_error", price=1.0)` raises; a valid `ok` round-trips through `to_dict`/`from_dict`. | mirror `test_opportunity_roundtrip` (`:72`) and `test_opportunity_rejects_bad_enums` (`:83`) |
| Contract | `tests/test_contracts.py::test_quote_enum_export` | `export_all()["Quote"]["properties"]["level"]["enum"] == list(DATA_LEVELS)` — proves the `_ENUM_FIELDS` wiring and that `Optional[float]` did not export as `{}`. | `sc.export_all()` (`:142`) |
| Contract (§5.1.5) | `tests/test_contracts.py::test_quote_axes_are_independent` | Both `Quote(level="close", delay_minutes=0, ...)` and `Quote(level="tick", delay_minutes=15, ...)` construct without error — pins that kind and staleness are separable. Also `Quote(..., delay_minutes=-1)` raises `ValueError`. | mirror `test_opportunity_rejects_bad_enums` (`:83`) |
| Contract (§5.1.5) | `tests/test_contracts.py::test_age_seconds_defaults_to_observed_at` | `as_of` 300 s before `observed_at` → `age_seconds() == 300.0` with **no** `now` argument and no local-clock read; `as_of=None` → `None`. | none |

### 7.1 Tests for D8–D29 (pass 2)

Same rule: each must **fail before** its step and **pass after**. Step 0's four rows come first — they are the ones that make every later row meaningful.

| Defect | New test (file) | Assertion |
|---|---|---|
| **D8** | `conftest.py::test_no_outbound_sockets` (meta) | An autouse fixture patches `httpx.get`/`httpx.post` to raise; the **full suite** passes. Fails today: `tests/test_signals_run.py:43` issues `GET https://data.alpaca.markets/v2/stocks/NVDA/snapshot`. |
| **D9** | `tests/test_conftest_hygiene.py::test_env_is_restored_between_tests` | Record `dict(os.environ)` at session start; assert at session end that `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `ALPACA_API_KEY`, `ALPACA_API_SECRET` are **absent** if they were absent at start. Fails today: all four are still set (first leak at `tests/test_macro.py:24`). Assert on **presence only** — never on a value. |
| **D24** | `tests/test_conftest_hygiene.py::test_no_sibling_test_imports` | No file under `tests/` contains `from tests.test_` or `import conftest`. Nine sites fail today. |
| **D22** | `tests/test_wiring.py::test_{engine,feed,replay}_defaults_bind_real_adapters` | `monkeypatch.setattr(news_agent.data.quotes, "get_quote", probe)` (and `daily.get_daily_bars`/`compute_atr`, `fx.get_fx_rate`), then call `build_opportunities(items)` / `feed.snapshot_prices(["NVDA","EURUSD"])` / `run_backtest(store)` with **no** `fn` kwargs; assert each probe fired with the expected single positional symbol. The fallback imports are call-time, so patching the source module suffices. |
| **D23** | `tests/test_replay_run.py` (**new file**) | Save one equity and one `EURUSD` Opportunity into a `tmp_path` store, call `run_backtest(store, bars_fn=..., days=30)`, assert (a) the FX symbol was requested as `EURUSD=X` and the equity bare, (b) `bars_fn` called once per distinct symbol (cache), (c) the `BacktestReport` fields, (d) a `None` frame → `n_no_data > 0` without raising. Plus a direct round-trip on `opportunities_since_days` asserting the `(Opportunity, created_at)` tuple shape. |
| **D20** | `tests/test_contracts.py::test_optional_enum_export_allows_null` | `None in export_all()["NewsItem"]["properties"]["direction"]["enum"]`. Fails today. |
| **D21** | `tests/test_contracts.py::test_pep604_union_exports_type` | `_json_type(str \| None) == {"type": ["string", "null"]}`. Returns `{}` today. |
| **D10** | `tests/test_ui_state.py::test_opportunity_carries_created_at` | A stored row survives `recent_opportunities` **with** its `created_at`, and `build_api_state(...).opportunities[0]` contains it. Dropped at `storage.py:262` today. |
| **D11** | `tests/test_storage_taxonomy.py::test_news_items_round_trip` | `save_news_items([item])` then `news_items_by_url((item.url,))` returns a `NewsItem` whose `sentiment`/`direction`/`thesis` survive; a row with an out-of-vocabulary `direction` returns `[]` with a warning, not an exception. |
| **D12** | `tests/test_monitor_feed.py::test_move_dropped_on_provenance_mismatch` | Baseline observation `(level="close", source="alpaca")` vs current `(level="tick", source="alpaca")` at +3% → **no** `Move`, one warning. Same pair with matching provenance → one `Move`. |
| **D13** | `tests/test_sessions.py::test_session_instance_stable_across_utc_midnight` | UTC `2026-11-18T23:30` and `2026-11-19T00:00` (both ET afterhours, EST) yield the **same** key. Differ today. Add the EDT counterpart as a regression guard. |
| **D14** | `tests/test_cotrigger.py::test_age_recomputed_from_published` | An item with `published` 114 min ago but a frozen `age_hours=1.48` and a 90-min window produces **no** alert. Fires today. Plus `::test_undated_item_skipped_by_default` and `::test_undated_item_admitted_when_allow_undated`. |
| **D15** | `tests/test_monitor_service.py::test_items_cache_survives_restart` | Tick once with items, rebuild `MonitorService` from the same store, tick again **before** the news cadence elapses, and assert the co-trigger still sees the cached story. |
| **D16** | `tests/test_monitor_service.py::test_snapshot_budget_bounds_the_tick` | A `snapshot_fn` that sleeps past `cadence*0.5` → the tick returns `snaps == {}`, logs a warning, and `_bump`s `"prices"`; the loop reaches the next `_stop` check. |
| **D17** | `tests/test_signals_engine.py::test_keyword_weights_do_not_decide_direction` | Two NVDA items, sentiments +0.8/−0.8, `weight_source="keyword"` with scores 2.0 and 10.0 → `report["no_consensus"]`, **no** Opportunity. Emits a SHORT today. Plus `::test_zero_score_is_not_default_weight` (score `0.0` weighs 0.0, not 5.0). |
| **D18** | `tests/test_contracts.py::test_firewall_verdict_vocabulary` | `Opportunity(firewall="veto:x", ...)` raises; `"pass"` and `"clamped:STOP_CLAMPED"` construct; `firewall_codes` round-trips through `to_dict`/`from_dict`. Plus `tests/test_firewall.py::test_codes_reach_the_record`. |
| **D19** | `tests/test_ui_state.py::test_section_error_is_reported` | A store whose `recent_opportunities` raises → `ApiState.opportunities == ()` **and** `"opportunities" in ApiState.section_errors`. Today the second half has nowhere to live. |
| **D25** | `tests/test_firewall.py::test_levels_source_survives_vet` | A `Candidate` with `levels_source="fallback_pct"` produces an `Opportunity` carrying it; the CLI/alert renderer appends `" (pct)"`. Dropped today. |
| **D26** | `tests/test_data.py::test_is_fx_pair` (**parametrized, none exists today**) | `True` for a representative sample of `_PAIRS` plus `"eur/usd"` and `" usdjpy "`; `False` for `""`, `None`, `"FAKEXY"`, `"EURUS"`, `"USDUSD"`, `"NOKDKK"`, and `"EURUSD=X"` — pinning that `is_fx_pair` does **not** strip the Yahoo suffix while `get_fx_rate` does. Pure function, no monkeypatching. |
| **D27** | `tests/test_monitor_feed.py::test_implausible_move_is_dropped` | Baseline 200.0, current 0.01 → **no** `Move`, one warning. Emits −100% today. Plus `::test_baseline_not_seeded_from_outlier`. |
| **D28** | `tests/test_monitor_feed.py::test_snapshot_at_is_per_symbol` | A `quote_fn` that advances an injected clock per call → the two snapshots carry **different** `at` values. Identical today. |
| **D29** | `tests/test_contracts.py::test_legacy_keys_single_source` | `Headline.to_dict()` keys are built from `_LEGACY_KEYS` (mutate the tuple in a monkeypatched copy → both shapes move together). Keep the literal set-equality assertions at `test_contracts.py:28` / `test_ingest.py:35` / `test_analyze.py:87` / `test_storage_export.py:58` — see §9.3, consolidating **those** would weaken the tests. |

Command to drive the loop:

```bash
.venv/Scripts/python.exe -m pytest tests/test_data.py tests/test_contracts.py -x -q
```

---

## 8. Migration hazards

| # | Hazard | Detail | Mitigation |
|---|---|---|---|
| H1 | **Live on-disk state has no version marker** | `agent_state['monitor']` currently holds a bare `dict[str, float]` baseline (`storage.py:441`, `service.py:276-290`). `state_set`/`state_get` are an untyped, unversioned JSON blob with no migration hook. | Do **not** change the baseline's shape in this restructure. If a later step needs `dict[str, PriceSnapshot]`, add a `"schema": 2` key and read both shapes. |
| H2 | **`MonitorService.run()` restores state unguarded** | `service.py:173-176`: `state_get`'s `json.loads` and four `_parse` calls run outside any try/except, before the tick loop's error handling exists. `_parse` (`service.py:38`) has no exception handling at all — an unreadable value aborts the monitor before the first tick. By contrast `Notifier.restore_state` (`notify.py:79`), `CoTrigger.restore_state`, and `TaskBoard.restore_state` all guard their parses. | Wrap the baseline and cursor restore in a try/except before touching persisted state shapes. |
| H3 | **Old `opportunities` rows** | See D5. Verified: required new fields raise `TypeError` on read while writes silently succeed. | Defaults on every new contract field + `try/ALTER/except` migration, copying `storage.py:146-151`. |
| **H4** | **Legacy Trading_agent export contract is already broken — CONFIRMED high in pass 2, and it produces a wrong trade idea, not merely silence** | `../Trading_agent/trading_agent/config.py:112` hardcodes `D:\Quant\News_agent\news-agent\output` — the old **hyphenated** prototype directory. Verified on disk: it holds only `.gnews_cache.json` and `news_2026-07-13.html`, nothing matching `glob("news_*.json")`; the live exporter writes to `News_agent/output` (`export.py:19-27`), which holds `news_2026-08-29.json` and `news_2026-09-02.json`. `grep` confirms `news_output_dir` has **no** env override and one consumer, `premarket/contrarian.py:133`. So `find_latest_export` → `None`, `compute_heat` → `{}`, and heat is `0.0` for every symbol unless `FINNHUB_API_KEY` is set. **The escalation:** with heat pinned at 0 the two "hot" branches of `classify()` are unreachable and every modest gap-up on volume falls into `quiet_strength` (`contrarian.py:100-107`), which returns `tradeable=True` with the rationale *"Up X% pre-market on volume with no news heat — quiet accumulation"* — a wrong, news-asserting trade idea generated **because** the news file was never read. Separately, `output/news_2026-09-02.json` is 2 bytes (`[]`). | **A hazard, not a step in this restructure** — the fix is a one-line default in *another repo*, and this document must not entangle a market-data change with a cross-project path fix. Raise it as **Q3**, and make the miss visible rather than log-only: record the resolved export path and a `news_export_found` flag on the frozen `PremarketReport` so a zeroed news term shows up in the report the operator reads. `find_latest_export` keeps its fail-open shape. See also **D29** for the second half of this boundary. |
| H5 | **`.env` requirements** | See D6. On this machine: BOM present, no `FINNHUB_API_KEY`, Alpaca secret under the legacy name, `.env.example` documents zero market-data vars. Three divergent credential-resolution paths exist: `config.Config` (eager `os.environ.get` at dataclass construction, `config.py:84`), `quotes._env` (lazy, with fallback names, `quotes.py:33`), and `macro/calendar.py:29` (lazy, **no** fallback support). | Step 6. Do not consolidate the three paths in the same change — that is its own refactor. |
| H6 | **`json_schema` cannot express the new invariants** | The exporter cannot express numeric ranges, string formats, or cross-field invariants. `Quote`'s "price iff ok" rule lives only in `__post_init__`. **Two things once filed here are now defects, not limitations:** the PEP-604 fallthrough (**D21**) and the null-excluding enum overlay (**D20**), both fixed in step 1 — the difference is that those make the exporter *contradict* the producer, whereas under-constraining is what "minimal" means (§9.3). | Accept the rest. Document the invariant in the docstring; the dataclass is the enforcement point, the JSON Schema is advisory. |
| H7 | **Four threads, one bare SQLite file** | `storage.py:142` opens with no `journal_mode=WAL`, no `busy_timeout`, no `timeout=`. `service.py:102,120,139,147` open three `Ledger`s plus a `RecordStore` from worker threads. `service.py:205` explicitly names "sqlite lock contention" as an expected, swallowed failure. | Adding columns does not worsen this, but any step that increases write frequency should first add `PRAGMA journal_mode=WAL` and a `busy_timeout`. |
| H8 | **Frozen dataclasses are constructed positionally in tests** | `PriceSnapshot` at `tests/test_monitor_service.py:138,267,280`. | Append defaulted fields only; never reorder. |
| H9 | **`Opportunity.__post_init__` re-validates on every read** | `schemas.py:129-133` enforces `stop < entry_ref < target` on every `from_dict`, so the read path re-validates geometry written by a possibly different code version. | Do not tighten these invariants in this change. |
| H10 | **`_ENUM_FIELDS` is a flat, contract-wide namespace keyed by bare field name** | `json_schema` (`schemas.py:230-231`) applies an enum to *any* field called `level` or `status` in *any* registered contract. Re-verified in pass 2 and **explicitly refuted as a present-tense defect** (§9.3): the only name shared by two contracts is `direction`, and both legitimately want `DIRECTIONS`. No existing contract declares `status`, `level`, `source`, `as_of` or `detail`, so adding them is safe **now**. | Before adding a `status`/`level` field to a second contract, give it a distinct name (the file already does this with `asset` vs `asset_class`, `preset` vs `aggressiveness_preset`). Steps 4c and 5b add `weight_source` and `SESSIONS` — keep both names unique. |
| **H11** | **The suite is not hermetic and its collection is fragile** | See **D8**, **D9**, **D24** in §3.0/§3.1. A live credentialed call, process-wide `.env` leakage that `monkeypatch` cannot undo, and nine cross-test-module imports whose failure aborts collection with **zero** tests run. | **Step 0, before any production edit.** A green suite is the only evidence this restructure is non-breaking, and today "green" partly means "the network happened to answer". |
| **H12** | **Two staleness fixes land in the same file region and can silently cancel** | D14 (recompute co-trigger age from `published`) and D15 (persist `_items_cache`) both change what the co-trigger believes about age. Persisting a cache that still carries frozen `age_hours` values reintroduces D14 in a more durable form. | Land **step 5c before step 5e**, and make the rehydrated `CachedItem` derive `age_hours` from `published` — never store the number. |

---

## 9. Explicitly out of scope

### 9.1 Rejected Webull patterns (do not relitigate)

Every verdict below survived contact with the real binaries (§4.1) and is unchanged; §4.3 carries the citations.

| Rejected | Why |
|---|---|
| 19-plugin DLL system with string-IID service locator | Solves separately-compiled C++ binaries across teams. Python has imports; News_agent is one package in one process. |
| Three transports (gRPC + MQTT + REST) | Alerts-only on a 5–60 minute cadence (`sessions.py:21-27`). The existing reconnect state machine (`monitor/backoff.py:26`) already has zero production callers. |
| CEF webview | Native Qt widgets are in place and working (`ui/main_window.py`). |
| `.rcc` resource bundles, region-variant layouts | No i18n or theming requirement. |

### 9.2 Deferred work

**Transferable Webull patterns the plan notes but is NOT doing now.** Each is evidenced in the inspector report (provenance: §4.1); each is listed here so it is not silently lost, and none is a prerequisite for steps 1–8.

| # | Pattern | Webull evidence | Why deferred / what it would fix here |
|---|---|---|---|
| W1 | **Push maintains the set; a snapshot fills only the delta** | `QuotesInfoModel::mqtt size: 43 17 …` then `updateMqttAndRoll mRollTickerList size: 60 needRefreshQuoteList: 8`, then `0` on subsequent no-op changes | News_agent has no push transport, so there is no set to maintain. Relevant only if `snapshot_prices` ever stops re-fetching the whole universe every tick. |
| W2 | **One subscription registry** — a single object owns the live interest set with refcounts; nothing else touches the wire | `WBTickerIdsManager` (`wbplugins/stockstore.dll`) exposes `subscribeStockQuote/Option/Warrant/Futures/Bonds/Forex/EventQuote(tagMqttSubArguments&)` + `resubscribeQuoteList`; no other component talks to the broker | `_universe` (`service.py:481`) is already the de-facto registry but is recomputed per tick rather than owned. Refactor only alongside W1. |
| W3 | **Version-token revalidation instead of TTLs** — echo the last `version`, get an empty body if unchanged | router config `version=0` → `ver "1714355849504"`, next poll returns `router size: 0`; screener `version: 1752630600310`; icons `?version=255` | Directly applicable to `_items_cache` (`service.py:73`) and any future config document. Not applicable to quotes, which have no version token. |
| W4 | **Server-or-file clock as the staleness reference, never local `time.time()`** | `WBHeaders::setOffsetTimestamps(qint64, qint64)`; `[diff time]: server and client time is diff for 30s above`; persisted in `cache/desktop_diff_time.cache` | **Partially adopted already:** `Quote.age_seconds()` defaults to `observed_at`, not `utcnow()` (§5.2). The full version — measure and persist a provider-clock offset — is deferred; revisit if `as_of` ages start reading negative. |
| W5 | **Seed the cache at install** so the app works before its first round-trip | `D:/Webull/Webull Desktop/cache/` ships `rule.json`, `screener/stockscreenerconfig.json` (479 KB), `portfoliosstore/*.data` dated 2024-02-27 — well before the 2026 build; the runtime cache is a separate AppData dir | Would remove the first-run empty-UI state. Orthogonal to market data; do it when the packaging story is decided. |
| W6 | **Visibility / focus gating** — poll and subscribe only for what is on screen or armed | `WatchlistsComponent::unmqtt return, isVisible: true mMqttFlag: false`; `WBPortfolioMicroTrendStore::setPollFlag … final mIsPoll false`; `WBPortfolioTickerPollStore::adjustPollInterval` | Real value here: the Qt window can be hidden while `MonitorService` still polls every symbol. But gating an **alerts** product on window visibility is a behaviour change that could silence alerts — needs its own decision, not a side effect of this restructure. |
| W7 | **Structured log tags** — every line stamped `[tid:N ts]=>[tag] message` | This entire analysis was possible because the log carries 123 `[datalevel]`, 95 `[askbid]`, 69 `[packinfo]` lines | Cheapest item on the list: a `logging.Filter` stamping a component tag. Adopt opportunistically; it would make the `"prices"` degradation stage (step 3) far easier to audit. |

Local backlog. **Five entries were promoted out of this list by pass 2** and are now scheduled work: the snapshot budget → `D16`/step 3; `baseline_key` → `D13`/step 5b; `_items_cache` persistence → `D15`/step 5e; `is_fx_pair` narrowing → `D26`/step 5d; and *true concurrency* for `snapshot_prices`, which is explicitly **not** adopted — D16 bounds the stage rather than parallelising it. What remains deferred:

- **Concurrency** for `snapshot_prices` (as opposed to the D16 budget). Note two premises that pass 2 refuted and that must not be restated: yfinance 1.7.0 defaults `timeout=30` across its HTTP layer, so those calls are *not* untimed; and the universe is 7 symbols today with `WATCH` dropped after `STALE_DAYS=7`, so it is not unbounded.
- Making the price stage **interruptible mid-symbol** — step 3 bounds how long an uninterruptible snapshot can run, but `request_stop()` still cannot abort one in flight.
- A US market-holiday / half-day calendar for `market_session` (`sessions.py:32-51`).
- Removing dead code: `sweep_atr_multipliers`, `submit_shadow_orders`, `run_with_reconnect` (O6).
- SSRF/`net.py` hardening (RFC 6598 gap, TOCTOU DNS, silent body truncation) — unrelated to market data.
- Consolidating the three credential-resolution paths (H5).

### 9.3 Refuted claims — do NOT reintroduce these as defects

Each was investigated and **disproven**. If a future session rediscovers one, the counter-evidence is here. **3 refutations came from pass 1 (first three rows) and 18 from pass 2; the 16 pass-2 refutations that came back with usable counter-evidence are recorded below.**

Pass 2 also returned **2 duplicates**, folded rather than numbered: *"stop/target distance is an ATR from one vendor applied to an entry from another, with no as-of on the record"* → **D10**; *"`levels_source` is dropped at the firewall so an alert cannot distinguish an ATR stop from a blind percentage"* → **D25**.

| Claim | Why it is false |
|---|---|
| "Alpaca silently substitutes a daily-bar close for a live trade price" (`quotes.py:81-84`) | The fallback introduces **no additional error**: at 06:00 ET Monday, `latestTrade.p` is *itself* Friday's last trade, so both branches return the same price. The proposed timestamp discriminator would not fix the claimed harm — the tell that the harm was misattributed. The behaviour is documented (`quotes.py:66-67`) and `get_quote`'s contract is explicitly "Last/close price" (`:91`). Labelling the level (5.3) is still worth doing; calling it a defect is not. |
| "`compute_atr` never validates index ordering" (`daily.py:68`) | The guard exists **in the producer**: `daily.py:42` does `.dropna(...).sort_index()` unconditionally, `test_data.py:173` asserts `is_monotonic_increasing`, and `compute_atr`'s docstring names the precondition ("as returned by get_daily_bars"). No code path delivers an unsorted frame — the only consumer is `engine.py:163` with the defaults bound as a unit at `engine.py:135-142`. Also: `Series.shift(1)` is positional, so the "duplicate-free" half guards nothing. |
| "Unadjusted split discontinuity is invisible because Stock Splits is projected away" (`daily.py:19`) | The premise is wrong. Yahoo's base OHLC is **already split-adjusted**; in yfinance 1.7.0 `auto_adjust` only applies the *dividend* ratio (`utils.py:506-523`). Verified live: AAPL's 4:1 (2020-08-31) shows 126.01 → 127.58 → 132.76 and NVDA's 10:1 (2024-06-10) shows 119.77 → 120.37 → 121.77 — no discontinuity. Independently, `Firewall.STOP_PCT_BOUNDS` (`firewall.py:69-74`) hard-caps stop distance at 10% of entry, so an "absurdly wide stop" cannot be emitted anyway. |
| *(pass 2)* "FX 'current price' is a daily bar close, so the 0.5% threshold cannot detect an intraday move and fires the whole day's move at bar rollover" | **Refuted empirically against the live provider** using the project `.venv` (yfinance 1.7.0). Yahoo emits an **in-progress** bar for the current day: two `EURUSD=X` samples 70 s apart on 2026-09-02 both had last index `2026-09-02 00:00:00+01:00` with Close `1.15848…` then `1.15861…`, High/Low spanning the day so far. So baseline and current are **not** identical and the threshold does work off a moving value; and the new bar's first close equals the current rate, so rollover introduces **no** jump (rollover is midnight Europe/London for `=X`, i.e. 19:00 ET, not a US boundary). This is the same correction already recorded at §3 D3 as "must not be restated". The narrower residual — `fx.py:49` never reads `df.index[-1]`, so a **mid-week frozen** series is indistinguishable from a live one — **is** D3, and it produces **silence**, never a false alert. |
| *(pass 2)* "`_ENUM_FIELDS` keys on bare field names globally, so a new record inherits an unrelated vocabulary" | Every field across all six `_REGISTRY` classes was enumerated: the only name shared by two contracts is `direction` (`NewsItem` and `Opportunity`), and both legitimately want `DIRECTIONS`. `kind` is `MacroEvent`-only, `preset` `Opportunity`-only, `asset_class` `NewsItem`-only, `aggressiveness_preset` `Directive`-only — the naming discipline is already being practised deliberately. The `FeedSource.kind` scenario requires promoting `sources.FeedSource` into `_REGISTRY`; it is not there, and `json_schema` is only ever reached through `export_all`'s iteration over `_REGISTRY` (`contracts/export.py:20` is the sole production caller). **Design-fragility note (H10), not a defect.** |
| *(pass 2)* "Array and object properties export with no `items`/`properties`" | Structurally accurate — `NewsItem.affects` exports as `{"type":"array"}` — but under-constraining nested shapes is the exporter's **stated** scope (`json_schema`'s docstring at `schemas.py:224`: "A minimal JSON Schema"), and H6 already records it as accepted: the dataclass is the enforcement point, the JSON Schema advisory. The distinction from **D20** is load-bearing: D20's schema *rejects* a record the producer legally emits (a contradiction); this one merely *accepts* more than the producer emits, which is what "minimal" means. There is also nothing to export — `affects`/`alternates` are annotated `tuple[dict, ...]`, so the `{ticker, channel}` shape exists only in a comment. The `CHANNELS` invariant is enforced at `NewsItem.__post_init__` and pinned by `test_contracts.py:57`. |
| *(pass 2)* "`entry_ref` and `atr` come from different vendors and the firewall's clamp silently converts the nonsense into a well-formed 'clamped' Opportunity" | The two-plane observation is true (that is **D10**), but the **firewall** half is refuted four ways. (1) Clamping is the documented contract, not an oversight (`firewall.py:9-12`). (2) It is **not silent**: the pre-clamp audit trail survives in `Decision.detail` (`firewall.py:133`, e.g. "stop distance 18 → 5"), `engine.py:180-181` pushes `decision.to_dict()` into `report["clamps"]`, and `signals/run.py:69` writes that into the dated artifact; the verdict string reaches the alert (`service.py:381`), the CLI (`cli.py:52`) and a dedicated Qt column (`main_window.py:323`). (3) The rendering claim is overstated — the Qt *colour* is the shared neutral, the *text* is the full `clamped:STOP_CLAMPED+RR_CLAMPED` (that colour gap is **D18**). (4) The named downstream consumer does not exist: `submit_shadow_orders` has no production caller. The trigger is also speculative — Yahoo's base OHLC is already split-adjusted — and the negative-stop variant is caught upstream at `sltp.py:83` into `report["bad_levels"]`. |
| *(pass 2)* "An adverse overnight gap through the stop is graded `r_multiple 0.0` instead of −1" | The behaviour reproduces exactly but is **deliberate, documented and test-pinned**. `tests/test_replay.py:136-143` is literally `test_instant_stop_on_entry_gap_is_zero_r`, asserting `exit_price == 96.0` and `r_multiple == 0.0` with the comment "entered and cut at open" — the specified semantics of the module's entry model (`replay.py:5-6`: enter at the **next** trading day's open). You were never filled at `entry_ref`; you were filled at 92 and cut at 92, so zero was risked. The docstring's "a full stop-out is exactly −1 unless a gap made it worse" governs gaps **after** the entry bar, pinned separately at `test_replay.py:62-70` (r = −1.5). The guard claim is **backwards**: `PASS_MIN_AVG_RR = 0.0`, `report_passes` needs `avg_rr > 0.0` (so 0.0 fails to promote) and `report_fails` triggers on `avg_rr <= 0.0` (so 0.0 actively **demotes**). |
| *(pass 2)* "`Opportunity.from_dict` reconstitutes DB rows without the firewall, evading the sole-factory invariant" | Mechanically true (`storage.py:262`/`:281` rehydrate via `from_dict`, which `test_firewall.py:186-197` allowlists) but **no reachable production path feeds it foreign data**. The `opportunities` table has exactly one writer, `save_opportunities`, whose input is `Decision.opportunity` objects from `Firewall.vet`; `grep '.from_dict('` inside `news_agent/` finds only `storage.py:262`, `:281` and `:415`. The stated failure needs a hand-edited or corrupted local SQLite row. Round-trip rehydration is the documented purpose of `_Contract`, and `__post_init__` deliberately re-checks the **coherence** invariants, not the firewall's tunable bounds — which would otherwise reject legitimate historical rows after `MIN_SCORE_LONG` or `STOP_PCT_BOUNDS` is retuned. Defense-in-depth wish. |
| *(pass 2, **ex-O5**)* "`sweep.py` and `replay.py` disagree on the bars-dict key for FX, so wiring them together would silently drop every FX idea" | The mismatch is factual (`replay.py:188` keys `f"{opp.symbol}=X"`; `sweep.py:73` does `bars_by_symbol.get(opp.symbol)`) but it holds on **no reachable production path**. `grep` for `sweep_atr_multipliers`, `from .sweep`, `backtest.sweep` finds one importer outside the module: `tests/test_sweep.py`. Nothing in `cli.py`, `ui/`, `monitor/service.py` or `autonomy/` touches it, and `bars_by_symbol` is a **caller-supplied** argument whose keying is the caller's contract — no caller exists to violate it. `frames` is a function-local `replay.py` never returns. The claim's own wording ("*would* silently drop", "the obvious integration") concedes it is hypothetical. **Retired from §3.2; step 5 still aligns the key as a free cleanup.** |
| *(pass 2)* "Three incompatible httpx-faking conventions, including two different classes both named `_FakeResp`" | Facts check out (`test_data.py:44` uses `status_code` + `json()`; `test_providers.py:41` uses `raise_for_status()` + `json()`) but both are **file-private** — neither is ever imported anywhere, so no coupling exists and nothing is broken. The "three conventions" count is inflated to two: `test_macro.py:34`'s `monkeypatch.setattr(cal.httpx, "get", …)` mutates the `httpx` module object itself, mechanically identical to `test_providers.py:60`. And the stated harm is backwards — a consolidated double missing `status_code` raises `AttributeError` immediately, which is loud. A hypothetical cost of a refactor nobody performed. |
| *(pass 2)* "The legacy `Headline` key contract is duplicated verbatim in four places with no single source of truth" | The duplication is real (`test_contracts.py:16-17`, `test_ingest.py:35-36`, `test_analyze.py:87-89`, `test_storage_export.py:58-60`) but the impact is **inverted**: all four assert set **equality**, not membership, so changing `_LEGACY_KEYS` or `Headline.to_dict` fails all three literal copies immediately and loudly. Spelling the key set out literally in a contract test is also deliberate — importing `schemas._LEGACY_KEYS` would make the assertion tautological and lose the ability to catch a bad edit to the contract at all. At most a DRY nit; consolidating it would **weaken** the tests. (The genuine residue — a *dead second production definition* — is **D29**, which is a different claim.) |
| *(pass 2)* "FIRST-RUN BREAK: every stored `Opportunity` fails to deserialize the moment a required provenance field lands" | Accurate about the mechanics but **not reachable**, because the edit it presumes is the one this plan forbids. `Opportunity` has 14 fields today and the round-trip is clean; `entry_as_of`/`entry_source` exist nowhere in the repo. Step 4 item 1 says in terms: "Defaults are **mandatory**". Every part of its proposed fix is already a planned step — defaults (4.1), the `try/ALTER/except` loop (4.2), the tuple/INSERT/ON CONFLICT update (4.3). It is a verbatim restatement of **D5**; promoting it would create a second work item competing with step 4. |
| *(pass 2)* "FIRST-RUN BREAK: the persisted baseline is a `dict[str, float]` with no version marker and the state restore is unguarded" | Gated on a change **H1 forbids** ("Do *not* change the baseline's shape in this restructure"), and no step performs it — step 3 wraps the snapshot call and adds a `_bump`; `baseline.setdefault(sym, snap.price)` stays a float unless the H1 `"schema": 2` guard is written first. The cited cascade is also factually wrong: `run()`'s handler (`service.py:200-207`) increments `failures["tick"]` and calls `log.exception`, but **never** `_bump`, which is the sole emitter of `monitor_degraded` — a repeating tick failure is logged forever and never notifies. The residual (`_parse` at `service.py:37-38` has no guard) is true but not production-reachable: `MonitorService` is the only writer of `agent_state["monitor"]` and every value it writes is parseable. **Already registered as H1 + H2.** |
| *(pass 2)* "No Webull evidence exists anywhere in News_agent; the three workspace references are unbuilt stubs" | The grep was scoped to `D:/Quant`, which by construction cannot contain it — §4.1 says so explicitly. Re-checked directly: `D:/Webull/Webull Desktop` exists with `Webull Desktop.exe` and the Qt5 DLL set; `wbplugins/` contains `accountbar.dll`, `chartsui.dll`, `marketstore.dll`, `papertrade.dll` and more; `cache/` contains `rule.json`, `screener/`, `portfoliosstore/`, `msgcenter/` — exactly the §4.1 evidence table. The three Trading_agent references **are** stubs, which is a correct observation about *Trading_agent* and establishes nothing about this plan. |
| *(pass 2, out of scope)* "`parseRouterConfigInfo` reads `pollInterval` uninitialised" (Webull) | Closed-source Qt/C++ binary; no fix can land in News_agent. The log evidence is genuine (`pollInterval: 60` / `0` / `140733881927136` from one call site) but the claimed consequence is **self-refuted by the same log**: the timer is driven by a different subsystem — `[mqtt service] parsePushScheduleConfig PollInterval changed 90000` → `slotPollIntervalChanged … reStartTimer`. `[global config]`'s value never reaches `mPollInterval` in 2653 lines and the units differ. The underlying phenomenon is already captured **correctly** as pattern **W3** (§9.2), not as a defect. |
| *(pass 2, out of scope)* "MQTT depth subscription is torn down and re-established 3× in 53 ms" (Webull) | Refuted by the log it is built on. The five `[askbid]` component events are real, but the claim's load is "five broker round-trips where one is needed" — and grepping the `[mqtt sub]` tag (actual wire traffic) shows only **two** type-92 sends in that window; the middle unmqtt/mqtt pair produced **no** wire message. Something is deduplicating, which is precisely the refcounted single-registry design already documented as a Webull **strength** (§9.2 W2). MQTT over TCP also does not reorder within a session. Out of scope besides: News_agent has no push transport. |
| *(pass 2, out of scope)* "The `datalevel` contract omits `userDataLevel` when anonymous, silently granting an entitlement" | **Premise wrong.** Both HKG payloads carry `"anonymous":false`, and grepping the whole log for `anonymous":true` returns **zero** hits — the key's absence correlates with pre-login vs post-login timing, not anonymity, so the reasoning was never traced. The victim is also hypothetical (it needs a consumer that reads `userDataLevel` and defaults it to 0; the real client reads `currentDataLevel`). News_agent has no entitlement concept at all. The secondary `ipDown`/`didDown` observation is accurate but is a third-party schema note with no consumer here. |
| *(pass 2, out of scope)* "A bearer-equivalent refresh credential is passed in the URL query string of the token-refresh POST" (Webull) | **The observation is TRUE** and is surfaced as the operator note in §3.0 — but it is a closed-source third-party binary, so "move the credential into the body and add the parameter to the redaction list" is a work item nobody here can execute. The in-scope analogue was checked and does not hold: `quotes.py:53` passes the Finnhub token as a query param but neither failure branch logs the URL, Alpaca uses headers, and `net.py:91,95` log URLs only for article fetches. Not a News_agent defect. |

---

## 10. Open decisions for the user

**Q1 — Should `validate_symbol` grow a third state?**
Today it is `bool`. Step 3 fixes D1 by caching only definitive answers, which is enough. A three-state return (`True` / `False` / `None`-for-undetermined) would let `analyze.py:144` distinguish "hallucinated" from "unverified", but it changes a signature four modules depend on.
**Recommended default:** keep `bool`. Ship the definitive-only cache first; revisit if `analyze.py:186`'s all-or-nothing warning proves insufficient in practice.

**Q2 — Should a stale quote be *rejected* or merely *labelled*?**
This plan labels: `Quote.level` and `as_of` are recorded, nothing is blocked. Adding a staleness gate in `engine.py` (e.g. reject `level == "close"` entries during regular hours) is a behaviour change that would suppress alerts.
**Recommended default:** label only in this restructure. Add the gate as a separate, separately-tested change once real `level` distributions are visible in the logs.

**Q3 — Fix, formalize, or sever the Trading_agent export contract?** *(now urgent — H4 was confirmed **high** in pass 2)*
`Trading_agent/config.py:112` points at the dead `news-agent/output` directory, so the legacy consumer has been receiving nothing — and pass 2 showed that zero heat does not merely suppress signals, it routes every modest gap-up into `quiet_strength` and emits a tradeable long whose rationale asserts "no news heat". Three options: (a) repoint Trading_agent at `News_agent/output` **and** surface `news_export_found` on `PremarketReport`; (b) formally declare the contract retired and delete `to_legacy_dict` (`schemas.py:102`) plus its pinning test (see step 9 / D29); (c) leave it.
**Recommended default:** (a) — a one-line default plus a report flag in Trading_agent — but **do it in a separate commit**, outside this restructure, so a market-data change is not entangled with a cross-project path fix. Do not leave it at (c): it is currently generating wrong trade ideas, not silence.

**Q4 — Move `ApiState` out of `contracts/` now or later?** (step 8, O2)
**Recommended default:** later, as its own PR. It touches `contracts/__init__.py`, `_REGISTRY`, `tests/test_contracts.py`, and `tests/test_ui_state.py` — a different blast radius from steps 1–7, and mixing them makes a bisect harder.

**Q5 — Is `"CNH"` in `_CCY` (`fx.py:18`) deliberate?**
It is a market convention, not an ISO 4217 code, and the docstring at `fx.py:22` claims the halves are "known ISO currency codes".
**Recommended default:** keep `CNH` (offshore CNY is genuinely quoted) and fix the docstring instead.

**Q6 — Should `MAX_STALE_DAYS` be 4?**
Fri close → Sun poll is the widest *normal* gap. A long weekend plus a holiday could legitimately exceed it and produce a spurious warning.
**Recommended default:** 4, warning-only (never blocking). Raise to 5 if the log proves noisy.

**Q7 — What goes in `_PAIRS`?** (step 5d, D26)
Narrowing `is_fx_pair` from a 16×16 cross-product to an explicit allowlist requires deciding *which* pairs the desk actually trades. The 256 accepted strings include unquotable ones (`USDUSD`, `NOKDKK`, `HKDMXN`) but also genuine thin crosses (`EURCNH`) that a quote-based gate would accept too, so an over-tight list silently drops real FX ideas — the failure mode of the refuted-but-instructive scenario in `D26`'s test row.
**Recommended default:** ship the **minimum viable** narrowing first — keep the structural test, add `s[:3] != s[3:]`, and restrict the quote half to the majors. That kills the degenerate self-pairs with no judgement call. Promote to a full `_PAIRS` frozenset only once the log shows which crosses actually appear. Keep `USDJPY` and `EURUSD` accepted either way — `tests/test_analyze.py:99-110` pins them.

**Q8 — Should step 0 block everything, or run in parallel?**
Step 0 touches only `conftest.py` and `tests/`, so it cannot break production, and it is the precondition for trusting every later step's "suite green" claim (H11).
**Recommended default:** block. Land step 0 as its own commit before step 1. If that is unacceptable, the **minimum** is D8 + D9 — the credential findings — before anything else.
