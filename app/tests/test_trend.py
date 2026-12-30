from datetime import date
from decimal import Decimal as D

import pytest

from gridapp import replay as rp, trend as tr


def candle(price, scale=1):
    p = D(price)
    return tr.Day(p, p + 1, p - 1, D(scale))


def test_channel_excludes_signal_bar_and_keeps_position_in_between():
    data = [candle(100)] * 200 + [candle(101), candle(103), candle(100), candle(98)]
    assert tr.signal(data[:201], "breakout", False) is False
    assert tr.signal(data[:202], "breakout", False) is True
    assert tr.signal(data[:203], "breakout", True) is True
    assert tr.signal(data, "breakout", True) is False
    assert tr.signal(data[:202], "average", False) is True


def test_entry_lag_whole_shares_and_split():
    data = [candle(100, 2)] * 200 + [candle(103, 2), candle(104, 2), candle(104)]
    rows = list(tr.daily(data, 200, "breakout", D(0)))
    assert rows[0].shares == rows[0].orders == 0
    assert rows[1].shares == 46
    assert rows[1].equity == D("9999.99")
    assert rows[2].shares == 92 and rows[2].equity == rows[1].equity
    assert rows[2].orders == 0


def test_expensive_gap_cannot_borrow_or_resize_using_future_close():
    data = [candle(100)] * 200 + [candle(120), candle(119)]
    gap, retry = tr.daily(data, 200, "hold", D(".0005"))
    assert gap.shares == 0 and gap.equity == 10000 and gap.rejected
    assert retry.shares == 79 and retry.equity < 10000


def test_missing_day_is_not_a_zero_return():
    days = rp.sessions(date(2025, 1, 2), date(2025, 1, 8))
    with pytest.raises(rp.InputError):
        tr.check_days(days, days[:1] + days[2:])


def observed(prices):
    times = rp.starts(date(2025, 1, 2))
    return [rp.Observed(t, p, p, p, p, 10000, p, p, p, p)
            for t, p in zip(times, map(D, prices), strict=True)]


def test_momentum_skips_one_hour_and_flattens_before_the_close():
    bars = observed([100, 50, 102, 103, 104, 105, 106])
    row = tr.intraday(bars, [True]*4, D(0), tr.CASH)
    assert row.shares == 0 and row.orders == 2
    assert row.equity == tr.CASH + 95 * (106 - 102) - row.fees
    assert row.exposure[0] == D("0.969")
    assert tr.intraday(bars, [False]*4, D(0), tr.CASH).equity == tr.CASH


def test_momentum_cannot_see_later_prices_and_uses_a_prior_band():
    prior = [[D(".01")] * 4] * 14
    first = observed([100, 103, 110, 110, 110, 110, 110])
    late = observed([100, 103, 80, 80, 80, 80, 80])
    assert tr.decisions(first, prior, D(100))[:2] == [False, True]
    assert tr.decisions(late, prior, D(100))[:2] == [False, True]
    assert tr.decisions(late, prior, D(104)) == [False] * 4


def test_matched_basket_uses_mean_exposure_before_return():
    active = tr.Step(11000, 1, 1, 0, D(".1"), 1, 0, (D(1),), (D(".1"),))
    cash = tr.Step(10000, 0, 0, 0, D(0), 0, 0, (D(0),), (D("-.2"),))
    row = tr.combine([active, cash])
    assert row["ret"] == D(".05")
    assert row["use"] == D(".5")
    assert row["matched"] == D("-.025")


def test_no_same_close_exit_and_charge_both_sides():
    data = [candle(100)] * 200 + [candle(102), candle(102), candle(95), candle(94)]
    rows = list(tr.daily(data, 200, "breakout", D(".002")))
    assert [r.orders for r in rows] == [0, 1, 0, 1]
    assert rows[-1].shares == 0
    assert rows[-1].equity == (tr.CASH + 93*(D("94")*D(".998") - D("102")*D("1.002"))
                               - sum(r.fees for r in rows))


def test_frictionless_intraday_control_pays_no_slippage_or_fees():
    bars = observed([100, 99, 100, 105, 102, 106, 104])
    row = tr.intraday(bars, [True]*4, None, tr.CASH)
    assert row.fees == 0 and row.equity == 10380


def test_bad_hour_excludes_session_and_invalidates_following_history():
    days = rp.sessions(date(2025, 1, 2), date(2025, 2, 24))[:31]
    source = {t: rp.Observed(t, D(100), D(100), D(100), D(100), 100,
                             D(100), D(100), D(100), D(100))
              for d in days for t in rp.starts(d)}
    del source[rp.starts(days[15])[2]]
    counts = dict(short=0, gap=0, warmup=0, action=0)
    rows = list(tr.hours(days, [candle(100)] * 31, 14, source, counts))
    assert [r[0] for r in rows] == [days[14], days[30]]
    assert counts["gap"] == 1 and counts["warmup"] == 14
