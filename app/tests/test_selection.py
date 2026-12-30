from dataclasses import replace
from decimal import Decimal as D

import pytest

from gridapp import selection as s
from gridapp import trend as t


def day(close, spread=1, scale=1):
    return t.Day(D(close), D(close) + spread, D(close) - spread, D(scale))


def test_gap_and_signal_day_exclusion():
    r = s.measure([day(100)] * 63 + [day(109)], D(0))
    assert r.tr == 10 and r.atr == 2 and r.dtr == 5
    assert r.breakout and r.strength == D(".09")
    assert not s.measure([day(100)] * 63 + [day(101)], D(0)).breakout
    with pytest.raises(t.rp.InputError):
        s.measure([day(100)] * 63, D(0))


def test_zero_volatility_is_unrankable_for_dtr():
    r = s.measure([day(100, 0)] * 63 + [day(103)], D(0))
    assert r.dtr is None
    assert not s.candidates({"A": r}, "dtr")
    assert s.candidates({"A": r}, "breakout") == ["A"]


def test_independent_filters_threshold_and_tie_break():
    r = s.measure([day(100)] * 63 + [day(102)], D(0))
    pool = {"B": r, "A": r, "C": replace(r, strength=D(-1)),
            "D": replace(r, dtr=D("1.49"), strength=D(1))}
    assert r.dtr == D("1.5")
    assert s.candidates(pool, "dtr") == ["A", "B", "C"]
    assert s.candidates(pool, "strength") == ["D", "A", "B"]
    assert s.candidates(pool, "both") == ["A", "B"]


def test_order_cap_and_atr_sizing_are_based_on_signal_prices():
    r = s.measure([day(90, 5)] * 63 + [day(110, 5)], D(0))
    pool = {str(i): r for i in range(8)}
    assert s.plan(pool, {}, D(10000), "breakout") == {str(i): 17 for i in range(5)}
    assert s.plan(pool, {}, D(10000), "risk") == {str(i): 5 for i in range(5)}
    assert s.plan(pool, {}, D(50), "breakout") == {}


def test_split_preserves_value_and_converts_pending_orders_once():
    before = s.measure([day(50, scale=2)] * 64, D(0))
    after = replace(before, price=D(50), scale=D(1))
    prior, today = {"A": before, "B": before}, {"A": after, "B": after}
    held, cash, ledger = s.execute(prior, today, {"A": 2}, D(200), {"B": 1}, D(0))
    assert held == {"A": 4, "B": 2} and cash == D("99.99")
    assert ledger[0]["qty"] == 2


def test_sale_cannot_fund_same_close_purchase_and_gap_cannot_borrow():
    today = s.measure([day(100)] * 64, D(0))
    pool = {"A": today, "B": today}
    positions, cash, ledger = s.execute(pool, pool, {"A": 10}, D(50), {"A": -10, "B": 2}, D(0))
    assert not positions and cash > 1000 and len(ledger) == 1
    assert s.execute(pool, {"B": replace(today, price=D(110))}, {}, D(201), {"B": 2}, D(0)) == (
        {}, D(201), [])


def test_pending_fill_uses_tomorrow_price_and_cannot_see_future():
    r = s.measure([day(100)] * 63 + [day(102)], D(0))
    panel = {1: {"A": r}, 2: {"A": replace(r, price=D(110), exit=True, breakout=False)},
             3: {"A": replace(r, price=D(105))}}
    spy = dict.fromkeys(panel, D(100))
    rows, trades = s.simulate(panel, spy, "both", 5)
    assert [r["names"] for r in rows] == [1, 0]
    assert [(x["signal"], x["execution"]) for x in trades] == [(1, 2), (2, 3)]
    assert trades[0]["price"] == D("110.055")
    assert trades[0]["qty"] == 18
    panel[3]["A"] = replace(r, price=D(50))
    assert s.simulate(panel, spy, "both", 5)[1][0] == trades[0]
