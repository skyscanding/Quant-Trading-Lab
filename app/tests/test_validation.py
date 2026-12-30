from dataclasses import replace
from decimal import Decimal as D

from gridapp import selection as s, validation as v

ENTRY = s.Reading(D(100), D(1), D(4), D(2), D(2), D(".01"), D(".05"), True, False)


def test_market_needs_200_closes_and_uses_only_signal_day_and_past():
    spy = dict.fromkeys(range(200), D(100))
    assert v.market_days(spy) == set()
    spy.update({200: D(101), 201: D(100), 202: D(1)})
    assert v.market_days(spy) == {200}


def test_membership_intervals_and_market_intersection():
    pools = {d: {"A": ENTRY, "B": ENTRY} for d in range(6)}
    members = {"B": [(1, 3), (4, 6)]}
    panel = v.screened(pools, market={0, 1, 3, 4}, membership=members)
    assert [s.candidates(p, "risk") for p in panel.values()] == [[], ["B"], [], [], ["B"], []]
    assert all(s.candidates(p, "risk") == ["A", "B"] for p in pools.values())


def test_closed_gate_keeps_pending_buy_split_and_exit():
    split = replace(ENTRY, price=D(50), exit=True, breakout=False)
    pools = {1: {"A": replace(ENTRY, scale=D(2))}, 2: {"A": split}, 3: {"A": ENTRY}}
    panel = v.screened(pools, market={1}, membership={"A": [(1, 2)]})
    rows, trades = s.simulate(panel, dict.fromkeys(pools, D(100)), "risk", 5)
    assert [(t["execution"], t["side"], t["qty"]) for t in trades] == [
        (2, "BUY", 38), (3, "SELL", 38)]
    assert [r["names"] for r in rows] == [1, 0]


def test_restart_begins_flat_and_uses_previous_close():
    pools = {v.date(year, 12, 31): {"A": ENTRY} for year in range(2015, 2026)}
    runs = list(v.restarts(pools, dict.fromkeys(pools, D(100)), "both"))
    assert len(runs) == 8
    assert all(r["last"].year == r["first"].year + 2 for r in runs)
    assert len({r["net_pct"] for r in runs}) == 1 and runs[0]["net_pct"] < 0
