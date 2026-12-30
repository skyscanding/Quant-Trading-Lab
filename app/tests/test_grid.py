from dataclasses import replace
from decimal import Decimal as D

import pytest

from gridapp.grid import Grid, Order, wanted, crosses

G = Grid("KO", D(10), D("12.1"), 2, 3, D(63), D(9), True)


def test_geometric_cent_lines_cost_and_preview():
    G.validate(D(63))
    assert G.lines == (D(10), D(11), D("12.10"))
    assert G.cost == 63
    assert G.step == 10
    assert G.profits == (D(3), D("3.30"))
    assert replace(G, upper=D(20)).lines[1] == D("14.14")


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("lower", D(".99"), "Lower"),
        ("upper", D(10), "Upper"),
        ("n", 1, "levels"),
        ("n", 51, "levels"),
        ("n", 2.5, "levels"),
        ("shares", 2.5, "shares"),
        ("shares", 0, "shares"),
        ("upper", D("10.01"), "cent"),
        ("floor", D(0), "Floor"),
        ("floor", D(10), "Floor"),
        ("budget", D("62.99"), "cover"),
        ("budget", D("63.01"), "settled"),
        ("budget", D("NaN"), "number"),
        ("symbol", "KO,QQQ", "symbol"),
    ],
)
def test_settings(field, value, reason):
    with pytest.raises(ValueError, match=reason):
        replace(G, **{field: value}).validate(D(63))


def order(side, level, price, status="NEW"):
    return Order("id", "KO", side, 3, D(price), 1, level, status)


def test_strictly_below_and_only_finished_partial_can_sell():
    assert list(wanted(G, D(10), [0, 0], [])) == []
    assert list(wanted(G, D(11), [0, 0], [])) == [(0, "BUY", 3, D(10))]
    buy = order("BUY", 0, 10)
    assert not list(wanted(G, D(11), [1, 0], [buy]))
    assert list(wanted(G, D(11), [1, 0], [])) == [(0, "SELL", 1, D(11))]
    assert not list(wanted(G, D(11), [1, 0], [order("SELL", 0, 11)]))


@pytest.mark.parametrize("side,held,last", [("BUY", 0, 21), ("SELL", 3, 10)])
def test_nearest_five_including_distant_live_orders(side, held, last):
    g = replace(G, n=10, upper=D(20))
    live = order(side, 0 if not held else 9, 10)
    result = list(wanted(g, D(last), [held] * 10, [live]))
    assert [r[0] for r in result] == ([0, 1, 2, 3] if held else [9, 8, 7, 6])


def test_no_cross_even_against_manual_or_market():
    buy = replace(order("BUY", 0, 10), grid_id=None)
    assert crosses("KO", "SELL", D(10), [buy])
    assert crosses("KO", "BUY", D(11), [order("SELL", 1, 11)])
    assert crosses("KO", "SELL", None, [buy])
    assert not crosses("SPY", "SELL", None, [buy])
    assert not crosses("KO", "SELL", D(11), [buy])
