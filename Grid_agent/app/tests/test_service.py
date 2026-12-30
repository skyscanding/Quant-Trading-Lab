from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from threading import Event
from unittest.mock import Mock

import pytest

from gridapp import broker, service
from gridapp.engine import Engine
from gridapp.fake import FakeBroker
from gridapp.grid import FINISHED, Grid, InputError, Order
from gridapp.models import Position, Quote, Unclear
from gridapp.store import NY, Store

GRID = Grid("AAPL", D(96), D(104), 6, 3, D(2000), D(93), False)
SANDBOX = "sandbox --lower 96 --upper 104 --budget 2000 --floor 93 --levels 6 --shares 3".split()


def ny(hour, minute, day=21):
    return datetime(2026, 12, day, hour, minute, tzinfo=NY).astimezone(UTC)


def bounded(stop, now, later=None, quote=None, limit=6):
    """Each wait is one cycle gap. The first moves the clock or swaps the quote; `limit` ends the loop."""
    calls = []

    def wait(_):
        calls.append(None)
        if len(calls) == 1:
            if later:
                now[0] = later
            if quote:
                quote()
        if len(calls) >= limit:
            stop.set()
        return stop.is_set()

    stop.wait = wait
    return calls


@pytest.fixture
def live(monkeypatch):
    """A FakeBroker on a controllable clock at 10:00 New York, with AAPL at $100."""
    monkeypatch.setattr(service, "sleep", lambda _: None)
    monkeypatch.setattr(service, "CYCLE_SECONDS", 0)
    now = [ny(10, 0)]
    fake = FakeBroker(lambda: now[0])
    fake.set_price("AAPL", D(100))
    fake.place = Mock(wraps=fake.place)
    fake.cancel = Mock(wraps=fake.cancel)
    db = Store()
    engine = Engine(fake, db, lambda: now[0], Event(), watchlist=False)
    yield engine, now
    db.close()


def sent(fake):
    return [c.args[0] for c in fake.place.call_args_list]


def test_stale_quote_cancels_four_orders_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    """The review scenario through main(): 180 s with no new trade, then five more cycles."""
    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "sleep", lambda _: None)
    monkeypatch.setattr(service, "CYCLE_SECONDS", 0)
    now = [ny(10, 0)]
    monkeypatch.setattr(service, "datetime", Mock(now=lambda _: now[0]))
    fake = FakeBroker(lambda: now[0])
    fake.set_price("AAPL", D(100))
    fake.cancel = Mock(wraps=fake.cancel)

    def connect(config, state, stop):
        bounded(stop, now, later=now[0] + timedelta(seconds=180))
        return fake

    monkeypatch.setattr(broker, "Broker", Mock(side_effect=connect))
    assert service.main(SANDBOX) == 1
    out, err = capsys.readouterr()
    assert "AAPL quote is missing, invalid or stale" in err
    lines = [line for line in out.splitlines() if " AAPL grid_hours=" in line]
    assert len(lines) == 2, "the first stale cycle must stop the grid"
    assert "open=4" in lines[0] and "failures=0" in lines[1]
    assert "Stopped | open grid orders 0 | grid shares retained 0" in out
    with service.closing(Store(tmp_path / "state" / "grid.db")) as db:
        orders = db.orders()
        assert len(orders) == 4 and all(o.side == "BUY" and o.price for o in orders)
        assert {c.args[0] for c in fake.cancel.call_args_list} == {o.id for o in orders}
        assert all(o.status == "CANCELED" for o in orders)
        assert not db.orders(live=True) and not db.pending()
    assert not fake.open_orders()


@pytest.mark.parametrize(
    "offset,last,valid",
    [
        (-120, D(100), True),
        (-121, D(100), False),
        (120, D(100), True),
        (121, D(100), False),
        (None, D(100), False),
        (0, None, False),
        (0, D(0), False),
        (0, D(-1), False),
        (0, D("NaN"), False),
        (0, D("Infinity"), False),
    ],
)
def test_service_quote_validation_boundaries(live, offset, last, valid):
    engine, now = live
    fake = engine.broker

    def swap():
        when = None if offset is None else now[0] + timedelta(seconds=offset)
        fake.prices["AAPL"] = Quote(last, when)

    bounded(engine.stop_flag, now, quote=swap, limit=3)
    if valid:
        service.run(engine, GRID)
    else:
        with pytest.raises(InputError, match="stale"):
            service.run(engine, GRID)
    assert len(sent(fake)) == 4, "no new orders after the quote changed"
    assert not engine.db.orders(live=True) and not fake.open_orders()


@pytest.mark.parametrize(
    "start,later,kind,stops",
    [
        (ny(15, 50), ny(15, 57), "FULL_DAY", True),  # final five minutes: orders still open
        (ny(15, 50), ny(16, 1), "FULL_DAY", False),  # closed: wait
        (ny(12, 50), ny(12, 57), "HALF_DAY", True),
        (ny(12, 50), ny(13, 1), "HALF_DAY", False),
        (ny(8, 0), ny(9, 0), "FULL_DAY", False),  # premarket: wait
        (ny(10, 0), ny(10, 5), None, False),  # holiday: wait
    ],
)
def test_stale_quote_policy_follows_calendar(live, start, later, kind, stops):
    engine, now = live
    fake = engine.broker
    now[0] = start
    fake.days[start.astimezone(NY).date()] = kind
    fake.set_price("AAPL", D(100))
    bounded(engine.stop_flag, now, later=later)
    if stops:
        with pytest.raises(InputError, match="stale"):
            service.run(engine, GRID)
    else:
        service.run(engine, GRID)
    assert not engine.db.orders(live=True)


def test_stale_premarket_waits_then_fresh_quote_trades(live):
    engine, now = live
    fake = engine.broker
    now[0] = ny(9, 0)
    fake.prices["AAPL"] = Quote(D(100), ny(8, 0))
    calls = []

    def wait(_):
        calls.append(None)
        if len(calls) == 2:
            now[0] = ny(9, 31)
            fake.set_price("AAPL", D(100))
        if len(calls) == 4:
            engine.stop_flag.set()

    engine.stop_flag.wait = wait
    service.run(engine, GRID)
    assert len(sent(fake)) == 4 and all(o.created >= ny(9, 31) for o in engine.db.orders())


def test_partial_fill_during_cancellation_is_kept(live):
    engine, now = live
    fake = engine.broker
    first = []

    def partial(key):
        """The first order cancelled fills one share while the cancel is in flight."""
        if not first and fake.book[key].status not in FINISHED:
            first.append(key)
            fake.fill(key, 1)
        FakeBroker.cancel(fake, key)

    fake.cancel.side_effect = partial
    bounded(engine.stop_flag, now, later=now[0] + timedelta(seconds=180))
    with pytest.raises(InputError, match="stale"):
        service.run(engine, GRID)
    (filled,) = [o for o in engine.db.orders() if o.id == first[0]]
    assert (filled.status, filled.filled) == ("CANCELED", 1)
    assert sum(engine.held) == 1 == fake.positions()["AAPL"].qty
    assert all(o.side == "BUY" and o.price is not None for o in sent(fake)), "no market sell"
    assert not engine.db.orders(live=True) and not fake.open_orders()
    restarted = Engine(fake, engine.db, engine.clock, Event(), watchlist=False)
    assert sum(restarted.held) == 1 and not restarted.cancelling


def test_unconfirmed_cancellation_after_stale_quote_blocks_restart(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "sleep", lambda _: None)
    monkeypatch.setattr(service, "CYCLE_SECONDS", 0)
    now = [ny(10, 0)]
    monkeypatch.setattr(service, "datetime", Mock(now=lambda _: now[0]))
    fake = FakeBroker(lambda: now[0])
    fake.set_price("AAPL", D(100))
    fake.delay_cancel = True
    fake.place = Mock(wraps=fake.place)

    def connect(config, state, stop):
        bounded(stop, now, later=now[0] + timedelta(seconds=180))
        return fake

    monkeypatch.setattr(broker, "Broker", Mock(side_effect=connect))
    assert service.main(SANDBOX) == 1
    err = capsys.readouterr().err
    assert "AAPL quote is missing, invalid or stale" in err and "unconfirmed" in err
    with service.closing(Store(tmp_path / "state" / "grid.db")) as db:
        assert len(db.pending()) == 4 and len(db.orders(live=True)) == 4
    assert len(fake.open_orders()) == 4
    assert all(o.side == "BUY" and o.price is not None for o in sent(fake)), "no market sell"
    assert service.main(SANDBOX) == 1
    assert "Unfinished orders" in capsys.readouterr().err
    assert fake.place.call_count == 4


@pytest.fixture
def adapter(live, monkeypatch, tmp_path):
    """`live`, but AAPL quotes come through the real Broker.quotes and quote(row) parser.

    Only the SDK snapshot reply is mocked. `bad` holds rows to return before valid ones resume.
    """
    engine, now = live
    data = Mock()
    monkeypatch.setattr(broker, "ApiClient", Mock())
    monkeypatch.setattr(broker, "TradeClient", Mock(return_value=Mock()))
    monkeypatch.setattr(broker, "DataClient", Mock(return_value=data))
    broker.TradeClient.return_value.account_v2.get_account_list.return_value.json.return_value = [
        {"account_id": "TEST"}
    ]
    config = tmp_path / "test-keys"
    config.write_text(f"WEBULL_APP_KEY=k\nWEBULL_APP_SECRET=s\nWEBULL_ENDPOINT={broker.SANDBOX}\n")
    real = broker.Broker(config, tmp_path, Event())
    bad = []

    def snapshot(symbols, market):
        assert (symbols, market) == ("AAPL", "US_STOCK")
        if bad and isinstance(bad[0], Exception):
            raise bad.pop(0)
        rows = bad.pop(0) if bad else [valid(now[0])]
        return Mock(json=Mock(return_value=rows))

    data.market_data.get_snapshot.side_effect = snapshot
    engine.broker.quotes = real.quotes
    yield engine, now, bad


def valid(when, **row):
    return {"symbol": "AAPL", "price": "100", "last_trade_time": int(when.timestamp() * 1000), **row}


def watch(engine, limit=6, then=None):
    """Replace the cycle wait; record how many cancels were requested before each wait."""
    waits = []

    def wait(_):
        waits.append(engine.broker.cancel.call_count)
        if len(waits) == 1 and then:
            then()
        if len(waits) >= limit:
            engine.stop_flag.set()
        return engine.stop_flag.is_set()

    engine.stop_flag.wait = wait
    return waits


NOW = ny(10, 0)
BAD_ROWS = {
    "price missing": [{k: v for k, v in valid(NOW).items() if k != "price"}],
    "price null": [valid(NOW, price=None)],
    "price nonnumeric": [valid(NOW, price="abc")],
    "price NaN": [valid(NOW, price="NaN")],
    "price Infinity": [valid(NOW, price="Infinity")],
    "price -Infinity": [valid(NOW, price="-Infinity")],
    "timestamp malformed": [valid(NOW, last_trade_time="not-a-time")],
    "timestamp fractional": [valid(NOW, last_trade_time="1.5")],
    "symbol missing": [],
}


@pytest.mark.parametrize("count", [1, 5])
@pytest.mark.parametrize("rows", BAD_ROWS.values(), ids=BAD_ROWS.keys())
def test_unusable_snapshot_row_cancels_in_the_same_cycle(adapter, rows, count):
    """One (or five) malformed AAPL rows after a good cycle, then valid rows again."""
    engine, now, bad = adapter
    fake = engine.broker
    first = []

    def partial(key):
        if not first:
            first.append(key)
            fake.fill(key, 1)
        FakeBroker.cancel(fake, key)

    fake.cancel.side_effect = partial
    waits = watch(engine, then=lambda: bad.extend([rows] * count))
    with pytest.raises(InputError, match="AAPL quote is missing, invalid or stale"):
        service.run(engine, GRID)
    assert waits == [0], "cancel in the bad cycle, before another normal wait"
    orders = engine.db.orders()
    assert len(sent(fake)) == len(orders) == 4
    assert {c.args[0] for c in fake.cancel.call_args_list} == {o.id for o in orders}
    assert all(o.side == "BUY" and o.price is not None for o in sent(fake)), "no market sell"
    assert not engine.db.orders(live=True) and not engine.db.pending() and not fake.open_orders()
    assert sum(engine.held) == 1 == fake.positions()["AAPL"].qty, "partial fill kept"


@pytest.mark.parametrize(
    "start,later,kind,stops",
    [
        (ny(15, 50), ny(15, 57), "FULL_DAY", True),
        (ny(15, 50), ny(16, 1), "FULL_DAY", False),
        (ny(12, 50), ny(12, 57), "HALF_DAY", True),
        (ny(12, 50), ny(13, 1), "HALF_DAY", False),
        (ny(8, 0), ny(9, 0), "FULL_DAY", False),
        (ny(10, 0), ny(10, 5), None, False),
    ],
)
def test_unusable_snapshot_row_follows_calendar(adapter, start, later, kind, stops):
    engine, now, bad = adapter
    now[0] = start
    engine.broker.days[start.astimezone(NY).date()] = kind

    def move():
        now[0] = later
        bad.append([valid(later, price=None)])

    waits = watch(engine, limit=3, then=move)
    if stops:
        with pytest.raises(InputError, match="stale"):
            service.run(engine, GRID)
        assert waits == [0]
    else:
        service.run(engine, GRID)
        assert len(waits) == 3 and engine.failures == 0, "waited, then recovered"
    assert not engine.db.orders(live=True)


def test_transient_network_failure_recovers_without_shutdown(adapter):
    engine, now, bad = adapter
    waits = watch(engine, then=lambda: bad.append(TimeoutError()))
    service.run(engine, GRID)  # ends only through the bounded stop
    assert waits == [0] * 6, "no cancellation before the stop"
    assert engine.failures == 0 and len(sent(engine.broker)) == 4
    assert not engine.db.orders(live=True)


def test_unconfirmed_cancellation_after_bad_row_blocks_restart(adapter):
    engine, now, bad = adapter
    fake = engine.broker
    fake.delay_cancel = True
    watch(engine, then=lambda: bad.append([valid(now[0], price=None)]))
    with pytest.raises(Unclear, match="unconfirmed") as exc:
        service.run(engine, GRID)
    assert "AAPL quote is missing" in str(exc.value.__context__)
    assert len(engine.db.pending()) == 4 and len(engine.db.orders(live=True)) == 4
    assert len(fake.open_orders()) == 4
    with pytest.raises(InputError, match="Unfinished"):
        service.run(engine, GRID)
    assert fake.place.call_count == 4


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setattr(service, "sleep", lambda _: None)
    monkeypatch.setattr(service, "CYCLE_SECONDS", 0)

    def clock():
        return datetime(2026, 12, 21, 15, tzinfo=UTC)

    fake = FakeBroker(clock)
    fake.set_price("AAPL", D(100))
    db = Store()
    yield Engine(fake, db, clock, Event(), watchlist=False)
    db.close()


def test_demo_round_trip_offline(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "sleep", lambda _: None)
    assert service.main(["demo"]) == 0
    out = capsys.readouterr().out
    assert out.index("held=12") < out.index("last=102 held=0")
    assert "open grid orders 0" in out
    assert not list(tmp_path.iterdir())


def test_check_never_trades_or_opens_store(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "ROOT", tmp_path)
    api = Mock(wraps=engine.broker)
    monkeypatch.setattr(broker, "Broker", Mock(return_value=api))
    assert service.main(["check"]) == 0
    assert [c[0] for c in api.method_calls] == [
        "cash",
        "positions",
        "open_orders",
        "calendar",
        "quotes",
    ]
    assert not (tmp_path / "state" / "grid.db").exists()
    service.lock_database(tmp_path / "state").unlock()


def test_stop_mid_send_cancels_and_reconciles(engine, monkeypatch):
    place = engine.broker.place

    def interrupt(order):
        place(order)
        engine.stop_flag.set()

    monkeypatch.setattr(engine.broker, "place", interrupt)
    service.run(engine, GRID)
    assert [o.status for o in engine.db.orders()] == ["CANCELED"]
    assert not engine.db.pending()
    assert set(engine.quotes) == {"AAPL"}


def test_sandbox_command_shares_lock_and_ledger(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "datetime", Mock(now=lambda _: engine.clock()))
    api = engine.broker
    place = api.place

    def connect(config, state, stop):
        def interrupt(order):
            place(order)
            stop.set()

        api.place = interrupt
        return api

    factory = Mock(side_effect=connect)
    monkeypatch.setattr(broker, "Broker", factory)
    args = "sandbox --lower 96 --upper 104 --budget 2000 --floor 93 --levels 6 --shares 3".split()
    state = tmp_path / "state"
    lock = service.lock_database(state)
    try:
        assert service.main(args) == 1
        factory.assert_not_called()
    finally:
        lock.unlock()
    assert service.main(args) == 0
    with service.closing(Store(state / "grid.db")) as db:
        assert db.grid()[1] == GRID
        assert [order.status for order in db.orders()] == ["CANCELED"]


def test_outage_triggers_shutdown(engine, monkeypatch):
    original = engine.broker.quotes
    quotes = Mock(side_effect=[original(["AAPL"]), original(["AAPL"])] + [Unclear()] * 8)
    monkeypatch.setattr(engine.broker, "quotes", quotes)
    with pytest.raises(InputError, match="paused"):
        service.run(engine, GRID)
    assert engine.failures >= 5
    assert engine.db.orders() and not engine.db.orders(live=True)


def test_refuse_existing_orders_without_canceling(engine):
    engine.broker.place(Order("external", "AAPL", "BUY", 1, D(10)))
    with pytest.raises(InputError, match="Unfinished"):
        service.run(engine, GRID)
    assert "external" in engine.broker.open_orders()
    assert not engine.db.orders()


def test_unmatched_shares_do_not_start(engine):
    engine.broker.stock["AAPL"] = Position(1)
    with pytest.raises(InputError, match="shares differ"):
        service.run(engine, GRID)
    assert not engine.db.orders()


def test_unconfirmed_shutdown_blocks_restart(engine):
    engine.broker.delay_cancel = True
    with pytest.raises(Unclear, match="unconfirmed"):
        service.run(engine, GRID, demo=True)
    assert engine.db.pending()
    with pytest.raises(InputError, match="Unfinished"):
        service.run(engine, GRID)


def test_floor_keeps_shares(engine, monkeypatch):
    def drop(_):
        engine.broker.set_price("AAPL", D(92))

    monkeypatch.setattr(engine.stop_flag, "wait", drop)
    with pytest.raises(InputError, match="floor"):
        service.run(engine, GRID)
    assert sum(engine.held) > 0
    assert all(o.side == "BUY" for o in engine.db.orders())
    assert not engine.broker.open_orders()


@pytest.mark.parametrize("value", ["NaN", "0", "-1", "1.001", "Inf", "bad"])
def test_invalid_amount_refused_before_connection(value):
    with pytest.raises(SystemExit) as exc:
        service.main(
            [
                "sandbox",
                "--budget",
                value,
                "--lower",
                "96",
                "--upper",
                "104",
                "--floor",
                "93",
                "--levels",
                "6",
                "--shares",
                "3",
            ]
        )
    assert exc.value.code == 2
