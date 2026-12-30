from decimal import Decimal as D

import pytest

from gridapp import comparison as cmp
from gridapp import replay as rp
from test_replay import MON, bar


def test_resets_preserve_the_traded_symbol():
    r = cmp.Study(rp.fixed_grid(D(100), "BRK-B"))
    r.engine.moving = True
    r.step(bar(MON, 9, 100))
    r.step(bar(MON, 10, 111))
    r.step(bar(MON, 11, 111))
    assert r.engine.resets and r.grid.symbol == "BRK-B"
    assert {o.symbol for o in r.db.orders()} == {"BRK-B"}


def test_unaffordable_reset_keeps_the_working_grid():
    grid = rp.fixed_grid(D(900), "CAT")
    r = cmp.Study(grid)
    r.engine.moving = True
    r.step(bar(MON, 9, 900))
    r.step(bar(MON, 10, 1200))
    assert r.engine.running and r.grid == grid and not r.engine.resets
    assert r.engine.skipped_resets == 1


def test_non_apple_prices_never_use_the_apple_split_factor():
    from gridapp import history as h
    from datetime import date

    days = rp.sessions(date(2019, 1, 2), date(2019, 4, 2))[:52]
    quotes = dict.fromkeys(days, D(30))
    bars = {t: rp.Bar(t, D(90), D(91), D(89), D(90), 2000)
            for d in days[-2:] for t in rp.starts(d)}
    rows = h.simulate("sample", days[-2:], bars, quotes, quotes, symbol="AMD", scale=D(3))
    assert len(rows) == 4 and all(r["anchor"] == D(90) for r in rows)


def test_window_requires_continuous_history_and_affordable_grid():
    from gridapp import universe as u
    from datetime import date

    days = rp.sessions(date(2026, 1, 2), date(2026, 4, 2))[:52]
    history, window = days[:-2], days[-2:]
    daily = dict.fromkeys(days, (D(90), D(1)))
    bars = {t: rp.Bar(t, D(90), D(91), D(89), D(90), 2000)
            for d in window for t in rp.starts(d)}
    assert u.coverage(window, history, daily, bars) == "ready"
    assert u.coverage(window, history[1:], daily, bars) == "warmup"
    assert u.coverage(window, history, daily, {}) == "hourly_gap"
    daily[history[-1]] = D(1100), D(1)
    assert u.coverage(window, history, daily, bars) == "grid_budget"
    daily[history[-1]] = D(90), D(2)
    assert u.coverage(window, history, daily, bars) == "corporate_action"


def test_barrick_and_spac_history_is_truncated():
    from gridapp import universe as u

    assert len(set(u.SYMBOLS)) == 30
    if not u.DATA.exists():
        pytest.skip("External stock histories required")
    for symbol, day in {"B": "2025-05-09", "USAR": "2025-03-14", "CRML": "2024-02-28"}.items():
        assert u.read(u.DATA / f"{symbol}_daily.csv")[0]["date"] == day


def test_summary_keeps_no_fill_months_and_subtracts_fees_once():
    from gridapp.universe import measures

    blank = dict(return_pct="0", drawdown_pct="0", mean_use_pct="0", stop="", fills="0",
                 realized="0", fees="0", unrealized="0")
    report = measures([blank, dict(blank, return_pct="-0.01", stop="yes", fills="1",
                                   fees=".01", unrealized="-.99")])
    assert report["avg_pct"] == D("-.005")
    assert report["no_fills"] == report["losers"] == report["stops"] == 1
    assert report["realized_less_fees"] + report["unrealized"] == -1
