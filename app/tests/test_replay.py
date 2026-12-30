import json
from datetime import date, datetime
from decimal import Decimal as D
from pathlib import Path

import pytest

from gridapp import replay as rp
from gridapp.grid import Grid, InputError
from gridapp.models import Bar
from gridapp.store import NY

# Levels 100.00, 101.00, 102.01; floor 95.
G = Grid("AAPL", D(100), D("102.01"), 2, 1, D(1000), D(95), False)
MON, TUE, WED = 14, 15, 16  # December 2026, full sessions
AAPL = Path(__file__).resolve().parents[2] / "research" / "aapl_1h.csv"


def bar(day, hour, o, h=None, low=None, c=None, *, month=12, volume=1000):
    h, low, c = h or o, low or o, c or o
    return Bar(datetime(2026, month, day, hour, 30, tzinfo=NY), D(str(o)), D(str(h)), D(str(low)),
               D(str(c)), volume)


def play(bars, grid=G, **kw):
    r = rp.Replay(grid, cash=kw.pop("cash", D(1000)), **kw)
    for b in bars:
        r.step(b)
    return r


def after(r):
    """Last snapshot of each bar end: (bar end, held, live orders without sequence numbers)."""
    out = {}
    for now, _, held, _, _, live in r.cycles:
        end = now.replace(second=0, minute=now.minute // 30 * 30)
        end = end.astimezone(NY).strftime("%d %H:%M")
        out[end] = (held, {(level, side, price, status) for _, level, side, _, price, status, _
                           in live})
    return out


def money(r, mark):
    book = rp.accounts(r.start_cash, r.broker.fills, D(str(mark)))
    shares = r.broker.stock["AAPL"].qty if "AAPL" in r.broker.stock else 0
    equity = r.broker.balance + shares * D(str(mark))
    assert book["cash"] == r.broker.balance and book["shares"] == shares
    assert r.start_cash + book["net"] == equity
    return book, equity


ROUND_TRIP = [
    bar(MON, 9, 103),
    bar(MON, 10, 103, 103, "100.5", "101.5"),  # buy at 101 fills
    bar(MON, 11, "101.5", "102.5", "101.2", 102),  # sale at 102.01 fills
    bar(MON, 12, 102),
]


def test_short_sequence_matches_the_grid_by_hand():
    r = play(ROUND_TRIP)
    assert after(r) == {
        "14 10:30": ((0, 0), {(0, "BUY", D(100), "SUBMITTED"), (1, "BUY", D(101), "SUBMITTED")}),
        "14 11:30": ((0, 1), {(0, "BUY", D(100), "SUBMITTED"),
                              (1, "SELL", D("102.01"), "SUBMITTED")}),
        "14 12:30": ((0, 0), {(0, "BUY", D(100), "SUBMITTED"), (1, "BUY", D(101), "SUBMITTED")}),
        "14 13:30": ((0, 0), {(0, "BUY", D(100), "SUBMITTED"), (1, "BUY", D(101), "SUBMITTED")}),
    }
    fills = [(f.bar.astimezone(NY).hour, f.level, f.side, f.qty, f.price, f.fee, f.cash, f.position)
             for f in r.broker.fills]
    assert fills == [
        (10, 1, "BUY", 1, D(101), D("0.01"), D("898.99"), 1),
        (11, 1, "SELL", 1, D("102.01"), D("0.03"), D("1000.97"), 0),
    ]


def test_round_trip_with_fees_by_hand():
    r = play(ROUND_TRIP)
    # Buy 101.00 + 0.01 order fee. Sell 102.01 - 0.01 order fee - 0.01 SEC
    # (102.01 x 0.0000206 = 0.0021, rounded up) - 0.01 TAF (0.000195 rounded up).
    assert r.broker.balance == D(1000) - D("101.01") + D("101.98") == D("1000.97")
    book, equity = money(r, 102)
    assert (book["realized"], book["unrealized"], book["fees"], book["net"]) == (
        D("1.01"), 0, D("0.04"), D("0.97"))
    assert equity == D("1000.97")


def wave(days=(MON, TUE, WED)):
    prices = [D(x) for x in ("103", "101.5", "100.5", "99.8", "100.4", "101.6", "102.4")]
    out = []
    for i, day in enumerate(days):
        for k, hour in enumerate(range(9, 16)):
            p = prices[(k + i * 3) % 7]
            out.append(bar(day, hour, p, p + D("0.8"), p - D("0.8"), p + D("0.3")))
    return out


def snapshot(r):
    return r.cycles, r.broker.fills, r.equity


def test_two_runs_give_identical_events_and_money():
    a, b = play(wave()), play(wave())
    assert len(a.broker.fills) >= 6
    assert snapshot(a) == snapshot(b)
    assert {o.id for o in a.db.orders()}.isdisjoint(o.id for o in b.db.orders())


def test_no_fills_and_overnight_expiry():
    # Monday has only its first bar: its orders must not fill on Tuesday's dip.
    r = play([bar(MON, 9, 103), bar(TUE, 9, 99, 99, 98, 99), bar(TUE, 10, 99)])
    assert r.broker.fills == []
    orders = r.db.orders()
    monday = [o for o in orders if o.created.astimezone(NY).day == MON]
    assert len(monday) == 2 and {o.status for o in monday} == {"CANCELED"}
    assert all(p[4] == D(1000) for p in r.equity)
    assert after(r)["15 10:30"] == ((0, 0), set())  # 99 is below every buy level


def test_orders_cannot_fill_in_the_bar_that_produced_their_signal():
    r = play([bar(MON, 9, 103)])  # buys placed at 10:30 from the 09:30 bar's close
    r.broker.match(bar(MON, 9, 103, 103, 99, 103))  # that bar's low came before the order
    assert r.broker.fills == []
    r.broker.match(bar(MON, 10, 103, 103, 99, 103))
    assert len(r.broker.fills) == 2
    # A limit must trade through by a cent: touching 101.00 is not enough.
    r = play([bar(MON, 9, 103), bar(MON, 10, 103, 103, 101, 102)])
    assert r.broker.fills == []


def test_gap_through_the_floor_fills_at_limits_and_keeps_shares():
    r = play([bar(MON, 9, 103), bar(MON, 10, 90), bar(MON, 11, 101.5, 102.5, 101, 102),
              bar(TUE, 9, 99, 104, 98, 100)])
    # Both resting buys fill at their own limits, never at the better gap price.
    assert [(f.side, f.price) for f in r.broker.fills] == [("BUY", D(101)), ("BUY", D(100))]
    assert r.stopped_at[0].astimezone(NY).strftime("%d %H:%M") == "14 11:30"
    assert "reached the floor" in r.stopped_at[1]
    assert r.db.orders(live=True) == [] and not r.engine.running
    assert r.engine.held == [1, 1] and r.broker.stock["AAPL"].qty == 2
    book, equity = money(r, 100)
    assert book["unrealized"] == D(-1) and book["realized"] == 0 and book["fees"] == D("0.02")
    # Cash 1000 - 101.01 - 100.01 = 798.98; two shares marked at each bar close.
    assert [p[4] for p in r.equity] == [D(1000)] + [D("798.98") + 2 * c for c in (90, 102, 100)]


def test_floor_inside_a_bar_stops_and_never_recentres():
    r = play([bar(MON, 9, 103), bar(MON, 10, 103, 103, 94, 102)] + wave((TUE, WED)))
    assert r.stopped_at[0].astimezone(NY).strftime("%d %H:%M") == "14 11:30"
    assert len(r.broker.fills) == 2 and r.db.orders(live=True) == []
    assert len(r.db.orders()) == 2  # nothing new after the stop
    assert r.active == {date(2026, 12, MON)}


@pytest.mark.parametrize("cancel", ["day expiry", "stop"])
def test_partial_fill_then_cancellation_keeps_the_filled_share(monkeypatch, cancel):
    grid = Grid("AAPL", D(100), D("102.01"), 2, 3, D(1000), D(95), False)
    r = rp.Replay(grid, cash=D(1000))
    fill = r.broker.fill
    # Hourly bars carry no depth: force one share of three to fill.
    monkeypatch.setattr(r.broker, "fill", lambda key, qty, price=None: fill(key, 1, price))
    for b in [bar(MON, 9, 103), bar(MON, 10, 103, 103, "100.5", 102)]:
        r.step(b)
    assert after(r)["14 11:30"] == ((0, 1), {(0, "BUY", D(100), "SUBMITTED"),
                                             (1, "BUY", D(101), "PARTIAL_FILLED")})
    if cancel == "stop":
        r.engine.stop()
    r.step(bar(MON, 15, 102))  # the close expires anything still open
    level1 = [o for o in r.db.orders() if o.level == 1][0]
    assert (level1.status, level1.filled) == ("CANCELED", 1)
    assert r.engine.held == [0, 1] and r.broker.stock["AAPL"].qty == 1
    assert r.db.orders(live=True) == []
    money(r, 102)


def test_cancellation_race_records_a_late_fill():
    r = play([bar(MON, 9, 103)])
    r.broker.delay_cancel = True
    r.engine.stop()  # Ctrl+C: the broker has not confirmed the cancellations yet
    r.step(bar(MON, 10, 103, 103, "100.5", 102))
    assert [(f.level, f.side) for f in r.broker.fills] == [(1, "BUY")]
    assert r.engine.held == [0, 1] and len(r.db.orders(live=True)) == 1
    r.broker.delay_cancel = False
    r.step(bar(MON, 11, 102))
    assert r.db.orders(live=True) == [] and r.engine.held == [0, 1]
    assert len(r.db.orders()) == 2  # a stopped grid places nothing
    money(r, 102)


def test_buys_reserve_fees_and_never_borrow():
    grid = Grid("AAPL", D(100), D("102.01"), 2, 1, D(201), D(95), False)
    r = play([bar(MON, 9, 103), bar(MON, 10, 99, 99, 98, 99)], grid, cash=D(201))
    statuses = sorted((o.level, o.status) for o in r.db.orders())
    assert statuses == [(0, "FAILED"), (1, "CANCELED")]  # 101.01 + 100.01 exceeds 201
    assert r.broker.fills == [] and r.broker.balance == D(201)
    assert "refused" in r.stopped_at[1]


def test_costs_are_configurable_and_slippage_is_counted_once():
    free = play(ROUND_TRIP, costs=rp.Costs(D(0), D(0), D(0), D(0), D(5)))
    assert free.broker.balance == D("1001.01")  # slippage never moves a limit fill
    per_share = rp.Costs(D(0), D("0.005"), D(0), D(0))
    assert per_share.fee("BUY", 1, D(101), True) == D("0.01")
    # A floor sale at market: the fill price carries the slippage, the fee does not add it.
    grid = Grid("AAPL", D(100), D("102.01"), 2, 1, D(1000), D(95), True)
    costs = rp.Costs(D(0), D(0), D(0), D(0), D("0.10"))
    r = play([bar(MON, 9, 103), bar(MON, 10, 103, 103, 94, 96), bar(MON, 11, 96)], grid,
             costs=costs)
    sale = r.broker.fills[-1]
    assert (sale.side, sale.level, sale.qty, sale.price, sale.fee) == (
        "SELL", None, 2, D("95.90"), 0)
    book, _ = money(r, 96)
    assert book["realized"] == 2 * D("95.90") - 201 and book["shares"] == 0


@pytest.mark.parametrize(
    "rows, message",
    [
        (["2026-12-14T09:30:00-05:00,1,1,1,1,1"] * 2, "out of order or duplicated"),
        (["2026-12-14T10:30:00-05:00,1,1,1,1,1", "2026-12-14T09:30:00-05:00,1,1,1,1,1"],
         "out of order"),
        (["2026-12-14T09:30:00,1,1,1,1,1"], "no time zone"),
        (["2026-12-25T09:30:00-05:00,1,1,1,1,1"], "not a bar start"),
        (["2026-11-27T13:30:00-05:00,1,1,1,1,1"], "not a bar start"),
        (["2026-12-14T09:45:00-05:00,1,1,1,1,1"], "not a bar start"),
        (["2026-12-14T09:30:00-05:00,1,1,1,2,1"], "High or low"),
        (["2026-12-14T09:30:00-05:00,1,,1,1,1"], "Partly empty"),
        (["2026-12-14T09:30:00-05:00,nan,1,1,1,1"], "Invalid price"),
        (["2026-12-14T09:30:00-05:00,0,1,0,1,1"], "Invalid price"),
        (["2026-12-14T09:30:00-05:00,0.00001,1,0.00001,1,1"], "Invalid price"),  # rounds to 0.00
        (["2026-12-14T09:30:00-05:00,,,,,"], "No priced bars"),
    ],
)
def test_loader_rejects_bad_rows(tmp_path, rows, message):
    path = tmp_path / "bars.csv"
    path.write_text("\n".join([",".join(rp.FIELDS), *rows]), encoding="ascii")
    with pytest.raises(InputError, match=message):
        rp.load(path)


def test_loader_keeps_empty_rows_apart_and_converts_time_zones(tmp_path):
    path = tmp_path / "bars.csv"
    path.write_text("\n".join([
        ",".join(rp.FIELDS),
        "2026-12-14T14:30:00+00:00,100.004,100.5,99.995,100,0.0",
        "2026-12-14T10:30:00-05:00,,,,,",
    ]), encoding="ascii")
    bars, empty = rp.load(path)
    assert [tuple(vars(b).values())[:6] for b in bars] == [
        (datetime(2026, 12, 14, 9, 30, tzinfo=NY), D(100), D("100.50"), D(100), D(100), 0)]
    assert (bars[0].raw_high, bars[0].raw_low) == (D("100.5"), D("99.995"))  # kept for matching
    assert empty == [datetime(2026, 12, 14, 10, 30, tzinfo=NY)]


def test_calendar_separates_half_days_from_missing_bars():
    assert [t.strftime("%H:%M") for t in rp.starts(date(2026, 11, 27))] == [
        "09:30", "10:30", "11:30", "12:30"]
    assert len(rp.starts(date(2026, 12, 14))) == 7
    assert rp.starts(date(2026, 7, 3)) == [] and rp.session(date(2026, 7, 2)) == "FULL_DAY"
    with pytest.raises(InputError, match="calendar"):
        rp.session(date(2027, 1, 4))
    # A half day with all four bars is complete; three bars are not, nor four on a full day.
    days = {date(2026, 11, 27): 4, date(2026, 11, 30): 7, date(2026, 12, 1): 4,
            date(2026, 12, 2): 7, date(2026, 12, 3): 7}
    bars = [Bar(datetime(2026, d.month, d.day, 9 + k, 30, tzinfo=NY), *[D(100)] * 4, 1)
            for d, n in days.items() for k in range(n)]
    _, _, complete, last_warm = rp.window(bars, warmup=3)
    assert complete == [date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 2),
                        date(2026, 12, 3)]
    assert last_warm == date(2026, 12, 2)


def test_market_calendar_matches_every_trading_day_in_the_cache():
    if not AAPL.exists():
        pytest.skip("research/aapl_1h.csv not exported")
    bars, empty = rp.load(AAPL)  # raises on any bar outside a listed session
    seen = {b.time.date() for b in bars} | {t.date() for t in empty}
    days = rp.sessions(bars[0].time.date(), bars[-1].time.date())
    assert set(days) == seen  # rows, priced or empty, exist for every listed session


def test_aapl_baseline_reconciles(tmp_path):
    if not AAPL.exists():
        pytest.skip("research/aapl_1h.csv not exported")
    r, summary = rp.baseline(AAPL)
    data, params, results = summary["data"], summary["parameters"], summary["results"]
    assert (data["rows"], data["priced bars"], data["rows without prices"]) == (5082, 5054, 28)
    assert data["sessions without data"] == ["2026-07-13", "2026-07-14"]
    assert params["P (verified close)"] == "168.89 on 2024-04-04"
    assert params["lower / upper / floor"] == "152.00 / 185.78 / 143.56"
    assert params["capital committed"].startswith("1666.41")
    assert D(results["ending equity"]) == r.start_cash + D(results["net P&L"])
    assert r.broker.fills and all(f.bar >= f.submitted for f in r.broker.fills)
    assert all(f.eligible <= f.bar for f in r.broker.fills)
    rp.write(r, summary, tmp_path)
    assert json.loads((tmp_path / "summary.json").read_text())["results"] == results


# Task 02A regression cases.


def ny(month, day, hour, minute=30, second=0):
    return datetime(2026, month, day, hour, minute, second, tzinfo=NY)


def test_a_delayed_order_waits_for_the_next_bar_start(monkeypatch):
    # The review's case. Monday's orders used to expire only when Tuesday's first bar was
    # matched, so their replacements went out at 10:30:03, inside the 10:30 bar. Session-close
    # cycles (Task 02A item 2) now expire them on Monday; switch those off to keep this route.
    r = rp.Replay(G, cash=D(1000))
    monkeypatch.setattr(r, "_close", lambda before=None: None)
    for b in [bar(MON, 9, 103), bar(TUE, 9, 103), bar(TUE, 10, 99, 103, 99, 103)]:
        r.step(b)
    tuesday = [o for o in r.db.orders() if o.created.astimezone(NY).day == TUE]
    assert [o.created for o in tuesday] == [ny(12, TUE, 10, 30, 3)] * 2
    assert r.broker.fills == []  # the 10:30 bar's open and low may predate both orders
    r.step(bar(TUE, 11, 103, 103, 99, 103))
    fills = r.broker.fills
    assert [(f.bar, f.side, f.price) for f in fills] == [
        (ny(12, TUE, 11), "BUY", D(101)), (ny(12, TUE, 11), "BUY", D(100))]
    assert all(f.bar >= f.submitted for f in fills)
    assert {f.eligible for f in fills} == {ny(12, TUE, 11)}
    assert [f.order for f in fills] == [3, 4]
    times = [c[0] for c in r.cycles]
    assert times == sorted(times)  # the replay clock never runs backwards
    assert [(s.reason, s.bar) for s in r.broker.skipped] == [("submitted after bar start",
                                                             ny(12, TUE, 10))] * 2


def test_a_sale_held_back_by_the_60_second_pause_waits_for_the_next_bar():
    r = play([bar(MON, 9, 103), bar(MON, 10, 103, 103, "100.5", "101.5"),  # buy 101 fills
              bar(MON, 11, 101, "102.5", "99.5", 101),  # buy 100 and sale 102.01 fill
              bar(MON, 12, 102, 102, "101.5", 102)])  # trades through the next sale at 101
    sale = [o for o in r.db.orders() if o.side == "SELL" and o.level == 0][0]
    assert sale.created == ny(12, MON, 12, 31, 1)  # +61 s: a sale blocks selling for 60 s
    assert all(f.side == "BUY" or f.price != D(101) for f in r.broker.fills)
    assert [(s.reason, s.bar, s.price) for s in r.broker.skipped] == [
        ("submitted after bar start", ny(12, MON, 12), D(101))]
    r.step(bar(MON, 13, 102, 102, "101.5", 102))
    assert (r.broker.fills[-1].bar, r.broker.fills[-1].price) == (ny(12, MON, 13), D(101))
    assert r.broker.fills[-1].eligible == ny(12, MON, 13)
    money(r, 102)


def test_an_order_placed_at_the_bar_start_may_use_that_bar():
    r = play([bar(MON, 9, 103), bar(MON, 10, 103, 103, 99, 103)])
    assert [(f.submitted, f.bar) for f in r.broker.fills] == [(ny(12, MON, 10),) * 2] * 2


def test_a_floor_gap_never_sells_on_the_later_rebound():
    r = play(ROUND_TRIP[:2] + [bar(MON, 11, 90, 103, 90, 90)])
    assert [(f.bar.hour, f.side, f.price) for f in r.broker.fills] == [
        (10, "BUY", D(101)), (11, "BUY", D(100))]
    assert r.broker.stock["AAPL"].qty == 2 and r.engine.held == [1, 1]
    assert r.broker.balance + 2 * 90 == D("978.98")
    assert r.stopped_at[0].astimezone(NY).strftime("%d %H:%M") == "14 12:30"
    assert [s.reason for s in r.broker.skipped] == ["floor bar, sale order unknown"]


def test_a_floor_bar_that_opens_through_the_sale_keeps_the_sale():
    # The open is the bar's first trade, so a sale filled there came before the fall.
    r = play(ROUND_TRIP[:2] + [bar(MON, 11, "102.5", 103, 94, 96)])
    assert [(f.side, f.price) for f in r.broker.fills] == [
        ("BUY", D(101)), ("BUY", D(100)), ("SELL", D("102.01"))]
    assert r.broker.skipped == []


def test_an_intrabar_floor_breach_skips_an_unordered_sale():
    r = play(ROUND_TRIP[:2] + [bar(MON, 11, "101.5", 103, 94, 96)])
    assert [f.side for f in r.broker.fills] == ["BUY", "BUY"]
    assert [s.reason for s in r.broker.skipped] == ["floor bar, sale order unknown"]
    assert not r.engine.running and r.engine.held == [1, 1]


def test_a_sale_awaiting_cancellation_is_not_booked():
    r = play(ROUND_TRIP[:2])
    r.broker.delay_cancel = True
    r.step(bar(MON, 11, "101.5", "101.6", 94, 96))  # buy at 100 fills; the floor stops the grid
    assert not r.engine.running
    r.step(bar(MON, 12, 96, 103, 96, 103))  # the unconfirmed sale at 102.01 is traded through
    assert [f.side for f in r.broker.fills] == ["BUY", "BUY"]
    assert r.broker.skipped[-1].reason == "cancel requested"
    r.broker.delay_cancel = False
    r.step(bar(MON, 13, 103))
    assert r.db.orders(live=True) == [] and r.engine.held == [1, 1]
    money(r, 103)


def nov27(hours):
    return [bar(27, h, 103, month=11) for h in hours]


@pytest.mark.parametrize("hours", [(9, 10, 11, 12), (9, 10, 11)], ids=["all bars", "no 12:30"])
def test_half_day_orders_expire_at_13(hours):
    r = play([bar(25, 15, 103, month=11)] + nov27(hours))
    last_event = r.cycles[-1][0]
    r.finish()
    assert r.db.orders(live=True) == []
    assert {o.status for o in r.db.orders()} == {"CANCELED"}
    assert max(o.created for o in r.db.orders()) <= last_event  # nothing new after the last bar
    late = [c for c in r.cycles if c[0].astimezone(NY) >= ny(11, 27, 13, 0, 6)]
    assert late and all(c[5] == () for c in late)  # confirmed by the second read after 13:00
    assert all(c[0].astimezone(NY).date() == date(2026, 11, 27) for c in r.cycles[-12:])


def test_a_missing_final_bar_still_expires_orders_that_day():
    r = play([bar(MON, h, 103) for h in range(9, 14)] + [bar(TUE, 9, 99, 99, 98, 99),
                                                         bar(TUE, 10, 99)])
    assert r.broker.fills == []
    monday_close = [c for c in r.cycles if ny(12, MON, 16, 0) <= c[0].astimezone(NY)
                    < ny(12, TUE, 9)]
    assert monday_close and monday_close[-1][5] == ()


def test_raw_prices_decide_both_floor_and_opening_trade_through(tmp_path):
    path = tmp_path / "prices.csv"
    path.write_text("\n".join([
        ",".join(rp.FIELDS),
        "2026-12-14T11:30:00-05:00,102.016,103,94,98,100",
        "2026-12-14T12:30:00-05:00,99,103,95.004,95.004,100",
    ]), encoding="ascii")
    (gap, near), _ = rp.load(path)
    r = play(ROUND_TRIP[:2] + [gap])
    assert r.engine.held == [1, 1] and not r.engine.running
    r = play(ROUND_TRIP[:2] + [near])
    assert r.engine.running and r.engine.held == [1, 0]


def test_a_zero_volume_bar_never_fills():
    r = play([bar(MON, 9, 103), bar(MON, 10, 103, 103, 99, 101, volume=0)])
    assert r.broker.fills == []
    assert r.equity[-1][3] == D(101)  # still marked at its close
    assert [s.reason for s in r.broker.skipped] == ["zero volume"] * 2


def test_a_sub_cent_low_is_not_a_cent_of_trade_through(tmp_path):
    path = tmp_path / "bars.csv"
    path.write_text("\n".join([
        ",".join(rp.FIELDS),
        "2026-12-14T09:30:00-05:00,103,103,103,103,1000",
        "2026-12-14T10:30:00-05:00,103,103,99.994,101,1000",  # rounds to 99.99, never traded there
    ]), encoding="ascii")
    bars, _ = rp.load(path)
    assert bars[1].low == D("99.99")
    r = play(bars)
    assert [(f.level, f.price) for f in r.broker.fills] == [(1, D(101))]
    assert [s.reason for s in r.broker.skipped] == ["sub-cent trade-through"]


SPLIT = Grid("AAPL", D(100), D("102.01"), 2, 2, D("402.02"), D(95), False)
PER_SHARE = rp.Costs(D(0), D("0.005"), D(0), D(0))
SPLIT_BARS = [bar(MON, 9, 103), bar(MON, 10, 103, 103, 99, 99), bar(MON, 11, 99, "99.5", 98, 99)]


def one_share_fills(monkeypatch, r):
    fill = r.broker.fill
    monkeypatch.setattr(r.broker, "fill", lambda key, qty, price=None: fill(key, 1, price))


def test_split_fills_charge_the_fee_reserved(monkeypatch):
    r = rp.Replay(SPLIT, cash=D("402.02"), costs=PER_SHARE)
    one_share_fills(monkeypatch, r)
    for b in SPLIT_BARS:
        r.step(b)
    fills = r.broker.fills
    assert [(f.side, f.qty) for f in fills] == [("BUY", 1)] * 4
    assert all(f.cash >= 0 for f in fills)
    assert sum(f.fee for f in fills) == D("0.02")  # 0.005 x 2 shares, rounded up once per order
    assert r.broker.balance == 0
    money(r, 99)


def test_an_overdraft_raises_before_cash_or_shares_change(monkeypatch):
    r = rp.Replay(SPLIT, cash=D("402.02"), costs=PER_SHARE)
    one_share_fills(monkeypatch, r)
    for b in SPLIT_BARS[:2]:
        r.step(b)
    r.broker.balance -= D(150)  # a fault outside the reservation rule
    before = (r.broker.balance, r.broker.stock["AAPL"].qty,
              {k: o.filled for k, o in r.broker.book.items()}, len(r.broker.fills))
    with pytest.raises(rp.ReplayError, match="overdraw"):
        r.step(SPLIT_BARS[2])
    assert before == (r.broker.balance, r.broker.stock["AAPL"].qty,
                      {k: o.filled for k, o in r.broker.book.items()}, len(r.broker.fills))
