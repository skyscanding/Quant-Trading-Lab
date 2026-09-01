"""W3-I: watchlist lifecycle — discovery, upgrades, staleness."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from news_agent import watchlist
from news_agent.storage import RecordStore
from tests.test_signals_engine import make_item
from tests.test_storage_taxonomy import make_opp


class Clock:
    def __init__(self):
        self.now = datetime(2026, 9, 4, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def store(tmp_path):
    with RecordStore(tmp_path / "w.db") as s:
        yield s


class FakeVeto:
    symbol = "INTC"
    verdict = "veto:LOW_SCORE"


def test_news_tickers_discovered_as_watch(store):
    changes = watchlist.update_watchlist(
        store, items=[make_item(tickers=["NVDA", "amd"])], now_fn=Clock())
    assert sorted(changes["added"]) == ["AMD", "NVDA"]
    assert store.watchlist_current() == {"NVDA": "WATCH", "AMD": "WATCH"}


def test_accepted_opportunity_upgrades_to_monitoring(store):
    clock = Clock()
    watchlist.update_watchlist(store, items=[make_item(tickers=["NVDA"])],
                               now_fn=clock)
    changes = watchlist.update_watchlist(
        store, items=[make_item(tickers=["NVDA"])],
        accepted=[make_opp(symbol="NVDA")], now_fn=clock)
    assert changes["upgraded"] == ["NVDA"]
    assert store.watchlist_current()["NVDA"] == "MONITORING"


def test_veto_flags_symbol(store):
    changes = watchlist.update_watchlist(store, vetoes=[FakeVeto()],
                                         now_fn=Clock())
    assert changes["added"] == ["INTC"]
    assert store.watchlist_current()["INTC"] == "FLAGGED"


def test_no_downgrade_from_monitoring(store):
    clock = Clock()
    watchlist.update_watchlist(store, accepted=[make_opp(symbol="NVDA")],
                               now_fn=clock)
    clock.now += timedelta(hours=1)
    watchlist.update_watchlist(store, items=[make_item(tickers=["NVDA"])],
                               now_fn=clock)      # weaker evidence
    assert store.watchlist_current()["NVDA"] == "MONITORING"


def test_stale_symbols_dropped_with_reason(store):
    clock = Clock()
    watchlist.update_watchlist(store, items=[make_item(tickers=["OLD"])],
                               now_fn=clock)
    clock.now += timedelta(days=8)
    changes = watchlist.update_watchlist(store, items=[], now_fn=clock)
    assert changes["dropped"] == ["OLD"]
    assert "OLD" not in store.watchlist_current()
    hist = store.watchlist_history("OLD")
    assert hist[-1]["state"] == "DROPPED"
    assert "no evidence" in hist[-1]["reason"]


def test_monitoring_exempt_from_staleness(store):
    """An accepted idea may be a live position — staleness must never
    silently disable its price surveillance."""
    clock = Clock()
    watchlist.update_watchlist(store, accepted=[make_opp(symbol="NVDA")],
                               now_fn=clock)
    clock.now += timedelta(days=30)
    changes = watchlist.update_watchlist(store, now_fn=clock)
    assert changes["dropped"] == []
    assert store.watchlist_current()["NVDA"] == "MONITORING"


def test_one_bad_write_does_not_abort_the_sweep(store):
    clock = Clock()
    original = store.watchlist_set
    calls = {"n": 0}

    def flaky(symbol, state, reason="", at=None):
        calls["n"] += 1
        if symbol == "BAD":
            raise Exception("db locked")
        original(symbol, state, reason, at)

    store.watchlist_set = flaky
    changes = watchlist.update_watchlist(
        store, items=[make_item(tickers=["BAD", "NVDA"])], now_fn=clock)
    assert changes["errors"] == ["BAD"]
    assert "NVDA" in changes["added"]            # sweep continued


def test_fresh_evidence_reaffirms_instead_of_dropping(store):
    clock = Clock()
    watchlist.update_watchlist(store, items=[make_item(tickers=["NVDA"])],
                               now_fn=clock)
    clock.now += timedelta(days=8)
    changes = watchlist.update_watchlist(
        store, items=[make_item(tickers=["NVDA"])], now_fn=clock)
    assert changes["reaffirmed"] == ["NVDA"]
    assert changes["dropped"] == []
    assert store.watchlist_current()["NVDA"] == "WATCH"


def test_reaffirm_rate_limited_to_daily(store):
    clock = Clock()
    watchlist.update_watchlist(store, items=[make_item(tickers=["NVDA"])],
                               now_fn=clock)
    clock.now += timedelta(hours=2)
    watchlist.update_watchlist(store, items=[make_item(tickers=["NVDA"])],
                               now_fn=clock)      # 2h later: no new row
    assert len(store.watchlist_history("NVDA")) == 1
