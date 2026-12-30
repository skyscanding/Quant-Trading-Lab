from datetime import date
from decimal import Decimal as D

import pytest

from gridapp import history as h
from gridapp import replay as rp
from test_replay import MON, bar


snapshot = pytest.mark.skipif(not h.DATA.exists(), reason="External price history required")


def test_early_closures_and_special_days():
    assert len(rp.starts(date(2018, 11, 23))) == 4
    assert rp.starts(date(2018, 12, 5)) == []
    assert rp.starts(date(2022, 6, 20)) == []


def test_down_and_choppy_are_disjoint_and_quiet_is_not_choppy():
    assert h.regime(D("-4"), D(11)) == "down"
    assert h.regime(D("2"), D(10)) == "choppy"
    assert h.regime(D("-2"), D("9.99")) == "other"
    assert h.regime(D("-3"), D(17)) == "other"


def test_patch_preserves_valid_prices_and_never_invents_missing_observations():
    original = bar(MON, 9, 100)
    zero = bar(MON, 10, 101, volume=0)
    ref = bar(MON, 10, 101)
    assert h.choose(original, bar(MON, 9, 103), None)[0] == original
    assert h.choose(zero, None, ref)[0] == ref
    assert h.choose(None, None, zero)[0] is None
    assert h.choose(None, None, None)[0] is None


@snapshot
def test_frozen_history_has_all_regular_and_half_day_bars(tmp_path):
    path = h.repair(tmp_path)
    bars, empty = rp.load(path)
    assert len(bars) == 5089 and not empty and all(b.volume > 0 for b in bars)
    assert [b.time for b in bars] == [
        t for day in rp.sessions(bars[0].time.date(), bars[-1].time.date()) for t in rp.starts(day)]
    assert next(b for b in bars if b.time.date() == date(2024, 7, 3) and b.time.hour == 12).close == D("221.54")


@snapshot
def test_monthly_closes_use_contemporaneous_split_basis():
    close, _ = h.daily()
    assert h.price(close[date(2020, 8, 28)], date(2020, 8, 28)) == D("499.23")
    assert h.price(close[date(2020, 8, 28)], date(2020, 9, 1)) == D("124.81")
    assert h.price(close[date(2026, 12, 18)], date(2026, 12, 18)) == D("337.76")


def test_first_return_includes_previous_close_and_omits_incomplete_final_month():
    spy = {date(2021, 12, 31): D(100), date(2022, 1, 3): D(90),
           date(2022, 1, 31): D(96), date(2022, 2, 1): D(70)}
    months = list(h.monthly(spy))
    assert len(months) == 1 and months[0]["regime"] == "down"
    assert months[0]["spy_pct"] == -4 and months[0]["movement_pct"] > 16


@snapshot
def test_missing_minutes_are_excluded_and_halt_intervals_remain_observed():
    bars = h.indexed(h.DATA / "aapl_aggregated.csv")
    assert all(t not in bars for t in rp.starts(date(2018, 5, 2)))
    assert all(t in bars for t in rp.starts(date(2020, 3, 9)))
    assert all(t in bars for t in rp.starts(date(2025, 12, 24)))


@snapshot
def test_market_and_symbol_can_have_different_regimes():
    close, spy = h.daily()
    months = h.catalog(close, spy, h.indexed(h.DATA / "aapl_aggregated.csv"))
    lookup = {m["month"]: m for m in months}
    assert lookup["2016-04"]["regime"] == "choppy"
    assert lookup["2016-04"]["aapl_regime"] == "down"
    assert lookup["2020-08"]["coverage"] == "split"
    assert lookup["2016-02"]["coverage"] == "missing_3"
    assert lookup["2008-10"]["coverage"] == "daily_only"


@snapshot
def test_range_audit_keeps_daily_extremes_out_of_execution(tmp_path):
    path = h.repair(tmp_path)
    alt = h.range_check(path)
    bars = h.indexed(alt)
    def high(day):
        return max(bars[t].raw_high for t in rp.starts(day))
    assert high(date(2025, 3, 31)) == D("225.62")
    assert high(date(2026, 10, 30)) == D("349.19000244140625")
    assert min(bars[t].raw_low for t in rp.starts(date(2026, 10, 30))) > D("334.35")
    assert len(bars) == 5089
