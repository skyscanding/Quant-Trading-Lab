from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from gridapp.grid import Grid, Order
from gridapp.store import Store

NOW = datetime(2026, 12, 22, 3, tzinfo=UTC)
G = Grid("KO", D(10), D("12.1"), 2, 3, D(63), D(9), True)


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "grid.db")
    yield store
    store.close()


def test_watchlist_first_run_only_and_restart(db, tmp_path):
    assert db.watch == ["AAPL", "SPY", "QQQ", "MSFT", "TSLA", "KO"]
    for symbol in db.watch:
        db.remove(symbol)
    with pytest.raises(ValueError):
        db.add("?")
    same = Store(tmp_path / "grid.db")
    assert same.watch == []
    same.add("KO")
    assert db.watch == ["KO"]
    same.close()


def test_order_life_1_new_committed_and_decimal_text_survives(db, tmp_path):
    gid = db.save_grid(G)
    o = Order("a", "KO", "BUY", 3, D("10.00"), gid, 0, created=NOW)
    db.save(o)
    db.log(NOW, "Placed")
    same = Store(tmp_path / "grid.db")
    assert same.grid() == (gid, G)
    assert same.orders(live=True) == [o]
    assert same.logs() == [(NOW, "Placed")]
    assert same.db.execute("SELECT typeof(price),price FROM orders").fetchone() == ("text", "10.00")
    same.close()


def test_s5_all_attempts_by_new_york_day(db):
    for i, state in enumerate(("FAILED", "NEW", "SUBMITTED", "CANCELED", "FILLED")):
        db.save(Order(str(i), "KO", "BUY", 1, D(10), status=state, created=NOW))
    assert db.count(NOW - timedelta(hours=5)) == 5
    assert db.count(NOW + timedelta(hours=3)) == 0
    assert len(db.orders(live=True)) == 2


def test_s8_held_recomputed_including_partial_exit_and_new_grid(db):
    gid = db.save_grid(G)
    buy = Order("a", "KO", "BUY", 3, D(10), gid, 0, "FILLED", 3, created=NOW)
    db.save(buy)
    db.save(replace(buy, id="b", level=1))
    db.save(replace(buy, id="c", side="SELL", status="CANCELED", filled=1))
    db.save(replace(buy, id="d", grid_id=None, level=None))
    assert db.held(gid, 2) == [2, 3]
    db.save(Order("e", "KO", "SELL", 5, None, gid, None, "PARTIAL_FILLED", 4, created=NOW))
    assert db.held(gid, 2) == [0, 1]
    assert db.held(db.save_grid(G), 2) == [0, 0]


def test_s6_inconsistent_exit_fails_closed(db):
    gid = db.save_grid(G)
    db.save(Order("x", "KO", "SELL", 1, None, gid, None, "FILLED", 1, created=NOW))
    with pytest.raises(ValueError, match="exceed"):
        db.held(gid, G.n)
