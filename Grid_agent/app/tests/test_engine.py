import random
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from threading import Event
from unittest.mock import Mock
from uuid import UUID

import pytest

from gridapp.engine import Engine
from gridapp.fake import FakeBroker
from gridapp.grid import Grid, InputError, Order
from gridapp.models import InvalidSymbol, Position, Quote, Report, Unclear, Refused
from gridapp.store import Store

G = Grid("KO", D(10), D("12.10"), 2, 3, D(63), D(9), True)
NOW = datetime(2026, 12, 21, 15, tzinfo=UTC)
TICKET = ("KO", "BUY", 2, D(8))
SALE_WAIT = (
    "Waiting up to 60 seconds for the account to confirm a recent sale. "
    "Selling resumes by itself."
)


@pytest.fixture
def e():
    clock = Mock(return_value=NOW)
    db = Store()
    b = FakeBroker(clock)
    b.set_price("KO", D(12))
    engine = Engine(b, db, clock, Event())
    engine.cycle()
    yield engine
    db.close()


def advance(e, seconds, price=12):
    e.clock.return_value += timedelta(seconds=seconds)
    e.broker.set_price("KO", D(price))
    e.cycle()


def run(e, grid=G):
    e.start(grid)
    e.cycle()
    return e.db.orders(live=True)


def manual(e, ticket=TICKET):
    e.preview(*ticket)
    e.manual(*ticket)


def logs(e):
    return " ".join(m for _, m in e.db.logs())


def test_order_life_1_commit_new_before_send_order_life_2_accepted(e, monkeypatch):
    send = e.broker.place

    def inspect(o):
        assert not e.db.db.in_transaction
        assert e.db.orders()[-1] == o and o.status == "NEW"
        assert len(o.id) == 32 and UUID(o.id).version == 4
        send(o)

    monkeypatch.setattr(e.broker, "place", inspect)
    manual(e)
    assert e.db.orders()[0].status == "SUBMITTED"


def test_order_life_2_unclear_found_later_only_once(e):
    e.broker.fail = "unclear"
    manual(e)
    assert e.db.orders()[0].status == "NEW"
    assert e.error
    advance(e, 5)
    assert e.db.orders()[0].status == "SUBMITTED"
    advance(e, 70)
    assert len(e.broker.book) == len(e.db.orders()) == 1


def test_order_life_2_unclear_never_arrived(e):
    e.broker.fail = "lost"
    manual(e)
    advance(e, 1)
    advance(e, 299)
    assert e.db.orders()[0].status == "NEW"
    advance(e, 2)
    e.cycle()
    (o,) = e.db.orders()
    assert (o.status, o.reason) == ("FAILED", "never arrived")
    assert not e.broker.book


def test_order_life_3_open_then_detail_never_regress_order_life_4_unknown(e):
    manual(e)
    (o,) = e.db.orders()
    b = e.broker
    b.fill(o.id, 1)
    b.detail = Mock(return_value=Report("PARTIAL_FILLED", 1))
    b.open_orders = Mock(return_value={o.id: Report("PARTIAL_FILLED", 1)})
    e.cycle()
    b.detail.assert_not_called()
    b.open_orders.return_value = {}
    b.detail.return_value = Report("WAITING", 0)
    e.cycle()
    b.detail.assert_called_once_with(o.id)
    assert e.db.orders(live=True)[0].filled == 1
    assert "unknown" in logs(e).lower()
    b.detail.return_value = Report("CANCELLED", 1)
    e.cycle()
    assert e.db.orders(live=True)
    e.cycle()
    assert e.db.orders()[0].status == "CANCELED"
    assert not e.db.orders(live=True)


def test_order_life_6_absent_after_cancel_is_live_and_late_fill_counts(e):
    manual(e)
    (o,) = e.db.orders()
    e.broker.delay_cancel = True
    e.cancel(o.id)
    original = e.broker.book.pop(o.id)
    advance(e, 100)
    assert e.db.orders(live=True)
    e.broker.book[o.id] = original
    e.broker.fill(o.id, 2)
    e.cycle()
    assert e.db.orders()[0].status == "FILLED"


def test_s2_restart_reconciles_before_resume_and_locks_settings(e):
    orders = run(e)
    e.broker.fill(orders[0].id, 2)
    new = Engine(e.broker, e.db, e.clock, Event())
    assert new.state == "Stopped"
    new.cycle()
    assert sum(new.held) == 2 and len(new.db.orders()) == 2
    with pytest.raises(ValueError, match="settings"):
        new.start(replace(G, shares=1))
    new.start(G)
    new.cycle()
    assert len(new.db.orders()) == 2
    with pytest.raises(ValueError):
        new.start(G)
    new.stop()
    new.cycle()
    new.cycle()
    with pytest.raises(ValueError, match="settings"):
        new.start(replace(G, symbol="SPY"))


@pytest.mark.parametrize(
    "hour,minute,kind,allowed",
    [
        (14, 30, "FULL_DAY", False),
        (14, 31, "FULL_DAY", True),
        (20, 56, "FULL_DAY", False),
        (20, 54, "FULL_DAY", True),
        (17, 54, "HALF_DAY", True),
        (17, 56, "HALF_DAY", False),
        (15, 0, None, False),
        (15, 0, "UNKNOWN", False),
    ],
)
def test_s3_new_york_hours_and_half_day(e, hour, minute, kind, allowed):
    e.start(G)
    e.broker.calendar = Mock(return_value=kind)
    advance(e, 86400 + ((hour - 15) * 60 + minute) * 60)
    assert bool(e.db.orders()) == allowed


def test_s3_unreadable_calendar_closes_market(e):
    e.start(G)
    e.broker.calendar = Mock(side_effect=Unclear())
    advance(e, 86400)
    assert not e.market_open and not e.db.orders() and e.error


@pytest.mark.parametrize(
    "price,age",
    [(None, 0), (D(0), 0), (D(-1), 0), (D("NaN"), 0), (D("Infinity"), 0), (D(12), 121), (D(8), 121)],
)
def test_s4_bad_price_no_orders_or_floor(e, price, age):
    e.start(G)
    e.broker.prices["KO"] = Quote(price, NOW - timedelta(seconds=age))
    e.cycle()
    assert e.state == "Running" and not e.db.orders()
    assert "price" in e.error.lower()
    with pytest.raises(ValueError):
        manual(e)


def test_s5_attempt_limits_then_floor_exit(e):
    for i in range(44):
        e.db.save(Order(str(i), "KO", "BUY", 1, D(5), status="FAILED", created=NOW))
    assert len(run(e)) == 1
    e.broker.set_price("AAPL", D(100))
    for _ in range(3):
        manual(e, ("AAPL", "BUY", 1, D(5)))
    with pytest.raises(ValueError, match="48"):
        manual(e)
    advance(e, 3, 9)
    e.cycle()
    assert e.db.count(NOW) == 49
    assert e.db.orders()[-1].price is None


def test_s6_never_sells_more_than_account_holds_or_uses_grid_shares(e):
    e.broker.stock["KO"] = Position(7, D(10))
    run(e)
    advance(e, 3, 11)
    assert sum(e.held) == 3
    manual(e, ("KO", "SELL", 3, D(15)))
    with pytest.raises(ValueError):
        manual(e, ("KO", "SELL", 2, D(15)))
    with pytest.raises(ValueError):
        manual(e, ("KO", "SELL", 1, D(10)))
    with pytest.raises(ValueError):
        manual(e, ("KO", "BUY", 1, D(16)))


def test_s6_mismatch_three_cycles_no_sell_then_stop(e):
    first, _ = run(e)
    e.broker.fill(first.id, 3)
    e.broker.stock["KO"] = Position(2)
    for _ in range(2):
        e.cycle()
        assert e.state == "Running" and len(e.db.orders()) == 2
    e.cycle()
    assert e.state != "Running" and "fewer" in e.error


def test_s7_stop_flag_between_two_orders(e):
    send = e.broker.place

    def first(o):
        send(o)
        e.stop_flag.set()

    e.broker.place = first
    run(e)
    assert len(e.db.orders()) == 1
    e.stop()
    e.cycle()
    e.cycle()
    assert e.state == "Stopped"


def test_s7_s10_repeat_cancels_grid_then_all_never_outside_orders(e):
    b = e.broker
    b.place(Order("outside", "KO", "BUY", 1, D(5)))
    manual(e)
    run(e)
    b.delay_cancel = True
    b.cancel = Mock(wraps=b.cancel)
    e.stop()
    assert e.state == "Stopping"
    e.cycle()
    assert b.cancel.call_count == 4
    b.delay_cancel = False
    e.cycle()
    e.cycle()
    e.cycle()
    assert e.state == "Stopped" and len(b.open_orders()) == 2
    with pytest.raises(ValueError):
        e.cancel("outside")
    e.stop(all_orders=True)
    e.cycle()
    assert list(b.open_orders()) == ["outside"]


def test_s8_floor_during_fills_waits_then_single_market_and_partial_remainder(e):
    first, second = run(e)
    b = e.broker
    b.fill(first.id, 1)
    b.delay_cancel = True
    b.prices["KO"] = Quote(D(9), NOW)
    e.cycle()
    assert e.state == "Stopping" and len(b.book) == 2
    b.fill(second.id, 2)
    b.delay_cancel = False
    e.cycle()
    e.cycle()
    e.cycle()
    (sale,) = e.db.orders(live=True)
    assert sale.price is None and sale.qty == 3 and sale.side == "SELL"
    b.fill(sale.id, 1)
    e.cycle()
    assert len(b.book) == 3
    b.cancel(sale.id)
    e.cycle()
    advance(e, 60, 10)
    (rest,) = e.db.orders(live=True)
    assert rest.qty == 2
    advance(e, 3, 10)
    assert sum(e.held) == 0 and e.state == "Stopped"


def test_s8_floor_keeps_shares_unchecked_then_user_sale_regular_hours(e):
    run(e, replace(G, sell_floor=False))
    advance(e, 3, 8)
    e.cycle()
    assert e.state == "Stopped" and sum(e.held) == 6
    e.sell(e.gid, 6)
    advance(e, 7 * 3600)
    assert not e.db.orders(live=True)
    advance(e, 17 * 3600)
    assert e.db.orders(live=True)[0].price is None


def test_order_life_2_s9_refusal_stops_with_reason(e):
    e.broker.fail = "refused"
    run(e)
    (o,) = e.db.orders()
    assert o.status == "FAILED" and o.reason and o.reason in e.error and "refused" in e.error
    assert e.state == "Stopped"


def test_s9_s13_five_failed_cycles_stop_keep_cancelling_hide_account(e):
    run(e)
    e.broker.delay_cancel = True
    e.broker.cancel = Mock(wraps=e.broker.cancel)
    read = e.broker.cash
    e.broker.cash = Mock(side_effect=Refused("account SECRET_ACCOUNT"))
    for _ in range(4):
        e.cycle()
        assert e.state == "Running"
    e.cycle()
    assert e.state == "Stopping" and "5" in e.error
    e.cycle()
    assert e.broker.cancel.call_count >= 4
    assert "SECRET_ACCOUNT" not in logs(e) + e.error
    e.broker.cash = read
    e.broker.delay_cancel = False
    e.cycle()
    e.cycle()
    e.cycle()
    assert e.state == "Stopped" and len(e.db.orders()) == 2


def test_s13_log_orders_cancel_fill_stop_with_utc(e):
    first, _ = run(e)
    e.broker.fill(first.id, 1)
    e.cycle()
    e.stop()
    for word in ["buy", "cancel", "fill", "stop"]:
        assert word in logs(e).lower()
    assert all(t == NOW for t, _ in e.db.logs())


def test_partial_buy_expires_end_of_day_partial_sell_replaced_for_remainder(e):
    first, _ = run(e)
    b = e.broker
    b.fill(first.id, 2)
    e.cycle()
    assert len(b.book) == 2
    advance(e, 7 * 3600, 11)
    assert len(b.book) == 2
    advance(e, 17 * 3600, 11)
    sell = next(o for o in e.db.orders() if o.side == "SELL")
    assert (sell.side, sell.qty, sell.price) == ("SELL", 2, D("12.1"))
    b.fill(sell.id, 1)
    e.cycle()
    assert len(b.book) == 4
    b.cancel(sell.id)
    e.cycle()
    advance(e, 60, 11)
    assert e.db.orders()[-1].qty == 1


def test_jump_several_levels_leaves_distant_orders(e):
    g = replace(G, n=10, upper=D(20), budget=D(500))
    e.broker.set_price("KO", D(21))
    assert len(run(e, g)) == 5
    advance(e, 3, 11)
    assert sum(e.held) == 15
    assert len([o for o in e.db.orders(live=True) if o.side == "SELL"]) == 5
    advance(e, 3, 21)
    assert sum(e.held) == 0
    assert any(o.price == 10 for o in e.db.orders(live=True))


def test_manual_preview_required_same_valid_ticket_and_settled_cash(e):
    with pytest.raises(ValueError):
        e.manual(*TICKET)
    e.preview(*TICKET)
    with pytest.raises(ValueError):
        e.manual("KO", "BUY", 1, D(8))
    for ticket in [
        ("KO", "SHORT", 1, D(8)),
        ("KO", "SELL", 0, D(8)),
        ("KO", "BUY", 2, D(-1)),
        ("KO", "BUY", 1.5, D(8)),
    ]:
        with pytest.raises(ValueError):
            e.preview(*ticket)
    e.broker.balance = D(5)
    with pytest.raises(ValueError):
        manual(e)
    with pytest.raises(ValueError):
        e.start(G)


@pytest.mark.parametrize("seed", [17, 61, 907])
def test_random_moves_partial_unclear_restart_invariants(e, seed, monkeypatch):
    faults = random.Random(seed+1)
    injected = set()

    def fail_once(patch, target, method, error):
        original = getattr(target,method)
        def fail(*args,**kwargs):
            setattr(target,method,original)
            injected.add(type(error))
            raise error
        patch.setattr(target,method,fail)

    rng = random.Random(seed)
    g = replace(G, n=6, upper=D(18), budget=D(300))
    b = e.broker
    run(e, g)
    b.days[(NOW + timedelta(days=1)).date()] = "HALF_DAY"
    feeds = ("positions", "cash", "list", "detail")
    expired = 0
    for step in range(150):
        b.release(*feeds)
        if step and step % 50 == 0:
            e.clock.return_value = NOW + timedelta(days=step // 50 - 1, hours=7)
            b.expire()
            expired += sum(o.status == "CANCELED" for o in b.book.values())
            e.cycle()
            e.cycle()
            e.clock.return_value = NOW + timedelta(days=step // 50)
            b.set_price("KO", D(16))
        if step % 30 == 0:
            e = Engine(b, e.db, e.clock, Event())
            e.cycle()
            if e.state == "Stopping":
                advance(e, 301, 16)
                e.cycle()
            e.start(g)
        b.fail = rng.choice([None, "lost", "unclear", None])
        b.delay(*rng.sample(feeds, rng.randrange(5)))
        live = [o for o in b.book.values() if o.status in ("SUBMITTED", "PARTIAL_FILLED")]
        if live and rng.randrange(2):
            order = rng.choice(live)
            b.fill(order.id, rng.randint(1, order.remaining))
        with monkeypatch.context() as patch:
            if faults.randrange(5)==0:
                fail_once(patch,e.db,"save",sqlite3.OperationalError())
            if faults.randrange(6)==0:
                name=faults.choice(["open_orders","detail","cash","positions","quotes"])
                fail_once(patch,b,name,Unclear())
            advance(e, 10, rng.randrange(10, 21))
        assert all(0 <= v <= g.shares for v in e.held)
        true = [0] * g.n
        for o in b.book.values():
            true[o.level] += o.filled if o.side == "BUY" else -o.filled
        assert all(0 <= v <= g.shares for v in true)
        assert sum(true) == b.stock.get("KO", Position(0)).qty
        live = [o for o in b.book.values() if o.status in ("SUBMITTED", "PARTIAL_FILLED")]
        reserved = sum(o.price * o.remaining for o in live if o.side == "BUY")
        assert D(100000) - b.balance + reserved <= g.budget
        assert sum(o.remaining for o in live if o.side == "SELL") <= sum(true)
        for orders in (live, e.db.orders(live=True)):
            assert len({(o.level, o.side) for o in orders}) == len(orders)
    assert injected=={sqlite3.OperationalError,Unclear}
    b.release(*feeds)
    b.fail=None
    e.clock.return_value=NOW+timedelta(days=3)
    b.set_price("KO",D(16))
    e.cycle()
    manual(e)
    e.clock.return_value+=timedelta(hours=7)
    b.expire()
    expired += sum(o.status=="CANCELED" for o in b.book.values())
    assert expired>0
    e.clock.return_value=NOW+timedelta(days=4)
    b.set_price("KO",D(16))
    e.cycle()
    manual(e)
    assert b.open_orders()
    with monkeypatch.context() as patch:
        fail_once(patch,e.db,"request_cancel",sqlite3.OperationalError())
        with pytest.raises(sqlite3.OperationalError):
            e.stop(all_orders=True)
        fail_once(patch,b,"cancel",Unclear())
        e.cycle()
    for _ in range(6):
        advance(e, 61, 16)
    assert e.state=="Stopped" and not b.open_orders()
    assert not e.db.pending() and not e.db.orders(live=True)


def test_s8_manual_buy_blocks_floor_sale_until_confirmed_canceled(e):
    manual(e)
    run(e)
    advance(e, 1, 9)
    assert e.state == "Stopping" and len(e.db.orders()) == 3
    assert not e.broker.open_orders()
    e.cycle()
    assert len(e.db.orders()) == 3
    e.cycle()
    assert e.db.orders()[-1].price is None


def test_s7_restart_keeps_trying_requested_cancellation(e):
    manual(e)
    e.broker.delay_cancel = True
    e.stop(all_orders=True)
    e.broker.delay_cancel = False
    new = Engine(e.broker, e.db, e.clock, Event())
    new.cycle()
    assert not e.broker.open_orders()


def test_s3_crossing_closing_buffer_between_orders(e):
    e.clock.return_value = NOW.replace(hour=20, minute=54, second=59)
    e.broker.set_price("KO", D(12))
    place = e.broker.place

    def slow(o):
        place(o)
        e.clock.return_value += timedelta(seconds=2)

    e.broker.place = slow
    run(e)
    assert len(e.broker.book) == 1


def test_order_life_3_missing_cancel_fill_must_not_lose_late_shares(e):
    manual(e)
    e.broker.open_orders = Mock(return_value={})
    e.broker.detail = Mock(return_value=Report("CANCELED"))
    e.cycle()
    assert e.db.orders(live=True) and e.error


def test_s9_refused_exit_never_restarts_by_itself(e):
    run(e)
    e.broker.fail = "refused"
    advance(e, 1, 9)
    e.cycle()
    assert e.state == "Stopped" and len(e.db.orders()) == 3


def test_order_life_3_explicit_fill_count_wins_over_status(e):
    first, _ = run(e)
    e.broker.fill(first.id, 1)
    e.broker.book[first.id] = replace(e.broker.book[first.id], status="FILLED")
    e.cycle()
    assert sum(e.held) == 1
    assert first.id in [o.id for o in e.db.orders(live=True)]
    assert all(o.side == "BUY" for o in e.db.orders())


def test_order_life_2_seen_cancellation_cannot_revert_to_never_arrived(e):
    e.broker.fail = "lost"
    manual(e)
    e.broker.detail = Mock(side_effect=[Report("CANCELED"), None, None])
    e.cycle()
    advance(e, 1)
    advance(e, 65)
    assert e.db.orders(live=True)


def test_s6_s9_unreliable_detail_blocks_sells_not_other_reconciliation(e):
    first, second = run(e)
    e.broker.book.pop(first.id)
    e.broker.fill(second.id, 2)
    e.broker.open_orders = Mock(return_value=e.broker.open_orders())
    e.broker.detail = Mock(side_effect=Unclear())
    e.cycle()
    assert e.db.orders()[1].filled == 2
    assert len(e.db.orders()) == 2 and e.error


def test_s9_refusal_on_detail_stops_and_persists_reason(e):
    first, _ = run(e)
    e.broker.book[first.id] = replace(e.broker.book[first.id], status="FAILED")
    e.cycle()
    assert e.state == "Stopping" and e.db.orders()[0].reason
    assert "refused" in e.error


def test_s7_cancel_failure_retries_when_reads_fail_too(e):
    run(e)
    e.broker.cancel = Mock(side_effect=Unclear())
    e.stop()
    assert e.error and e.state == "Stopping"
    e.broker.open_orders = Mock(side_effect=Unclear())
    e.cycle()
    assert e.broker.cancel.call_count == 4


def test_s6_manual_reserves_grid_holdings_even_without_live_sell(e):
    run(e)
    advance(e, 1, 11)
    e.stop()
    e.cycle()
    e.cycle()
    with pytest.raises(ValueError, match="grid"):
        manual(e, ("KO", "SELL", 1, D(13)))


def test_s8_floor_stops_even_if_calendar_cannot_be_read(e):
    run(e)
    e.broker.calendar = Mock(side_effect=Unclear())
    e.broker.set_price("KO", D(8))
    advance(e, 86400, 8)
    assert e.state != "Running" and not e.db.orders(live=True)
    assert not e.market_open


def test_s7_stop_between_commit_and_place_no_send(e, monkeypatch):
    save = e.db.save

    def persist(order):
        save(order)
        e.stop_flag.set()

    monkeypatch.setattr(e.db, "save", persist)
    manual(e)
    assert not e.broker.book
    assert e.db.orders()[0].status == "FAILED"


def test_s4_missing_price_while_stopped_exit_waits_until_fresh(e):
    run(e)
    advance(e, 2, 11)
    e.sell(e.gid, 6)
    e.broker.prices.clear()
    e.cycle()
    e.cycle()
    assert not e.db.orders(live=True)
    assert "price" in e.error


def test_s8_stale_sell_command_must_not_liquidate_replacement_grid(e):
    e.start(G)
    old = e.gid
    e.stop()
    e.start(replace(G, symbol="AAPL"))
    with pytest.raises(ValueError):
        e.sell(old, 6)
    assert e.state == "Running"


def test_s8_sell_requires_grid_and_no_other_exit(e):
    with pytest.raises(ValueError):
        e.sell(None, 0)
    run(e)
    e.sell(e.gid, 6)
    with pytest.raises(ValueError):
        e.sell(e.gid, 6)


def test_order_life_3_filled_missing_quantity_and_bad_overfill(e):
    manual(e)
    (o,) = e.db.orders()
    e.broker.open_orders = Mock(return_value={o.id: Report("PARTIAL_FILLED", o.qty + 1)})
    e.cycle()
    assert e.error and e.db.orders()[0].filled == 0
    e.broker.open_orders.return_value = {o.id: Report("FILLED")}
    e.cycle()
    assert e.db.orders()[0].filled == o.qty


def test_s3_s4_removed_symbol_still_checked_for_stale_price_when_calendar_fails(e):
    e.db.remove(G.symbol)
    run(e)
    e.broker.calendar = Mock(side_effect=Unclear())
    e.clock.return_value += timedelta(days=1)
    e.broker.prices[G.symbol] = Quote(D(9), None)
    e.cycle()
    assert "price" in logs(e) and e.state == "Running"


def test_s7_manual_place_also_checks_stop_flag(e):
    e.preview(*TICKET)
    e.stop_flag.set()
    with pytest.raises(ValueError, match="stopped"):
        e.manual(*TICKET)
    assert not e.db.orders()


def test_r01_s6_lagged_position_after_sale_survives_restart(e):
    b = e.broker
    b.stock["KO"] = Position(3, D(10))
    manual(e, ("KO", "SELL", 3, D(13)))
    b.delay("positions")
    advance(e, 1, 14)
    assert b.stock["KO"].qty == 0 and b.positions()["KO"].qty == 3
    new = Engine(b, e.db, e.clock, Event())
    advance(new, 59, 14)
    b.place = Mock(wraps=b.place)
    for qty, message in [(3, SALE_WAIT), (4, "Not enough free shares in the account.")]:
        with pytest.raises(InputError) as error:
            manual(new, ("KO", "SELL", qty, D(15)))
        assert str(error.value) == message
        b.place.assert_not_called()
    b.release("positions")
    b.stock["KO"] = Position(3, D(10))
    advance(new, 1, 14)
    manual(new, ("KO", "SELL", 3, D(15)))


def test_r01_s6_grid_buy_filling_reserved_for_manual_sale(e):
    first, _ = run(e)
    e.broker.delay("list", "detail")
    e.broker.fill(first.id, 2)
    with pytest.raises(ValueError, match="grid"):
        manual(e, ("KO", "SELL", 1, D(14)))


def test_r01_s6_lagged_cash_and_open_buys(e):
    b = e.broker
    b.balance = D(24)
    manual(e)
    with pytest.raises(ValueError, match="cash"):
        manual(e)
    b.delay("cash")
    advance(e, 1, 8)
    assert b.balance == 8 and b.cash() == 24
    with pytest.raises(ValueError, match="cash"):
        manual(e)
    advance(e, 60, 8)
    b.release("cash")
    manual(e, ("KO", "BUY", 1, D(8)))


def test_r01_s6_grid_sell_checks_reserved_and_short_position_independently(e):
    run(e)
    advance(e, 1, 10)
    sale = Order("trial", "KO", "SELL", 1, D(13), e.gid, 0)
    with pytest.raises(ValueError, match="free shares"):
        e._check(sale)
    e.broker.set_price("KO", D(15))
    e.cycle()
    e.stop()
    advance(e, 61, 15)
    e.cycle()
    e.start(G)
    e.cycle()
    e.broker.set_price("KO", D(10))
    e.broker.stock["KO"] = Position(5, D(10))
    e.cycle()
    assert sum(e.held) == 6 and not e.db.orders(live=True)
    with pytest.raises(ValueError, match="free shares"):
        e._check(sale)


def test_r02_order_life_2_wait_cancel_and_last_look_finds_fill(e):
    b = e.broker
    b.fail = "lost"
    manual(e)
    (o,) = e.db.orders()
    b.cancel = Mock()
    b.detail = Mock(side_effect=lambda key: Report("FILLED", 2) if b.cancel.called else None)
    e.cycle()
    advance(e, 299)
    assert e.db.orders(live=True) == [o] and not b.cancel.called
    advance(e, 1)
    b.cancel.assert_called_once_with(o.id)
    e.cycle()
    assert e.db.orders()[0].status == "FILLED"


def test_r03_order_life_3_4_detail_twice_same_fill_despite_lagging_list(e):
    manual(e)
    (o,) = e.db.orders()
    b = e.broker
    b.delay("list")
    e.cancel(o.id)
    b.detail = Mock(
        side_effect=[Report("CANCELED", 0), Report("CANCELLED", 1), Report("CANCELED", 1)]
    )
    e.cycle()
    assert b.detail.call_count == 1 and e.db.orders(live=True)
    e.cycle()
    assert e.db.orders(live=True)[0].filled == 1
    e.cycle()
    assert not e.db.orders(live=True)


def test_r03_order_life_4_reads_between_cycles_do_not_confirm_cancel(e):
    manual(e)
    e.cancel(e.db.orders()[0].id)
    e.cycle()
    e.preview(*TICKET)
    assert e.db.orders(live=True)
    e.cycle()
    assert not e.db.orders(live=True)


def test_r04_order_life_5_stop_is_atomic_before_send(e):

    run(e)
    e.db.db.execute("""CREATE TRIGGER broken BEFORE INSERT ON cancellations
        WHEN (SELECT count(*) FROM cancellations)=1 BEGIN SELECT RAISE(ABORT,'full'); END""")
    e.broker.cancel = Mock()
    with pytest.raises(sqlite3.IntegrityError):
        e.stop()
    assert not e.db.pending()
    assert e.broker.cancel.call_count == 2


def test_r04_order_life_5_new_and_log_rollback_together(e):

    e.db.db.execute("""CREATE TRIGGER broken BEFORE INSERT ON log
        BEGIN SELECT RAISE(ABORT,'full'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        manual(e)
    assert not e.db.orders() and not e.broker.book


def test_r04_order_life_5_fill_and_log_rollback_together(e):

    manual(e)
    (o,) = e.db.orders()
    e.broker.fill(o.id, 1)
    e.db.db.execute("""CREATE TRIGGER broken BEFORE UPDATE ON orders
        BEGIN SELECT RAISE(ABORT,'full'); END""")
    try:
        e.cycle()
    except sqlite3.IntegrityError:
        pass
    assert "Filled" not in logs(e) and e.db.orders() == [o]


@pytest.mark.parametrize("floor", [False, True])
def test_r05_s8_exit_cancels_manual_buys_and_blocks_both_sides(e, floor):
    manual(e)
    key = e.db.orders()[0].id
    run(e)
    e.broker.set_price("KO", D(9))
    if not floor:
        e.sell(e.gid, 6)
    e.cycle()
    assert e.broker.book[key].status == "CANCELED"
    for side in ["BUY", "SELL"]:
        with pytest.raises(ValueError, match="exit"):
            manual(e, ("KO", side, 1, D(14)))
    e.cycle()
    e.cycle()
    assert e.db.orders(live=True)[0].price is None


def test_r06_s8_preview_triggers_floor_even_for_another_symbol(e):
    run(e)
    e.broker.prices["KO"] = Quote(D(9), NOW)
    e.broker.set_price("SPY", D(20))
    e.preview("SPY", "BUY", 1, D(10))
    assert e.state == "Stopping" and not e.broker.open_orders()


def test_r07_s6_first_shortfall_cancels_resting_sales(e):
    run(e)
    advance(e, 1, 10)
    assert len(e.broker.open_orders()) == 2
    e.broker.stock["KO"] = Position(4, D(10))
    e.cycle()
    assert not e.broker.open_orders() and e.running


def test_s6_late_position_after_a_buy_keeps_covered_sales(e):
    run(e)
    advance(e, 1, 11)
    (sale,) = [o for o in e.db.orders(live=True) if o.side == "SELL"]
    e.broker.positions = Mock(return_value={"KO": Position(3, D(11))})
    advance(e, 1, 10)
    assert sum(e.held) == 6
    live = e.db.orders(live=True)
    assert [o.id for o in live] == [sale.id] and not e.db.pending()


def test_order_life_3_cancelling_order_uses_detail_beside_a_live_one(e):
    first, second = run(e)
    e.cancelling.add(first.id)
    stale = {o.id: Report("SUBMITTED", 0) for o in (first, second)}
    e.broker.open_orders = Mock(return_value=stale)
    e.broker.cancel(first.id)
    for _ in range(2):
        e._refresh(True)
    assert [o.id for o in e.db.orders(live=True)] == [second.id]


def test_r08_s2_resume_invested_budget_still_checks_each_buy(e):
    e.broker.balance = D(63)
    run(e)
    advance(e, 1, 11)
    e.stop()
    e.cycle()
    e.cycle()
    e.cycle()
    e.broker.balance = D(20)
    e.start(G)
    e.cycle()
    assert e.running and [o.side for o in e.db.orders(live=True)] == ["SELL"]


def test_r09_s9_start_reads_refusal_and_stays_stopped(e):
    first, _ = run(e)
    b = e.broker
    b.book[first.id] = replace(b.book[first.id], status="FAILED")
    new = Engine(b, e.db, e.clock, Event())
    with pytest.raises(ValueError, match="refused"):
        new.start(G)
    assert not new.running and e.db.orders()[0].reason
    assert not b.open_orders()


@pytest.mark.parametrize("offset,allowed", [(120, True), (121, False), (-120, True), (-121, False)])
def test_r10_s4_price_future_tolerance(e, offset, allowed):
    e.broker.prices["KO"] = Quote(D(12), NOW + timedelta(seconds=offset))
    assert bool(run(e)) == allowed


def test_r12_s15_validate_add_and_isolate_bad_symbol(e):
    from gridapp.models import InvalidSymbol

    b = e.broker
    normal = b.quotes

    def quotes(symbols):
        if "BAD" in symbols:
            raise InvalidSymbol("Bad symbol")
        return normal(symbols)

    b.quotes = quotes
    e.db.add("BAD")
    e.start(G)
    e.cycle()
    assert len(b.book) == 2 and "BAD" in e.error
    e.db.remove("BAD")
    with pytest.raises(ValueError, match="BAD"):
        e.add("BAD")
    assert "BAD" not in e.db.watch
    b.set_price("AMD", D(55))
    e.add("AMD")
    assert "AMD" in e.db.watch


def test_r14_s3_one_calendar_read_per_ny_day(e):
    b = e.broker
    b.calendar = Mock(return_value="FULL_DAY")
    new = Engine(b, e.db, e.clock, Event())
    new.cycle()
    manual(new)
    advance(new, 12 * 3600)
    assert b.calendar.call_count == 1
    advance(new, 3 * 3600)
    assert b.calendar.call_count == 2


def test_r14_s3_unknown_calendar_value_is_not_a_holiday(e):
    e.broker.calendar = Mock(return_value="UNKNOWN")
    new = Engine(e.broker, e.db, e.clock, Event())
    new.cycle()
    assert new.market_open is None and new.error


def test_r15_s14_quiet_nights_dedup_stale_and_cancel(e):
    run(e)
    e.clock.return_value = NOW.replace(hour=22)
    e.cycle()
    assert not e.error
    e.clock.return_value = NOW + timedelta(days=1)
    for _ in range(5):
        e.cycle()
    assert logs(e).count("fresh price") == 1
    manual_ticket = ("KO", "BUY", 1, D(5))
    e.broker.set_price("KO", D(12))
    manual(e, manual_ticket)
    e.broker.delay_cancel = True
    e.stop(all_orders=True)
    count = len(e.db.orders(live=True))
    for _ in range(5):
        e.cycle()
    assert logs(e).count("Cancel requested") == count


def test_r15_s14_same_warning_one_log_line(e):
    e.start(G)
    e.broker.prices.clear()
    for _ in range(5):
        e.cycle()
    assert logs(e).count("fresh price") == 1


def test_r15_s14_repeat_cancels_logged_once(e):
    run(e)
    e.broker.delay_cancel = True
    e.stop()
    e.cycle()
    e.cycle()
    e.cycle()
    assert logs(e).count("Cancel requested") == 2


def test_r16_s9_unexpected_cycle_counts_type_only(e):
    run(e)
    e.broker.cash = Mock(side_effect=RuntimeError("SECRET"))
    for _ in range(5):
        e.cycle()
    assert not e.running and e.failures == 5
    assert "RuntimeError" in logs(e) and "SECRET" not in logs(e)


def test_r20_s14_refusal_survives_chart_error_until_dismissed(e):
    e.broker.fail = "refused"
    run(e)
    message = e.error
    e.cycle()
    assert message and e.error == message
    e.warn("Chart failed")
    assert e.error == message
    e.dismiss()
    assert not e.error


def test_r21_s16_no_individual_grid_cancel_while_running(e):
    first, _ = run(e)
    with pytest.raises(ValueError, match="Stop the grid"):
        e.cancel(first.id)


def test_r22_s8_sell_reconfirms_if_maximum_grew(e):
    e.start(G)
    gid = e.gid
    e.cycle()
    with pytest.raises(ValueError, match="confirm"):
        e.sell(gid, 0)
    assert e.running and not e.db.pending()
    e.sell(gid, 6)
    assert e.exiting


def test_demo_add_checks_simulated_quote(e):
    e.broker.advance(e.db.watch)
    e.add("AMD")
    assert "AMD" in e.db.watch and e.quotes["AMD"].last > 0


def test_s9_unexpected_value_error_keeps_private_text_out(e):
    e.broker.cash = Mock(side_effect=ValueError("PRIVATE"))
    e.cycle()
    assert e.failures == 1 and "ValueError" in e.error
    assert "PRIVATE" not in logs(e)


def test_s7_offline_stop_saves_all_before_reconnect(e):
    run(e)
    offline = Engine(None, e.db, e.clock, Event())
    offline.stop(all_orders=True)
    assert len(e.db.pending()) == 2


def test_s3_s14_simulated_week(e):
    b = e.broker
    b.days[(NOW + timedelta(days=3)).date()] = "HALF_DAY"
    b.days[(NOW + timedelta(days=4)).date()] = None
    b.calendar = Mock(wraps=b.calendar)
    new = Engine(b, e.db, e.clock, Event())
    new.start(G)
    for day in range(7):
        close = 18 if day == 3 else 21
        for minute in range(0, 1440, 5):
            e.clock.return_value = NOW.replace(hour=5) + timedelta(days=day, minutes=minute)
            regular = day < 4 and 570 <= minute < (close - 5) * 60
            if regular:
                b.set_price("KO", D(12))
            new.cycle()
            assert new.market_open == regular
            assert not new.error
            if regular and minute > 570:
                assert len(b.open_orders()) == 2
            else:
                assert not b.open_orders()
    assert len(b.book) == 8 and all(o.status == "CANCELED" for o in b.book.values())
    assert b.calendar.call_count == 7
    assert e.db.db.execute("SELECT count(*) FROM log").fetchone() == (33,)


def test_s6_shortfall_never_attempts_grid_sale(e):
    first, _ = run(e)
    e.broker.fill(first.id, 3)
    e.broker.stock["KO"] = Position(2)
    e._send = Mock(wraps=e._send)
    e.cycle()
    e._send.assert_not_called()


def test_s8_never_attempts_exit_while_grid_sells_live(e):
    run(e)
    advance(e, 1, 10)
    assert all(o.side == "SELL" for o in e.db.orders(live=True))
    e.broker.delay_cancel = True
    e.sell(e.gid, 6)
    e._send = Mock(wraps=e._send)
    e.cycle()
    e._send.assert_not_called()


def test_order_life_3_incomplete_refresh_blocks_otherwise_wanted_sale(e):
    second, first = run(e)
    e.broker.book.pop(first.id)
    e.broker.fill(second.id, 3)
    detail = e.broker.detail

    def unreliable(key):
        if key == first.id:
            raise Unclear()
        return detail(key)

    e.broker.detail = unreliable
    e.cycle()
    assert e.held == [0, 3] and e.failures == 1 and len(e.db.orders()) == 2
    e.broker.detail = detail
    e.cycle()
    assert e.db.orders()[-1].side == "SELL"


def test_s14_restart_unresolved_order_lasts_until_dismissed(e):
    e.broker.fail = "lost"
    manual(e)
    new = Engine(e.broker, e.db, e.clock, Event())
    new.cycle()
    assert "confirm" in new.error.lower()
    message = new.error
    new.warn("Could not load chart.")
    assert new.error == message
    new.dismiss()
    new.cycle()
    assert not new.error


def test_s14_unknown_status_dismissed_stays_dismissed(e):
    manual(e)
    (o,) = e.db.orders()
    e.broker.book[o.id] = replace(o, status="WAITING")
    e.cycle()
    assert "Unknown" in e.error
    e.dismiss()
    e.cycle()
    assert not e.error and logs(e).count("Unknown") == 1


def test_s6_shortfall_cancels_even_if_price_refresh_fails(e):
    run(e)
    advance(e, 1, 10)
    e.broker.stock["KO"] = Position(1)
    e.broker.quotes = Mock(side_effect=Unclear())
    e.cycle()
    assert not e.broker.open_orders()


def test_order_life_3_cancel_detail_when_other_order_list_fails(e):
    manual(e)
    manual(e)
    key = e.db.orders()[0].id
    e.cancel(key)
    e.broker.open_orders = Mock(side_effect=Unclear())
    e.broker.detail = Mock(wraps=e.broker.detail)
    e.cycle()
    e.broker.detail.assert_any_call(key)
    assert e.failures == 1


def test_s11_repeated_stop_still_attempts_each_pending_cancel(e):
    run(e)
    e.broker.delay_cancel = True
    e.stop()
    e.broker.cancel = Mock(wraps=e.broker.cancel)
    e.stop(all_orders=True)
    assert e.broker.cancel.call_count == 2
    assert logs(e).count("Cancel requested") == 2


def test_n3_lag_uses_limit_for_partial_cost_and_expires_in_order(e):
    e.broker.balance = D(20)
    manual(e)
    e.broker.delay("cash")
    (o,) = e.db.orders()
    e.broker.fill(o.id, 1, D(6))
    e.cycle()
    e.broker.fill(o.id, 1, D(8))
    advance(e, 30)
    e.preview("KO", "BUY", 1, D(4))
    with pytest.raises(ValueError, match="cash"):
        e.preview("KO", "BUY", 1, D("4.01"))
    advance(e, 30)
    e.preview("KO", "BUY", 1, D(12))
    with pytest.raises(ValueError, match="cash"):
        e.preview("KO", "BUY", 1, D("12.01"))


def test_r02_order_life_2_prior_stop_still_cancels_before_last_look(e):
    b = e.broker
    b.fail = "lost"
    manual(e)
    e.stop(all_orders=True)
    e.cycle()
    events = []
    b.detail = Mock(side_effect=lambda key: events.append("look"))
    b.cancel = Mock(side_effect=lambda key: events.append("cancel"))
    advance(e, 300)
    e.cycle()
    assert events == ["look", "cancel", "look"]
    assert not e.db.orders(live=True)


def test_r02_order_life_2_final_lookup_is_not_a_second_send(e):
    e.broker.fail = "lost"
    manual(e)
    e.cycle()
    e.broker.cancel = Mock()
    e.broker.detail = Mock(side_effect=[None, Unclear()])
    advance(e, 300)
    assert e.db.orders(live=True) and not e.broker.book
    e.broker.cancel.assert_called_once()
    e.broker.detail = Mock(return_value=None)
    advance(e, 1)
    assert not e.db.orders(live=True)
    e.broker.cancel.assert_called_once()


def test_r06_s8_watchlist_validation_also_checks_floor(e):
    run(e)
    e.db.remove("KO")
    e.broker.prices["KO"] = Quote(D(9), NOW)
    e.add("KO")
    assert e.exiting and not e.broker.open_orders()

@pytest.mark.parametrize("mode",["grid","all","exit"])
def test_n1_stop_retries_rolled_back_cancellations(e,mode):
    grid_orders=run(e)
    manual(e)
    e.db.db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON cancellations
            WHEN (SELECT count(*) FROM cancellations)=1 BEGIN SELECT RAISE(ABORT,'full'); END""")
    e.broker.delay_cancel = True
    with pytest.raises(sqlite3.IntegrityError):
        if mode=="exit":
            e.sell(e.gid,6)
        else:
            e.stop(all_orders=mode=="all")
    assert not e.db.pending() and len(e.broker.open_orders())==3
    assert e.state=="Stopping"
    e.cycle()
    assert e.state=="Stopping" and not e.db.pending()
    e.db.db.execute("DROP TRIGGER fail_second")
    e.broker.delay_cancel = False
    manual_id=e.db.orders()[-1].id
    e.cycle()
    expected={o.id for o in grid_orders}
    if mode!="grid":
        expected.add(manual_id)
    assert e.db.pending()==expected
    assert set(e.broker.open_orders())==({manual_id} if mode=="grid" else set())
    e.cycle()
    e.cycle()
    assert e.state=="Stopped"


def test_n1_exit_does_not_cancel_its_own_market_order(e):
    run(e)
    advance(e,1,9)
    o,=e.db.orders(live=True)
    e.cycle()
    assert o.price is None and o.id in e.broker.open_orders() and not e.db.pending()


def test_n2_listed_buy_blocks_floor_exit_despite_empty_detail(e):
    b=e.broker
    b.delay("list","detail")
    b.fail="unclear"
    manual(e)
    buy=e.db.orders()[0]
    b.delay_cancel=True
    b.release("detail")
    detail=b.detail
    b.detail=lambda key:None if key==buy.id else detail(key)
    run(e)
    advance(e,1,9)
    assert e.exiting and sum(e.held)==6
    b.release("list")
    advance(e,301,9)
    assert {o.id for o in e.db.orders(live=True)}=={buy.id}
    assert list(b.open_orders())==[buy.id]
    b.delay("list")
    b.delayed["list"].clear()
    advance(e,301,9)
    assert e.db.orders()[0].status!="FAILED"
    assert not any(o.price is None for o in b.book.values())


@pytest.mark.parametrize("error",[Unclear,Refused])
def test_n2_unconfirmed_final_cancel_keeps_reservation(e,error):
    e.broker.fail="lost"
    manual(e)
    e.cycle()
    e.broker.cancel=Mock(side_effect=error("not confirmed"))
    advance(e,300)
    e.cycle()
    assert e.db.orders(live=True) and e.error
    assert e.db.orders()[0].reason!="never arrived"


def test_n2_failed_list_is_not_absence(e):
    e.broker.fail="lost"
    manual(e)
    e.cycle()
    e.broker.open_orders=Mock(side_effect=Unclear())
    advance(e,300)
    assert e.db.orders(live=True)


def test_n3_regressing_average_cannot_release_cash(e):
    b=e.broker
    b.balance=D(30)
    manual(e,("KO","BUY",3,D(10)))
    o,=e.db.orders()
    b.delay("cash")
    b.fill(o.id,1,D(10))
    b.delay("list")
    e.cycle()
    b.release("list")
    b.fill(o.id,1,D(6))
    e.cycle()
    assert e.db.orders()[0].average==8
    opened=b.open_orders
    b.open_orders=lambda:{o.id:Report("PARTIAL_FILLED",1,D(10))}
    e.cycle()
    stale=e.db.orders()[0]
    b.open_orders=opened
    b.fill(o.id,1,D(10))
    e.cycle()
    assert b.balance==4
    with pytest.raises(ValueError,match="cash"):
        manual(e,("KO","BUY",1,D(8)))
    assert (stale.filled,stale.average)==(2,8)
    assert e.db.recent(e.clock(),"KO")[1]==30


def test_n4_slow_cash_snapshot_keeps_purchase_reserved(e):
    b=e.broker
    b.balance=D(100)
    manual(e,("KO","BUY",8,D(10)))
    b.delay("cash")
    b.fill(e.db.orders()[0].id,8)
    e.cycle()
    e.start(G)
    def slow():
        e.clock.return_value+=timedelta(seconds=2)
        return D(100)
    b.cash=slow
    advance(e,59)
    assert b.balance==20 and not e.db.orders(live=True)


def test_n4_slow_position_snapshot_keeps_sale_reserved(e):
    b=e.broker
    b.stock["KO"]=Position(3,D(10))
    ticket=("KO","SELL",3,D(13))
    manual(e,ticket)
    b.fill(e.db.orders()[0].id,3)
    e.cycle()
    e.clock.return_value+=timedelta(seconds=59)
    def slow():
        e.clock.return_value+=timedelta(seconds=2)
        return {"KO":Position(3)}
    b.positions=slow
    with pytest.raises(InputError, match="Waiting up to 60 seconds"):
        manual(e,ticket)


def test_n5_cash_failure_does_not_reset_cancellation_evidence(e):
    run(e)
    e.stop(all_orders=True)
    e.broker.cash=Mock(side_effect=Unclear())
    e.cycle()
    assert e.state=="Stopping"
    e.cycle()
    assert not e.db.orders(live=True) and e.state=="Stopped"


def test_n5_only_failed_detail_loses_confirmation(e):
    first,second=run(e)
    e.stop(all_orders=True)
    e.cycle()
    original=e.broker.detail
    def detail(key):
        if key==second.id:
            raise RuntimeError()
        return original(key)
    e.broker.detail=detail
    e.cycle()
    e.broker.detail=original
    e.cycle()
    assert [o.id for o in e.db.orders(live=True)]==[second.id]
    e.cycle()
    assert not e.db.orders(live=True)


@pytest.mark.parametrize("failure",["detail","sqlite"])
def test_n6_refusal_stops_before_later_reconciliation_error(e,failure):
    first,second=run(e)
    b=e.broker
    b.delay_cancel=True
    b.book[first.id]=replace(b.book[first.id],status="FAILED")
    b.fill(second.id,1)
    b.open_orders=Mock(return_value={})
    original=b.detail
    def detail(key):
        if key==second.id and failure=="detail":
            raise RuntimeError()
        return original(key)
    b.detail=detail
    if failure=="sqlite":
        e.db.db.execute("""CREATE TRIGGER fail_partial BEFORE UPDATE ON orders
            WHEN NEW.filled=1 BEGIN SELECT RAISE(ABORT,'full'); END""")
    e.cycle()
    assert e.db.orders()[0].status=="FAILED"
    assert not e.running and e.db.pending()=={second.id} and "refused" in e.error
    e.db.db.execute("DROP TRIGGER IF EXISTS fail_partial")
    b.detail=original
    b.delay_cancel=False
    for _ in range(4):
        e.cycle()
    assert e.state=="Stopped" and not b.open_orders() and len(b.book)==2


def test_n10_restart_below_floor_repeats_reason(e):
    e.broker.set_price("KO",D(8))
    for count in (1,2):
        e.start(replace(G,sell_floor=False))
        assert e.state=="Stopped" and "floor" in e.error
        assert logs(e).count("reached the floor")==count


def test_n1_exit_ignores_unrelated_pending_cancel(e):
    b=e.broker
    b.set_price("SPY",D(10))
    manual(e,("SPY","BUY",1,D(8)))
    b.delay_cancel=True
    e.cancel(e.db.orders()[0].id)
    run(e)
    advance(e,1,10)
    cancel=b.cancel
    def cancel_grid(key):
        b.delay_cancel=b.book[key].symbol=="SPY"
        cancel(key)
    b.cancel=cancel_grid
    advance(e,1,9)
    e.cycle()
    e.cycle()
    sale=e.db.orders()[-1]
    assert sale.price is None
    e.cycle()
    assert sale.id not in e.db.pending()


def test_n2_listed_order_survives_failing_detail_then_empty_feeds(e):
    b=e.broker
    b.fail="unclear"
    manual(e)
    b.delay_cancel=True
    e.stop(all_orders=True)
    b.detail=Mock(side_effect=Unclear())
    e.cycle()
    b.detail=Mock(return_value=None)
    b.open_orders=Mock(return_value={})
    e.cycle()
    advance(e,301)
    assert e.db.orders(live=True)


def test_n2_one_final_cancel_attempt_per_cycle(e):
    b=e.broker
    b.fail="lost"
    manual(e)
    e.stop(all_orders=True)
    e.cycle()
    b.cancel=Mock(side_effect=Unclear())
    advance(e,300)
    b.cancel.assert_called_once()
    assert e.db.orders(live=True)


def test_n2_seen_before_write_error_is_not_absent(e,monkeypatch):
    b=e.broker
    b.fail="unclear"
    manual(e)
    with monkeypatch.context() as patch:
        patch.setattr(e.db,"save",Mock(side_effect=sqlite3.OperationalError()))
        e.cycle()
    b.open_orders=Mock(return_value={})
    b.detail=Mock(return_value=None)
    b.delay_cancel=True
    e.cycle()
    advance(e,301)
    assert e.db.orders(live=True)


def test_n5_successful_detail_survives_failed_save(e,monkeypatch):
    manual(e)
    e.stop(all_orders=True)
    with monkeypatch.context() as patch:
        patch.setattr(e.db,"save",Mock(side_effect=sqlite3.OperationalError()))
        e.cycle()
    e.cycle()
    assert e.state=="Stopped" and not e.db.orders(live=True)


def test_n6_refusal_stops_even_if_saving_refusal_fails(e,monkeypatch):
    first,second=run(e)
    b=e.broker
    b.book[first.id]=replace(b.book[first.id],status="FAILED")
    with monkeypatch.context() as patch:
        patch.setattr(e.db,"save",Mock(side_effect=sqlite3.OperationalError()))
        e.cycle()
    assert not e.running and "refused" in e.error and second.id in e.db.pending()
    e.cycle()
    e.cycle()
    assert not b.open_orders() and len(b.book)==2


def test_n1_failed_exit_keeps_cancel_scope_through_five_errors(e,monkeypatch):
    run(e)
    manual(e)
    with monkeypatch.context() as patch:
        patch.setattr(e.db,"request_cancel",Mock(side_effect=sqlite3.OperationalError()))
        with pytest.raises(sqlite3.OperationalError):
            e.sell(e.gid,6)
        for _ in range(6):
            e.cycle()
            assert e.state=="Stopping"
    e.cycle()
    assert not e.broker.open_orders()
    e.cycle()
    assert e.state=="Stopped" and not e.db.pending()


def test_s7_stop_reaches_broker_even_if_nothing_can_be_saved(e, monkeypatch):
    run(e)
    monkeypatch.setattr(e.db, "log", Mock(side_effect=sqlite3.OperationalError("disk full")))
    with pytest.raises(sqlite3.Error):
        e.stop(all_orders=True)
    assert not e.broker.open_orders() and e.state == "Stopping"


def test_r1_fill_found_by_last_look_is_remembered_if_saving_fails(e, monkeypatch):
    b = e.broker
    b.fail = "unclear"
    manual(e)
    b.open_orders = Mock(return_value={})
    b.detail = Mock(return_value=None)
    e.cycle()
    b.cancel = lambda key: setattr(b, "detail", Mock(return_value=Report("FILLED", 2, D(8))))
    with monkeypatch.context() as patch:
        patch.setattr(e.db, "save", Mock(side_effect=sqlite3.OperationalError()))
        advance(e, 301)
        e.cycle()
    b.cancel = Mock()
    b.detail = Mock(return_value=None)
    e.cycle()
    advance(e, 301)
    advance(e, 301)
    assert e.db.orders(live=True)


def test_r2_order_listed_during_final_cancel_is_not_absent(e):
    b = e.broker
    b.fail = "unclear"
    manual(e)
    listed = b.open_orders
    b.open_orders = Mock(return_value={})
    b.detail = Mock(return_value=None)
    e.cycle()
    b.cancel = lambda key: setattr(b, "open_orders", listed)
    advance(e, 301)
    e.cycle()
    assert e.db.orders(live=True)


def test_r3_stop_after_sale_request_leaves_new_manual_buy_alone(e):
    run(e)
    e.broker.delay_cancel = True
    e.sell(e.gid, 6)
    e.stop()
    manual(e, ("KO", "BUY", 1, D(5)))
    new = e.db.orders()[-1].id
    e.broker.delay_cancel = False
    for _ in range(3):
        e.cycle()
    assert new in e.broker.open_orders() and new not in e.db.pending()
    assert e.state == "Stopped"


def test_r4_floor_cancels_are_retried_while_nothing_can_be_saved(e, monkeypatch):
    run(e)
    b = e.broker
    cancel = b.cancel
    b.cancel = Mock(side_effect=Unclear())
    monkeypatch.setattr(e.db, "log", Mock(side_effect=sqlite3.OperationalError()))
    b.prices["KO"] = replace(b.prices["KO"], last=D(9))
    e.cycle()
    assert not e.running and b.open_orders()
    b.cancel = cancel
    e.cycle()
    assert not b.open_orders()
    monkeypatch.undo()
    e.cycle()
    e.cycle()
    assert not e.db.orders(live=True) and len(e.db.pending()) == 0


def test_s9_lost_connection_pauses_then_resumes_same_grid(e):
    run(e)
    b, gid = e.broker, e.gid
    first = set(b.book)
    feeds = b.open_orders, b.detail, b.cash, b.positions
    b.open_orders = b.detail = b.cash = b.positions = Mock(side_effect=Unclear())
    b.cancel = Mock(side_effect=AssertionError("no cancel during an outage"))
    for _ in range(20):
        advance(e, 600, 10)  # both buys fill while the app cannot see it
    assert e.running and set(b.book) == first and sum(e.held) == 0
    assert "resume" in e.error
    b.open_orders, b.detail, b.cash, b.positions = feeds
    advance(e, 1, 10)
    assert e.running and e.gid == gid and e.held == [3, 3] and e.failures == 0
    assert {o.side for o in e.db.orders(live=True)} == {"SELL"}
    assert logs(e).count("Broker data is back") == 1


def test_s9_floor_is_checked_before_trading_after_an_outage(e):
    run(e)
    b, cash = e.broker, e.broker.cash
    b.cash = Mock(side_effect=Unclear())
    for _ in range(6):
        e.cycle()
    b.cash = cash
    advance(e, 1, 8)
    assert not e.running and "floor" in e.error
    assert all(o.price is None for o in e.db.orders() if o.side == "SELL")


def test_s9_confirmed_sale_continues_after_an_outage(e):
    run(e)
    advance(e, 1, 10)
    e.sell(e.gid, 6)
    b, cash = e.broker, e.broker.cash
    b.cash = Mock(side_effect=Unclear())
    for _ in range(6):
        e.cycle()
    assert e.exiting and e.state == "Stopping"
    b.cash = cash
    for _ in range(3):
        advance(e, 1, 10)
    assert sum(e.held) == 0 and sum(o.price is None for o in e.db.orders()) == 1


def test_s9_five_refusals_still_stop_even_between_outages(e):
    run(e)
    e.broker.cash = Mock(side_effect=[Refused("no"), Unclear()] * 5)
    for _ in range(8):
        e.cycle()
    assert e.running
    e.cycle()
    assert not e.running and "Press Start" in e.error


def test_s9_refused_order_reads_count_as_refusals(e):
    run(e)
    e.broker.open_orders = e.broker.detail = Mock(side_effect=Refused("no"))
    for _ in range(5):
        e.cycle()
    assert not e.running


def test_r4_stop_is_retried_if_its_orders_could_not_be_read(e, monkeypatch):
    run(e)
    with monkeypatch.context() as patch:
        patch.setattr(e, "_stop_orders", Mock(side_effect=sqlite3.OperationalError("locked")))
        with pytest.raises(sqlite3.Error):
            e.stop()
    e.cycle()
    assert not e.broker.open_orders()


def stops_after_five(e):
    for _ in range(5):
        e.cycle()
    assert not e.running and "Press Start" in e.error


def test_t1_refusal_counts_even_if_a_later_order_read_is_unclear(e):
    run(e)
    e.broker.open_orders = Mock(side_effect=Refused("no"))
    e.broker.detail = Mock(side_effect=Unclear())
    stops_after_five(e)


@pytest.mark.parametrize("calendar,quotes", [(ValueError, Unclear), (Unclear, Refused)])
def test_t1_calendar_and_price_failures_keep_the_worse_one(e, calendar, quotes):
    run(e)
    e.day = None
    e.broker.calendar = Mock(side_effect=calendar())
    e.broker.quotes = Mock(side_effect=quotes())
    stops_after_five(e)


def test_t2_single_price_refusal_counts(e):
    run(e)
    e.broker.quotes = Mock(
        side_effect=lambda names: (_ for _ in ()).throw(
            InvalidSymbol("x") if len(names) > 1 else Refused("no")
        )
    )
    stops_after_five(e)


def last_look(e):
    """A manual buy at the point where its final cancel was just accepted."""
    b = e.broker
    b.fail = "unclear"
    manual(e)
    feeds = b.open_orders, b.detail, b.cancel
    b.open_orders = Mock(return_value={})
    b.detail = Mock(return_value=None)
    b.cancel = Mock()
    e.cycle()
    advance(e, 301)
    b.cancel.assert_called_once()
    return feeds


def test_t3_cancel_is_retried_when_the_order_appears_after_the_final_cancel(e):
    b = e.broker
    listed, _, cancel = last_look(e)
    b.open_orders, b.detail = listed, Mock(side_effect=Unclear())
    e.cycle()
    e.stop(all_orders=True)
    b.cancel = cancel
    e.cycle()
    assert not listed()


def test_t4_one_failed_list_keeps_the_final_look(e):
    last_look(e)
    e.broker.open_orders = Mock(side_effect=Unclear())
    e.cycle()
    assert e.db.orders(live=True)
    e.broker.open_orders = Mock(return_value={})
    e.cycle()
    assert not e.db.orders(live=True)


def test_t5_stop_reads_its_orders_once(e, monkeypatch):
    run(e)
    advance(e, 1, 10)
    manual(e)
    buy = e.db.orders()[-1].id
    cancel, e.broker.cancel = e.broker.cancel, Mock(side_effect=Unclear())
    with monkeypatch.context() as patch:
        found = e._stop_orders
        reads = Mock(side_effect=[None, sqlite3.OperationalError("locked")])
        patch.setattr(e, "_stop_orders", lambda: (reads(), found())[1])
        try:
            e.sell(e.gid, 6)
        except sqlite3.Error:
            pass
    e.stop()
    e.broker.cancel = cancel
    e.cycle()
    assert buy not in e.broker.open_orders()


def test_u3_listed_fill_is_not_hidden_by_a_lagging_cancel_report(e):
    run(e)
    advance(e, 1, 10)
    e.broker.positions = Mock(return_value={"KO": Position(7)})
    sale = next(o for o in e.db.orders(live=True) if o.side == "SELL")
    held = sum(e.held)
    e.sell(e.gid, held)
    e.broker.open_orders = Mock(return_value={sale.id: Report("PARTIAL_FILLED", 1)})
    detail = e.broker.detail
    e.broker.detail = lambda key: Report("CANCELED", 0) if key == sale.id else detail(key)
    for _ in range(4):
        e.cycle()
    assert sum(e.held) == held - 1
    assert not [o for o in e.db.orders() if o.price is None]


def test_u4_filled_report_with_a_smaller_quantity_stays_open(e):
    manual(e)
    (o,) = e.db.orders()
    e.broker.open_orders = Mock(return_value={})
    e.broker.detail = Mock(return_value=Report("FILLED", 1))
    e.cycle()
    (o,) = e.db.orders(live=True)
    assert (o.status, o.filled) == ("UNKNOWN", 1)
    e.broker.detail.return_value = Report("FILLED", 2)
    e.cycle()
    assert (e.db.orders()[0].status, e.db.orders()[0].filled) == ("FILLED", 2)


def test_u5_start_that_cannot_be_logged_leaves_the_grid_stopped(e, monkeypatch):
    e.broker.set_price("KO", D(8))
    with monkeypatch.context() as patch:
        patch.setattr(e.db, "log", Mock(side_effect=sqlite3.OperationalError("full")))
        with pytest.raises(sqlite3.Error):
            e.start(G)
    assert not e.running
    advance(e, 1, 12)
    assert not e.db.orders()


@pytest.mark.parametrize("failed_cycles", [0, 5])
def test_u6_unread_exit_orders_are_still_cancelled_after_a_plain_stop(
    e, monkeypatch, failed_cycles
):
    run(e)
    advance(e, 1, 10)
    manual(e)
    buy = e.db.orders()[-1].id
    with monkeypatch.context() as patch:
        patch.setattr(e.db, "orders", Mock(side_effect=sqlite3.OperationalError("locked")))
        with pytest.raises(sqlite3.Error):
            e.stop(exit_sale=True)
        for _ in range(failed_cycles):
            e.cycle()
        if not failed_cycles:
            with pytest.raises(sqlite3.Error):
                e.stop()
    assert not e.exiting
    e.cycle()
    assert buy not in e.broker.open_orders()
    advance(e, 1, 10)
    manual(e)
    later = e.db.orders()[-1].id
    e.cycle()
    assert later in e.broker.open_orders()


def test_u6_manual_buy_after_a_late_read_is_left_alone(e, monkeypatch):
    run(e)
    advance(e, 1, 10)
    with monkeypatch.context() as patch:
        patch.setattr(e.db, "orders", Mock(side_effect=sqlite3.OperationalError("locked")))
        for exit_sale in (True, False):
            with pytest.raises(sqlite3.Error):
                e.stop(exit_sale=exit_sale)
    e.broker.cancel = Mock(side_effect=Unclear())
    e.cycle()
    manual(e)
    later = e.db.orders()[-1].id
    e.cycle()
    assert later not in e.cancelling


def test_u7_no_second_order_after_an_unclear_one_until_the_next_update(e):
    e.start(G)
    place = e.broker.place

    def lost(o):
        e.broker.set_price("KO", D(8))
        raise Unclear()

    e.broker.place = Mock(side_effect=lost)
    e.cycle()
    e.broker.place.assert_called_once()
    e.broker.place = Mock(side_effect=place)
    e.cycle()
    assert not e.running
    e.broker.place.assert_not_called()


@pytest.mark.parametrize(
    "detail,result",
    [
        (Report("FILLED"), ("FILLED", 3)),
        (Report("FAILED"), ("FAILED", 1)),
        (Report("CANCELED"), ("PARTIAL_FILLED", 1)),
    ],
)
def test_v1_v2_listed_fill_keeps_the_final_status_of_the_detail(e, detail, result):
    first, _ = run(e)
    e.stop()
    e.broker.open_orders = Mock(return_value={first.id: Report("PARTIAL_FILLED", 1)})
    e.broker.detail = Mock(return_value=detail)
    e.cycle()
    e.cycle()
    o = next(o for o in e.db.orders() if o.id == first.id)
    assert (o.status, o.filled) == result


def test_v3_adding_a_symbol_checks_the_floor_even_if_it_cannot_be_saved(e, monkeypatch):
    e.start(G)
    e.broker.set_price("KO", D(8))
    monkeypatch.setattr(e.db, "add", Mock(side_effect=sqlite3.OperationalError("full")))
    with pytest.raises(sqlite3.Error):
        e.add("KO")
    assert not e.running
