from dataclasses import replace
from decimal import Decimal as D

import pytest

from gridapp import comparison as cmp
from gridapp import replay as rp
from test_replay import G, MON, ROUND_TRIP, TUE, WED, bar


def test_trend_uses_only_the_previous_50_scheduled_closes():
    days = rp.sessions(rp.date(2026, 1, 2), rp.date(2026, 5, 1))[:53]
    closes = dict.fromkeys(days, D(100))
    assert cmp.signal(days[:49], closes) == "warmup"
    assert cmp.signal(days[:50], closes) == "allow"
    closes[days[50]] = D(98)
    closes[days[51]] = D(102)
    assert cmp.signal(days[:50], closes) == "allow"
    assert cmp.signal(days[:51], closes) == "below"
    assert cmp.signal(days[:52], closes) == "allow"
    del closes[days[1]]
    assert cmp.signal(days[:51], closes) == "missing"
    assert cmp.signal(days[:52], closes) == "allow"


def test_buy_gate_preserves_sales_then_resumes_but_never_restarts_after_floor():
    r = cmp.Study(G, cash=D(1000))
    for b in ROUND_TRIP[:2]:
        r.step(b)
    r.engine.blocked = True
    r.step(bar(MON, 11, 102))
    assert [o.side for o in r.db.orders(live=True)] == ["SELL"]
    assert len(r.engine.restricted) == 1
    r.step(bar(MON, 12, 103))
    assert not any(r.engine.held) and not r.db.orders(live=True)
    r.engine.blocked = False
    r.step(bar(TUE, 9, 103))
    assert len(r.db.orders(live=True)) == 2
    r.engine.blocked = True
    r.step(bar(TUE, 10, 90))
    r.engine.blocked = False
    r.step(bar(WED, 9, 103))
    assert not r.engine.running and not r.db.orders(live=True)


def test_partial_buy_waits_for_cancel_then_sells_only_the_filled_share():
    r = cmp.Study(replace(G, shares=2), cash=D(1000))
    r.step(bar(MON, 9, 103))
    key = next(iter(r.broker.book))
    r.broker.interval = bar(MON, 10, 103).time
    r.broker.fill(key, 1)
    r.broker.delay_cancel = r.engine.blocked = True
    r.step(bar(MON, 10, 103))
    assert key in r.engine.cancelling and not r.engine.failures
    r.broker.delay_cancel = False
    r.step(bar(MON, 11, 103))
    assert [(o.side, o.qty) for o in r.db.orders(live=True)] == [("SELL", 1)]
    r.step(bar(MON, 12, 103))
    assert r.broker.skipped[-1].reason == "submitted after bar start"
    r.step(bar(MON, 13, 103))
    assert not any(r.engine.held)


def test_upward_reset_once_daily_only_when_flat_and_floor_is_terminal():
    r = cmp.Study(rp.fixed_grid(D(100)))
    r.engine.moving = True
    r.step(bar(MON, 9, 100))
    r.step(bar(MON, 10, 111))
    first = r.engine.resets[0].copy()
    assert r.grid == rp.fixed_grid(D(111)) and first["cancelled"] == 5
    r.step(bar(MON, 11, 125))
    assert r.engine.resets == [first]
    r.step(bar(TUE, 9, 126))
    assert len(r.engine.resets) == 2 and r.broker.floor == D("107.10")
    r.step(bar(TUE, 10, 106))
    r.step(bar(WED, 9, 170))
    assert len(r.engine.resets) == 2 and not r.engine.running


def test_no_reset_with_pending_cancellation_or_partial_position():
    r = cmp.Study(replace(rp.fixed_grid(D(100)), shares=2))
    r.engine.moving = True
    r.step(bar(MON, 9, 100))
    r.broker.delay_cancel = True
    key = next(iter(r.broker.book))
    r.engine._cancel_pending(r.engine._request_cancel([r.broker.book[key]]))
    r.step(bar(MON, 10, 120))
    assert not r.engine.resets
    r.broker.interval = bar(MON, 11, 120).time
    r.broker.fill(key, 1)
    r.broker.delay_cancel = False
    r.step(bar(MON, 11, 120))
    assert not r.engine.resets and sum(r.engine.held) == 1


def test_benchmark_waits_until_second_bar_and_reserves_commission():
    bars = [bar(MON, 9, 120), bar(MON, 10, 100, 102, 99, 101)]
    curve, fills = cmp.hold(bars, D(1000), rp.Costs())
    assert curve[0][2] == 0 and curve[1][2] == 9
    assert curve[-1][4] == D("1008.99") and fills[0].bar == bars[1].time
    with pytest.raises(rp.ReplayError):
        cmp.hold([bars[0], replace(bars[1], volume=0)], D(1000), rp.Costs())


def test_second_half_carries_inventory_and_first_half_equity_without_restarting():
    r = rp.Replay(G, cash=D(1000))
    for b in [*ROUND_TRIP[:2], bar(TUE, 9, 104)]:
        r.step(b)
    r.finish()
    parts = cmp.periods([bar(d, 9, 100).time.date() for d in (MON, TUE)], r.equity,
                        r.broker.fills, r.start_cash, r)
    assert parts["first"]["end_equity"] == parts["second"]["start_equity"] == D("1000.49")
    assert parts["second"]["end_shares"] == 1 and parts["second"]["net"] == D("2.50")
    assert parts["first"]["net"] + parts["second"]["net"] == parts["full"]["net"]
    assert parts["full"]["resets"] == 0


def test_reset_waits_for_confirmation_and_fails_closed_on_a_late_fill():
    r = cmp.Study(rp.fixed_grid(D(100)))
    r.engine.moving = True
    r.step(bar(MON, 9, 100))
    r.broker.delay_cancel = True
    r.step(bar(MON, 10, 111))
    assert r.engine.pending and not r.engine.resets and r.engine.cancelling
    r.broker.delay_cancel = False
    with pytest.raises(rp.ReplayError, match="late fill"):
        r.step(bar(MON, 11, 111, 111, 96, 105))
    assert not r.engine.running and not r.engine.resets


def test_reset_uses_only_trigger_close_even_when_later_bars_change():
    def replay(last):
        r = cmp.Study(rp.fixed_grid(D(100)))
        r.engine.moving = True
        for b in [bar(MON, 9, 100), bar(MON, 10, 111), last]:
            r.step(b)
        return r.engine.resets[0]

    assert replay(bar(MON, 11, 170)) == replay(bar(MON, 11, 80))


def test_tomorrows_signal_does_not_cancel_yesterdays_expired_orders():
    r = cmp.Study(G, cash=D(1000))
    r.session([bar(MON, 9, 103)], blocked=False)
    r.session([bar(TUE, 9, 103)], blocked=True)
    assert len(r.db.orders()) == 2 and not r.engine.restricted
    assert all(o.status == "CANCELED" for o in r.db.orders())


def test_same_timestamp_cancel_requests_export_in_submission_order(tmp_path):
    r = cmp.Study(G, cash=D(1000))
    r.step(bar(MON, 9, 103))
    for o in reversed(r.db.orders()):
        r.db.log(r.now, f"Cancel requested for {o.id}.")
    rp.write(r, {}, tmp_path)
    batch = [line for line in (tmp_path / "events.csv").read_text().splitlines()
             if "Cancel requested" in line]
    assert len(batch) == 2 and batch[0].endswith("#1.") and batch[1].endswith("#2.")
