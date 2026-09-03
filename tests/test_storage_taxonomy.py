"""W2-F1: SQLite taxonomy extension — migration, round-trips, upserts."""
from __future__ import annotations

import pytest

from news_agent.contracts.schemas import (BacktestReport, Directive,
                                          MacroEvent)
from news_agent.storage import RecordStore
from tests.factories import make_opp


@pytest.fixture
def store(tmp_path):
    with RecordStore(tmp_path / "t.db") as s:
        yield s


def make_event(**overrides) -> MacroEvent:
    base = dict(when="2026-09-02T12:30:00+00:00", country="US",
                event="Nonfarm payrolls", importance="high",
                consensus=180.0, previous=175.0, actual=None, kind="scheduled")
    base.update(overrides)
    return MacroEvent(**base)


# --- migration ---------------------------------------------------------------

def test_migration_is_idempotent_on_existing_db(tmp_path):
    """Opening an old DB twice (or after upgrade) must not error or wipe data."""
    path = tmp_path / "t.db"
    with RecordStore(path) as s1:
        s1.save_opportunities([make_opp()])
    with RecordStore(path) as s2:              # re-open: schema re-applied
        assert len(s2.recent_opportunities()) == 1


# --- opportunities -----------------------------------------------------------

def test_opportunity_round_trip(store):
    import dataclasses
    opp = make_opp()
    assert store.save_opportunities([opp]) == 1
    [restored] = store.recent_opportunities()
    # exact contract round-trip, modulo the created_at stamp storage adds (D10)
    assert restored.created_at
    assert dataclasses.replace(restored, created_at=None) == opp


def test_opportunity_upsert_by_id(store):
    store.save_opportunities([make_opp(score=0.5)])
    store.save_opportunities([make_opp(score=0.9)])   # same id
    rows = store.recent_opportunities()
    assert len(rows) == 1
    assert rows[0].score == pytest.approx(0.9)


def test_opportunities_ordered_by_recency_then_score(store):
    store.save_opportunities([make_opp(id="a", score=0.5),
                              make_opp(id="b", score=0.9)])
    rows = store.recent_opportunities(limit=1)
    assert rows[0].id == "b"


# --- macro events ------------------------------------------------------------

def test_macro_event_round_trip(store):
    ev = make_event()
    assert store.upsert_macro_events([ev]) == 1
    [restored] = store.macro_events_between("2026-09-01", "2026-09-03")
    assert restored == ev


def test_macro_event_upsert_updates_actual(store):
    store.upsert_macro_events([make_event()])
    store.upsert_macro_events([make_event(actual=210.0, kind="scheduled")])
    [ev] = store.macro_events_between("2026-09-01", "2026-09-03")
    assert ev.actual == pytest.approx(210.0)
    n = store.conn.execute("SELECT COUNT(*) FROM macro_events").fetchone()[0]
    assert n == 1                              # keyed, not duplicated


def test_macro_events_window_filter(store):
    store.upsert_macro_events([
        make_event(when="2026-09-02T12:30:00+00:00"),
        make_event(when="2026-09-20T12:30:00+00:00", event="CPI"),
    ])
    events = store.macro_events_between("2026-09-01", "2026-09-05")
    assert [e.event for e in events] == ["Nonfarm payrolls"]


# --- watchlist history -------------------------------------------------------

def test_watchlist_lifecycle_history_and_current(store):
    store.watchlist_set("NVDA", "WATCH", reason="news heat")
    store.watchlist_set("NVDA", "MONITORING", reason="opportunity accepted")
    store.watchlist_set("AMD", "WATCH", reason="discovery")
    store.watchlist_set("AMD", "DROPPED", reason="stale")
    current = store.watchlist_current()
    assert current["NVDA"] == "MONITORING"
    assert "AMD" not in current                # DROPPED excluded from current
    hist = store.watchlist_history("NVDA")
    assert [h["state"] for h in hist] == ["WATCH", "MONITORING"]


# --- directives + backtest reports ------------------------------------------

def test_directive_round_trip(store):
    d = Directive(id="d1", reason="FOMC week", evidence_refs=("bt:1",),
                  focus_sections=("Macro",), focus_tickers=("SPY",),
                  aggressiveness_preset="conservative",
                  schedule_task={"name": "extra_scan", "when": "13:55"})
    store.save_directives([d])
    [restored] = store.recent_directives()
    assert restored == d


def test_directive_empty_schedule_task_round_trips(store):
    """A stored-but-empty {} must not collapse to None (falsy-JSON bug)."""
    d = Directive(id="d2", reason="r", evidence_refs=(), schedule_task={})
    store.save_directives([d])
    [restored] = [x for x in store.recent_directives() if x.id == "d2"]
    assert restored.schedule_task == {}


def test_get_macro_event_and_geo_seen(store):
    store.upsert_macro_events([make_event()])
    ev = store.get_macro_event("2026-09-02T12:30:00+00:00", "US",
                               "Nonfarm payrolls")
    assert ev is not None and ev.consensus == pytest.approx(180.0)
    assert store.get_macro_event("2026-09-02T12:30:00+00:00", "US",
                                 "Nope") is None

    store.upsert_macro_events([make_event(kind="surprise", actual=210.0)])
    assert store.geo_event_seen("US", "Nonfarm payrolls", "2026-09-01") is True
    assert store.geo_event_seen("US", "Nonfarm payrolls", "2026-09-03") is False
    assert store.geo_event_seen("DE", "Nonfarm payrolls", "2026-09-01") is False


def test_backtest_report_round_trip(store):
    r = BacktestReport(period="2026-08", n_ideas=42, hit_rate=0.55,
                       avg_rr=1.8, max_dd=-0.06,
                       per_preset={"normal": {"hit_rate": 0.6}})
    store.save_backtest_report(r)
    [restored] = store.recent_backtest_reports()
    assert restored == r


# --- agent state (monitor crash-restart) ------------------------------------

def test_agent_state_set_get_roundtrip(store):
    assert store.state_get("cursor") is None
    assert store.state_get("cursor", default={}) == {}
    store.state_set("cursor", {"last_tick": "2026-09-01T00:00:00", "n": 3})
    assert store.state_get("cursor") == {"last_tick": "2026-09-01T00:00:00", "n": 3}
    store.state_set("cursor", {"n": 4})        # overwrite
    assert store.state_get("cursor") == {"n": 4}


# --- P2-4: provenance persistence without breaking old rows (D5/D10) ---------

_V1_INSERT = ("INSERT INTO opportunities (id, created_at, asset, symbol, "
              "direction, entry_ref, stop, target, atr, score, thesis, "
              "news_ids, firewall, preset, option_hint) "
              "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")


def test_old_row_still_deserializes(tmp_path):
    """A pre-migration 15-column row loads with the new defaults (D5)."""
    with RecordStore(tmp_path / "old.db") as store:
        store.conn.execute(_V1_INSERT, (
            "old1", "2026-08-01T00:00:00+00:00", "equity", "NVDA", "long",
            100.0, 97.0, 105.0, 2.0, 0.6, "t", "[]", "pass", "normal", "null"))
        store.conn.commit()
        [o] = store.recent_opportunities()
    assert o.entry_level == "unknown"
    assert o.entry_source == "" and o.levels_source == ""
    assert o.firewall_codes == ()
    assert o.created_at == "2026-08-01T00:00:00+00:00"   # D10: not discarded


def test_new_fields_round_trip(tmp_path):
    """Provenance written is provenance read — no silent column drop (D5)."""
    from tests.factories import make_opp
    saved = make_opp(firewall="clamped:STOP_CLAMPED",
                     firewall_codes=("STOP_CLAMPED",),
                     entry_as_of="2026-09-02T13:59:58+00:00",
                     entry_level="tick", entry_source="finnhub",
                     levels_source="fallback_pct")
    with RecordStore(tmp_path / "new.db") as store:
        store.save_opportunities([saved])
        [o] = store.recent_opportunities()
    assert o.entry_source == "finnhub" and o.entry_level == "tick"
    assert o.entry_as_of == "2026-09-02T13:59:58+00:00"
    assert o.levels_source == "fallback_pct"
    assert o.firewall_codes == ("STOP_CLAMPED",)
    assert o.created_at                                   # storage stamped it


# --- news_enrichment (P2-4b, D11) --------------------------------------------

def test_news_items_round_trip(store):
    """Enrichment survives save -> lookup-by-url through the frozen NewsItem."""
    from tests.factories import make_item
    item = make_item(url="https://ex.com/nvda", score=8.0, sentiment=0.7,
                     direction="long", tickers=["NVDA"], asset_class="equity",
                     thesis="AI capex accelerating")
    assert store.save_news_items([item]) == 1
    got = store.news_items_by_url((item.url,))
    assert len(got) == 1
    it = got[0]
    assert it.url == "https://ex.com/nvda"
    assert it.sentiment == pytest.approx(0.7)
    assert it.direction == "long"
    assert it.tickers == ("NVDA",)
    assert it.asset_class == "equity"
    assert it.thesis == "AI capex accelerating"


def test_news_items_by_url_empty_and_unknown(store):
    from tests.factories import make_item
    assert store.news_items_by_url(()) == []
    store.save_news_items([make_item(url="https://ex.com/a", direction="long")])
    assert store.news_items_by_url(("https://ex.com/never",)) == []


def test_news_items_by_url_bad_vocab_fails_open(store, caplog):
    """A directly-written out-of-vocabulary row degrades to [] + warning,
    never an exception into the read path (ui/state.py)."""
    store.conn.execute(
        "INSERT INTO news_enrichment (content_hash, url, sentiment, direction, "
        "tickers, asset_class, thesis, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        ("deadbeef", "https://ex.com/bad", 0.1, "sideways", "[]", "equity", "t",
         "2026-09-02T00:00:00+00:00"))
    store.conn.commit()
    with caplog.at_level("WARNING"):
        got = store.news_items_by_url(("https://ex.com/bad",))
    assert got == []
    assert any("news_items_by_url" in r.message for r in caplog.records)
