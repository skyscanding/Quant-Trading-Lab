from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from threading import Event

import pytest

from gridapp.autopilot import parse
from gridapp.engine import Engine, Question
from gridapp.fake import FakeBroker
from gridapp.grid import Grid, InputError, Order
from gridapp.store import Store

START = parse('{"action":"START","symbol":"AAPL","lower":90,"upper":110,"levels":2,'
              '"shares":1,"floor":80,"reason":"Range."}')
EXIT = parse('{"action":"EXIT","reason":"Trend."}')
HOLD = parse('{"action":"HOLD","reason":"Wait."}')
NOW = datetime(2026, 12, 21, 15, tzinfo=UTC)


@pytest.fixture
def engine() -> Engine:
    def clock() -> datetime:
        return NOW

    e = Engine(FakeBroker(clock), Store(), clock, Event())
    e.broker.set_price("AAPL", D(100))
    e.cycle()
    yield e
    e.db.close()


def question(e: Engine) -> Question:
    return Question(e.auto, e.gid, e.clock(), ("AAPL",))


@pytest.mark.parametrize("budget,loss", [
    (0, 1), (-1, 1), (200, -1), (1, 0), (100001, 20), (200, 201),
    ("Infinity", 1), ("NaN", 1), (200, "NaN"), (200, "Infinity")
])
def test_invalid_limits(engine, budget, loss) -> None:
    with pytest.raises(InputError):
        engine.enable(D(budget), D(loss))
    assert engine.auto is None and not engine.broker.book


@pytest.mark.parametrize("case", ["running", "live", "held", "stop", "stopping", "int", "float", "on"])
def test_switch_refused(engine, case) -> None:
    e = engine
    if case in ("live", "held"):
        e.grid = Grid("AAPL", D(90), D(110), 2, 1, D(200), D(80), True)
        e.gid = e.db.save_grid(e.grid)
        o = Order("x", "AAPL", "BUY", 1, D(90), e.gid, 0, created=NOW)
        e.db.save(replace(o, status="FILLED", filled=1) if case == "held" else o)
    if case == "running":
        e.running = True
    if case == "stop":
        e.stop_flag.set()
    if case == "stopping":
        e.stopping = "all"
    if case == "on":
        e.enable(D(200), D(30))
    before = e.auto
    with pytest.raises(InputError):
        e.enable(200 if case == "int" else D(200), 30.0 if case == "float" else D(30))
    assert e.auto is before and not e.broker.book


@pytest.mark.parametrize("case", [
    "stale", "future", "changed", "off", "restarted", "stop", "closed", "exit", "symbol",
    "cash", "budget", "loss", "floor", "levels", "shares", "lines", "lower", "upper",
    "low", "high", "no_price", "during_stop", "during_price", "during_time", "during_close",
])
def test_decision_refused_without_orders(engine, case, monkeypatch) -> None:
    e = engine
    e.enable(D(200), D(29 if case == "loss" else 30))
    q = question(e)
    d = {
        "symbol": replace(START, symbol="SPY"), "exit": EXIT, "floor": replace(START, floor=D(90)),
        "levels": replace(START, levels=51), "shares": replace(START, shares=0),
        "budget": replace(START, shares=2), "lower": replace(START, lower=D(0)),
        "upper": replace(START, upper=D(90)), "lines": replace(START, upper=D("90.01")),
    }.get(case, START)
    if case in ("stale", "future"):
        q = replace(q, at=NOW + timedelta(seconds=-61 if case == "stale" else 1))
    if case == "changed":
        q = replace(q, gid=22)
    if case in ("off", "restarted"):
        e.disable()
        if case == "restarted":
            e.enable(D(200), D(30))
    if case == "stop":
        e.stop_flag.set()
    if case == "closed":
        e.clock = lambda: NOW + timedelta(hours=6)
        q = question(e)
    if case == "cash":
        e.broker.balance = D(199)
    if case in ("low", "high"):
        e.broker.set_price("AAPL", D(90 if case == "low" else 110))
    if case == "no_price":
        e.broker.prices.clear()
    if case.startswith("during"):
        original = e.broker.quotes

        def read(symbols: list) -> dict:
            if case == "during_stop":
                e.stop_flag.set()
            elif case == "during_price":
                e.broker.set_price("AAPL", D(111))
            elif case == "during_time":
                e.clock = lambda: NOW + timedelta(seconds=61)
            else:
                e.end = 604
            return original(symbols)

        monkeypatch.setattr(e.broker, "quotes", read)
    with pytest.raises(InputError):
        e.apply(d, q)
    assert not e.running and not e.broker.book and not e.db.orders() and not e.grid


def test_hold_manual_and_restart(engine) -> None:
    e = engine
    e.enable(D(200), D(30))
    e.apply(HOLD, question(e))
    assert not e.grid
    with pytest.raises(InputError):
        e.start(Grid("AAPL", D(90), D(110), 2, 1, D(200), D(80), True))
    e.preview("AAPL", "BUY", 1, D(95))
    e.manual("AAPL", "BUY", 1, D(95))
    assert len(e.broker.book) == 1
    assert Engine(e.broker, e.db, e.clock, Event()).auto is None
    e.apply(START, replace(question(e), at=NOW - timedelta(seconds=60)))
    assert e.grid.sell_floor and e.grid.budget == 200
    with pytest.raises(InputError):
        e.apply(START, question(e))
    e.disable()
    e.cycle()
    assert e.running and e.auto is None and len(e.broker.book) == 3


def start_and_fill(e: Engine) -> None:
    e.enable(D(200), D(30))
    e.apply(START, question(e))
    e.cycle()
    for o in list(e.broker.book.values()):
        e.broker.fill(o.id, 1, D(96))
    e.cycle()
    assert e.held == [1, 1] and e.auto_result() == 8


def test_exact_loss_exits_before_trade(engine) -> None:
    e = engine
    start_and_fill(e)
    e.broker.set_price("AAPL", D(81))
    e.cycle()
    assert e.exiting and not e.running and e.auto is None
    assert "loss" in e.notice.lower() and "DeepSeek" in e.notice
    for _ in range(2):
        e.cycle()
    assert list(e.broker.book.values())[-1].price is None


@pytest.mark.parametrize("why", ["floor", "exit", "stop", "all", "sell", "missing", "errors"])
def test_stops(engine, why) -> None:
    e = engine
    start_and_fill(e)
    if why == "floor":
        e.broker.set_price("AAPL", D(80))
        e.cycle()
    elif why == "exit":
        e.apply(EXIT, question(e))
    elif why == "sell":
        e.sell(e.gid, 2)
    elif why == "missing":
        e.broker.stock.clear()
        for _ in range(3):
            e.cycle()
    elif why == "errors":
        for _ in range(5):
            e.failed_cycle(RuntimeError())
    else:
        e.stop(why == "all")
    assert not e.running
    if why in ("floor", "exit"):
        assert e.exiting and e.auto
    else:
        assert e.auto is None and "DeepSeek" in e.notice


def test_refused_order_switches_off(engine) -> None:
    e = engine
    e.enable(D(200), D(30))
    e.apply(START, question(e))
    e.broker.fail = "refused"
    e.cycle()
    assert not e.running and not e.auto and "refused" in e.notice and "DeepSeek" in e.notice


@pytest.mark.parametrize("sell_price", [D(99), None])
def test_remaining_loss_and_unknown_result(engine, sell_price) -> None:
    e = engine
    e.enable(D(200), D(30))
    e.apply(START, question(e))
    e.running = False
    buy = Order("buy", "AAPL", "BUY", 1, D(100), e.gid, 0, "FILLED", 1, created=NOW)
    e.db.save(buy)
    e.db.save(replace(buy, id="old", grid_id=99, created=NOW - timedelta(seconds=1)))
    e.db.save(replace(buy, id="manual", grid_id=None))
    assert e.auto_result() == 0
    e.quotes = {}
    assert e.auto_result() is None
    e.db.save(replace(buy, id="exit", side="SELL", price=None, average=sell_price, level=None))
    assert e.auto_result() == (-1 if sell_price else None)
    with pytest.raises(InputError):
        e.apply(START, question(e))
    assert not e.running and not e.broker.book
