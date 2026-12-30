from datetime import datetime
from decimal import Decimal as D

import pytest

from gridapp import minute as m
from gridapp import replay as rp


def test_path_changes_only_which_resting_order_fills_first():
    bar = rp.Bar(datetime(2026, 10, 1, 10), D(100), D(102), D(98), D(100), 10)
    orders = [(3, "BUY", 1, D(99)), (4, "SELL", 1, D(101))]
    assert m.first_fill(orders, bar, "high", rp.CENT) == orders[1]
    assert m.first_fill(orders, bar, "low", rp.CENT) == orders[0]
    assert m.first_fill(orders, bar, "low", D(2)) is None
    assert m.first_fill(orders, rp.Bar(bar.time, D(102), D(102), D(98), D(100), 10),
                        "low", rp.CENT) == orders[1]


def test_observations_do_not_invent_missing_minutes(tmp_path):
    p = tmp_path / "sample.csv"
    p.write_text("10/01/2026,09:30,100,100,100,100,1\n10/01/2026,15:59,99,99,99,99,1\n")
    day, = m.sessions(p)
    assert set(day) == {0, 389}
    p.write_text(p.read_text() * 2)
    with pytest.raises(rp.InputError):
        m.sessions(p)


def test_reject_zero_volume_in_minute_feed(tmp_path):
    p = tmp_path / "sample.csv"
    p.write_text("10/01/2026,09:30,100,100,100,100,0\n")
    with pytest.raises(rp.InputError):
        m.sessions(p)


def test_grid_never_buys_across_its_own_resting_ask():
    g = m.grid(D(100), D(".02"))
    held = [1] + [0] * 9
    assert m.quotes(g, D(102), held, True) == [(0, "SELL", 1, g.lines[1])]
    assert m.quotes(g, D(100), held, False) == [(0, "SELL", 1, g.lines[1])]


def test_trend_waits_for_observed_open_and_exits_after_delay():
    def bar(px):
        return rp.Bar(datetime(2026, 10, 1, 10), *([D(px)] * 4), 100)

    bars = {0: bar(100), 29: bar(102), 30: bar(50), 32: bar(103),
            205: bar(200), 206: bar(104), 209: bar(101)}
    checks = {30: (D(102), D(101))}
    limits = {30: (D(99), D(101))}
    costs = rp.Costs(slippage=D(".01"))
    row, curve = m.simulate(bars, checks, limits, D(".02"), "trend", "low", rp.CENT, costs)
    assert curve[2] == m.CASH
    assert row["fills"] == 2 and row["peak_shares"] == 10
    assert row["net"] + row["fees"] == D("9.80")
    assert curve[-1] == curve[-2] == m.CASH + row["net"]
