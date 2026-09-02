"""W2-D1 [FABLE]: monitor service loop — fake clock, cadences, persistence."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from news_agent.contracts.schemas import MacroEvent, NewsItem
from news_agent.monitor.cotrigger import CoTrigger
from news_agent.monitor.notify import Notifier
from news_agent.monitor.service import MonitorService
from news_agent.storage import RecordStore


class FakeClock:
    """now_fn + fake async sleep that advances virtual time."""

    def __init__(self, start: datetime):
        self.now = start
        self.sleeps: list[float] = []

    def now_fn(self) -> datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)
        await asyncio.sleep(0)      # yield so other tasks (stop) can run


def utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


def news_item(symbol="NVDA", age=0.2):
    return NewsItem(title=f"{symbol} story", url=f"https://x/{symbol}",
                    vendor="R", section="Markets", published=None,
                    age_hours=age, score=8.0, tickers=(symbol,))


def make_service(tmp_path, clock, *, refresh=None, calendar=None, geo=None,
                 prices=None, sent=None, db="m.db", notifier_throttle=0,
                 **kw):
    store = RecordStore(tmp_path / db)
    sent = sent if sent is not None else []
    svc = MonitorService(
        store=store,
        notifier=Notifier(sink=sent.append, throttle_minutes=notifier_throttle,
                          now_fn=clock.now_fn),
        cotrigger=CoTrigger(now_fn=clock.now_fn),
        now_fn=clock.now_fn, sleep=clock.sleep,
        refresh_news_fn=refresh or (lambda: ([], [])),
        calendar_fn=calendar or (lambda start, end: []),
        geo_fn=geo or (lambda items: []),
        snapshot_fn=prices or (lambda symbols: {}),
        **kw)
    return svc, store, sent


# --- cadence -----------------------------------------------------------------

def test_cadence_follows_session(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))          # Friday 10:00 ET, regular
    svc, store, _ = make_service(tmp_path, clock)
    asyncio.run(svc.run(max_ticks=2))
    assert clock.sleeps[0] == 5 * 60                # regular cadence

    clock2 = FakeClock(utc(2026, 9, 3, 3))          # Wed 23:00 ET, overnight
    svc2, _, _ = make_service(tmp_path, clock2, db="m2.db")
    asyncio.run(svc2.run(max_ticks=2))
    assert clock2.sleeps[0] == 30 * 60


def test_macro_high_alert_tightens_cadence(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))
    nfp = MacroEvent(when="2026-09-04T14:30:00+00:00", country="US",
                     event="NFP", importance="high", consensus=180.0,
                     previous=None, actual=None, kind="scheduled")
    svc, _, _ = make_service(tmp_path, clock, calendar=lambda s, e: [nfp])
    asyncio.run(svc.run(max_ticks=2))
    assert clock.sleeps[0] == 2.5 * 60              # halved from 5m


# --- news refresh scheduling -------------------------------------------------

def test_news_refresh_only_when_due(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))
    calls = []

    def refresh():
        calls.append(clock.now)
        return ([], [])

    svc, _, _ = make_service(tmp_path, clock, refresh=refresh,
                             news_refresh_minutes=30.0)
    asyncio.run(svc.run(max_ticks=4))               # 4 ticks x 5m = 20m span
    assert len(calls) == 1                          # only the first was due

    # ...but across 40 virtual minutes a second refresh fires
    clock2 = FakeClock(utc(2026, 9, 4, 14))
    calls2 = []
    svc2, _, _ = make_service(tmp_path, clock2, db="m2.db",
                              refresh=lambda: calls2.append(clock2.now) or ([], []),
                              news_refresh_minutes=30.0)
    asyncio.run(svc2.run(max_ticks=8))
    assert len(calls2) == 2


def test_refresh_state_survives_restart(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))
    calls = []
    svc, store, _ = make_service(tmp_path, clock,
                                 refresh=lambda: calls.append(1) or ([], []),
                                 news_refresh_minutes=30.0)
    asyncio.run(svc.run(max_ticks=1))
    assert len(calls) == 1
    store.close()

    # new service instance on the same DB two minutes later: not due yet
    clock.now += timedelta(minutes=2)
    svc2, store2, _ = make_service(tmp_path, clock,
                                   refresh=lambda: calls.append(2) or ([], []),
                                   news_refresh_minutes=30.0)
    asyncio.run(svc2.run(max_ticks=1))
    assert len(calls) == 1                          # restart didn't re-fire


# --- alerts ------------------------------------------------------------------

def test_cotrigger_alert_dispatched(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))
    from news_agent.monitor.feed import PriceSnapshot

    ticks = {"n": 0}

    def prices(symbols):
        ticks["n"] += 1
        price = 100.0 if ticks["n"] == 1 else 104.0     # +4% on tick 2
        return {"NVDA": PriceSnapshot("NVDA", price, "equity",
                                      clock.now.isoformat())}

    svc, store, sent = make_service(
        tmp_path, clock, prices=prices,
        refresh=lambda: ([news_item("NVDA")], []),
        news_refresh_minutes=1e9)                   # refresh once, first tick
    store.watchlist_set("NVDA", "WATCH")
    asyncio.run(svc.run(max_ticks=2))
    assert any(a.kind == "cotrigger" and a.symbol == "NVDA" for a in sent)


def test_macro_surprise_alert_and_persistence(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))
    ev = MacroEvent(when="2026-09-04T12:30:00+00:00", country="US",
                    event="CPI", importance="high", consensus=3.0,
                    previous=None, actual=4.0, kind="scheduled")
    svc, store, sent = make_service(tmp_path, clock,
                                    calendar=lambda s, e: [ev])
    asyncio.run(svc.run(max_ticks=1))
    assert any(a.kind == "macro_surprise" for a in sent)
    stored = store.macro_events_between("2026-09-01", "2026-09-30")
    assert len(stored) == 1                          # calendar persisted


def test_new_opportunity_alert_and_storage(tmp_path):
    from tests.factories import make_opp
    clock = FakeClock(utc(2026, 9, 4, 14))
    opp = make_opp()
    svc, store, sent = make_service(tmp_path, clock,
                                    refresh=lambda: ([], [opp]))
    asyncio.run(svc.run(max_ticks=1))
    assert any(a.kind == "opportunity" for a in sent)
    assert store.recent_opportunities()[0].id == opp.id


# --- review fixes: alert dedupe, resilience, degradation ---------------------

def test_macro_surprise_alerts_only_on_transition(tmp_path):
    """A released number stays in the fetch window for ~a day; it must alert
    once, not on every calendar refresh."""
    clock = FakeClock(utc(2026, 9, 4, 14))
    ev = MacroEvent(when="2026-09-04T12:30:00+00:00", country="US",
                    event="CPI", importance="high", consensus=3.0,
                    previous=None, actual=4.0, kind="scheduled")
    svc, _, sent = make_service(tmp_path, clock, calendar=lambda s, e: [ev],
                                calendar_refresh_hours=0.0)  # refresh every tick
    asyncio.run(svc.run(max_ticks=3))
    assert sum(a.kind == "macro_surprise" for a in sent) == 1


def test_geo_event_deduped_across_refreshes(tmp_path):
    """Geo 'when' is detection time — the same story re-detected 30 minutes
    later must not create a new row or a new alert."""
    clock = FakeClock(utc(2026, 9, 4, 14))

    def geo(items):
        return [MacroEvent(when=clock.now.isoformat(), country="XX",
                           event="Shipping chokepoint closed",
                           importance="high", consensus=None, previous=None,
                           actual=None, kind="surprise")]

    svc, store, sent = make_service(tmp_path, clock, geo=geo,
                                    refresh=lambda: ([news_item()], []),
                                    news_refresh_minutes=0.0)
    asyncio.run(svc.run(max_ticks=3))
    assert sum(a.kind == "macro_surprise" for a in sent) == 1
    n = store.conn.execute(
        "SELECT COUNT(*) FROM macro_events WHERE kind='surprise'").fetchone()[0]
    assert n == 1                                    # one row, not one per tick


def test_transient_store_failure_does_not_kill_loop(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))
    svc, store, _ = make_service(tmp_path, clock)
    original = store.state_set
    boom = {"left": 1}

    def flaky(key, value):
        if boom["left"]:
            boom["left"] -= 1
            raise Exception("database is locked")    # sqlite3.OperationalError
        original(key, value)

    store.state_set = flaky
    summary = asyncio.run(svc.run(max_ticks=2))
    assert summary["ticks"] == 2                     # survived the locked tick


def test_degradation_alert_after_consecutive_stage_failures(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))

    def bad_refresh():
        raise RuntimeError("registry down")

    svc, store, sent = make_service(tmp_path, clock, refresh=bad_refresh,
                                    news_refresh_minutes=0.0)
    asyncio.run(svc.run(max_ticks=4))
    degraded = [a for a in sent if a.kind == "monitor_degraded"]
    assert len(degraded) == 1                        # escalates once, not spam
    assert "news" in degraded[0].title
    assert store.state_get("monitor")["failures"]["news"] >= 3


def test_restart_does_not_resend_opportunity_alert(tmp_path):
    from tests.factories import make_opp
    clock = FakeClock(utc(2026, 9, 4, 14))
    opp = make_opp()
    svc1, store1, sent1 = make_service(
        tmp_path, clock, refresh=lambda: ([], [opp]),
        notifier_throttle=60 * 24 * 365)
    asyncio.run(svc1.run(max_ticks=1))
    assert sum(a.kind == "opportunity" for a in sent1) == 1
    store1.close()

    clock.now += timedelta(minutes=5)
    svc2, _, sent2 = make_service(
        tmp_path, clock, refresh=lambda: ([], [opp]),
        notifier_throttle=60 * 24 * 365)
    asyncio.run(svc2.run(max_ticks=1))               # restored notifier state
    assert sum(a.kind == "opportunity" for a in sent2) == 0


def test_stale_baseline_not_reused_across_days(tmp_path):
    from news_agent.monitor.feed import PriceSnapshot

    clock = FakeClock(utc(2026, 9, 4, 14))           # Friday, regular

    def prices_day1(symbols):
        return {"NVDA": PriceSnapshot("NVDA", 100.0, "equity",
                                      clock.now.isoformat())}

    svc1, store1, _ = make_service(tmp_path, clock, prices=prices_day1,
                                   refresh=lambda: ([news_item()], []))
    store1.watchlist_set("NVDA", "WATCH")
    asyncio.run(svc1.run(max_ticks=1))
    store1.close()

    # one week later, same session LABEL ("regular"), price now 130:
    clock.now = utc(2026, 9, 11, 14)

    def prices_day2(symbols):
        return {"NVDA": PriceSnapshot("NVDA", 130.0, "equity",
                                      clock.now.isoformat())}

    svc2, _, sent2 = make_service(tmp_path, clock, prices=prices_day2,
                                  refresh=lambda: ([news_item()], []))
    asyncio.run(svc2.run(max_ticks=1))
    # baseline was re-anchored at 130, so no bogus +30% co-trigger alert
    assert not any(a.kind == "cotrigger" for a in sent2)


# --- W3 wiring: autonomy cycle, task board, watchlist ------------------------

def test_nightly_backtest_runs_once_and_demotes_on_failure(tmp_path):
    from tests.factories import report

    clock = FakeClock(utc(2026, 9, 4, 21))          # Friday 17:00 ET afterhours
    calls = []

    def backtest():
        calls.append(1)
        return report(hit=0.2, rr=-0.5)             # failing report

    svc, store, sent = make_service(tmp_path, clock, backtest_fn=backtest,
                                    preset="normal")
    asyncio.run(svc.run(max_ticks=3))
    assert len(calls) == 1                          # once per day, not per tick
    assert svc.preset == "conservative"             # immediate demotion
    assert any(a.kind == "autonomy" for a in sent)
    assert store.recent_backtest_reports()          # report persisted
    directives = store.recent_directives()
    assert directives and directives[0].aggressiveness_preset == "conservative"
    assert store.state_get("monitor")["preset"] == "conservative"


def test_promotion_after_three_passing_nightlies(tmp_path):
    from tests.factories import report

    clock = FakeClock(utc(2026, 9, 4, 21))
    svc, store, sent = make_service(tmp_path, clock,
                                    backtest_fn=lambda: report(),
                                    preset="conservative")
    # seed two prior passing reports, tonight's run adds the third
    store.save_backtest_report(report(period="p1"))
    store.save_backtest_report(report(period="p2"))
    asyncio.run(svc.run(max_ticks=1))
    assert svc.preset == "normal"


def test_failed_autonomy_cycle_retries_same_day(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 21))          # afterhours

    calls = []

    def bad_backtest():
        calls.append(1)
        raise RuntimeError("bars feed down")

    svc, _, _ = make_service(tmp_path, clock, backtest_fn=bad_backtest)
    asyncio.run(svc.run(max_ticks=3))
    assert len(calls) == 3                          # not forfeited for the day
    assert svc._last_backtest_date is None


def test_extra_scan_task_forces_news_refresh(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))          # 10:00 ET
    calls = []
    svc, store, _ = make_service(
        tmp_path, clock,
        refresh=lambda: calls.append(clock.now) or ([], []),
        news_refresh_minutes=1e9)                   # regular refresh: never due
    asyncio.run(svc.run(max_ticks=1))               # tick 1: initial refresh
    ok, why = svc.task_board.request("extra_scan", "10:20")
    assert ok
    clock.now = utc(2026, 9, 4, 14, 25)             # 10:25 ET, task due
    asyncio.run(svc.run(max_ticks=1))
    assert len(calls) == 2                          # extra scan fired


def test_refresh_vetoes_flag_watchlist(tmp_path):
    from news_agent.risk.firewall import Candidate, Firewall

    clock = FakeClock(utc(2026, 9, 4, 14))
    veto = Firewall().vet(Candidate(
        symbol="INTC", asset="equity", direction="short", entry_ref=100.0,
        stop=103.0, target=95.0, atr=None, score=0.1, thesis="t",
        news_ids=("u",), preset="normal"))
    svc, store, _ = make_service(
        tmp_path, clock,
        refresh=lambda: ([news_item("NVDA")], [], [veto]))
    asyncio.run(svc.run(max_ticks=1))
    current = store.watchlist_current()
    assert current.get("NVDA") == "WATCH"           # discovery
    assert current.get("INTC") == "FLAGGED"         # vetoed candidate


# --- shutdown ----------------------------------------------------------------

def test_stop_wakes_and_exits_cleanly(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))
    svc, _, _ = make_service(tmp_path, clock)

    async def scenario():
        task = asyncio.create_task(svc.run())       # unbounded ticks
        await asyncio.sleep(0.05)
        svc.request_stop()
        summary = await asyncio.wait_for(task, timeout=2.0)
        return summary

    summary = asyncio.run(scenario())
    assert summary["stopped"] is True
    assert summary["ticks"] >= 1


# --- P2-3: prices degradation stage, tick bound, baseline provenance ---------

def test_price_stage_bumps_degradation(tmp_path):
    """An empty snapshot for a non-empty universe is a FAILURE, not a quiet
    market (D2) — three in a row must escalate."""
    clock = FakeClock(utc(2026, 9, 4, 14))
    sent: list = []
    svc, store, _ = make_service(tmp_path, clock, prices=lambda syms: {},
                                 sent=sent)
    store.watchlist_set("NVDA", "WATCH", "seed")
    asyncio.run(svc.run(max_ticks=4))
    degraded = [a for a in sent if a.kind == "monitor_degraded"]
    assert len(degraded) == 1
    assert "prices" in degraded[0].title
    assert store.state_get("monitor")["failures"]["prices"] >= 3


def test_empty_universe_is_not_a_price_failure(tmp_path):
    clock = FakeClock(utc(2026, 9, 4, 14))
    svc, store, sent = make_service(tmp_path, clock, prices=lambda syms: {})
    asyncio.run(svc.run(max_ticks=4))
    assert not [a for a in sent if a.kind == "monitor_degraded"]
    assert store.state_get("monitor")["failures"].get("prices", 0) == 0


def test_snapshot_budget_bounds_the_tick(tmp_path):
    """A hung snapshot cannot park the loop past its budget (D16)."""
    import time as _time
    from news_agent.monitor.feed import PriceSnapshot
    clock = FakeClock(utc(2026, 9, 4, 14))

    def hung(symbols):
        _time.sleep(0.5)
        return {"NVDA": PriceSnapshot("NVDA", 100.0, "equity", "t")}

    svc, store, sent = make_service(tmp_path, clock, prices=hung,
                                    snapshot_timeout_s=0.05)
    store.watchlist_set("NVDA", "WATCH", "seed")
    asyncio.run(svc.run(max_ticks=1))
    state = store.state_get("monitor")
    assert state["failures"]["prices"] == 1          # timeout counted as failure
    assert state["baseline"] in ({}, {"schema": 2, "prices": {}})  # nothing seeded


def test_baseline_persists_snapshots_with_schema_marker(tmp_path):
    """The baseline stores whole snapshots under a versioned blob (D28/H1)."""
    from news_agent.monitor.feed import PriceSnapshot
    clock = FakeClock(utc(2026, 9, 4, 14))

    def prices(symbols):
        return {"NVDA": PriceSnapshot("NVDA", 100.0, "equity",
                                      clock.now_fn().isoformat())}

    svc, store, _ = make_service(tmp_path, clock, prices=prices)
    store.watchlist_set("NVDA", "WATCH", "seed")
    asyncio.run(svc.run(max_ticks=1))
    raw = store.state_get("monitor")["baseline"]
    assert raw["schema"] == 2
    assert raw["prices"]["NVDA"]["price"] == 100.0
    assert raw["prices"]["NVDA"]["at"]               # per-symbol stamp survives


def test_legacy_float_baseline_still_restores(tmp_path):
    """A v1 bare-float baseline blob is read, not wiped (H1 both-forms rule)."""
    from news_agent.monitor.feed import PriceSnapshot
    clock = FakeClock(utc(2026, 9, 4, 14))          # Friday 10:00 ET, regular

    def prices(symbols):
        return {"NVDA": PriceSnapshot("NVDA", 103.0, "equity",
                                      clock.now_fn().isoformat())}

    svc, store, _ = make_service(tmp_path, clock, prices=prices)
    store.watchlist_set("NVDA", "WATCH", "seed")
    store.state_set("monitor", {"baseline": {"NVDA": 100.0},
                                "baseline_key": "2026-09-04:regular"})
    asyncio.run(svc.run(max_ticks=1))
    raw = store.state_get("monitor")["baseline"]
    assert raw["schema"] == 2
    assert raw["prices"]["NVDA"]["price"] == 100.0   # old anchor kept, not 103


def test_alert_marks_pct_fallback_levels(tmp_path):
    """A blind-percentage stop must be visibly different from an ATR stop in
    the alert the operator acts on (D25)."""
    from tests.factories import make_opp
    clock = FakeClock(utc(2026, 9, 4, 14))
    opp = make_opp(atr=None, levels_source="fallback_pct")
    svc, store, sent = make_service(tmp_path, clock,
                                    refresh=lambda: ([], [opp]))
    asyncio.run(svc.run(max_ticks=1))
    [alert] = [a for a in sent if a.kind == "opportunity"]
    assert "(pct)" in alert.detail
