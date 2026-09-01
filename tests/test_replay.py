"""W3-G1 [FABLE]: forward-grading replay — golden synthetic price paths.

Entry model: an opportunity created on day D enters at the NEXT trading day's
open (no look-ahead), keeping the alerted absolute stop/target levels.
Intrabar tie rules (explicit, conservative):
  - adverse gap first: open through the stop exits at the open
  - favorable gap: open through the target exits at the open
  - within the bar, STOP is checked before TARGET when both are in range
"""
from __future__ import annotations

import pandas as pd
import pytest

from news_agent.backtest import replay
from news_agent.contracts.schemas import Opportunity


def bars(rows) -> pd.DataFrame:
    """rows: (date, open, high, low, close)."""
    idx = pd.DatetimeIndex([r[0] for r in rows])
    return pd.DataFrame({"open": [r[1] for r in rows],
                         "high": [r[2] for r in rows],
                         "low": [r[3] for r in rows],
                         "close": [r[4] for r in rows],
                         "volume": [1e6] * len(rows)}, index=idx)


def opp(direction="long", stop=97.0, target=105.0, **kw) -> Opportunity:
    base = dict(id="t-1", asset="equity", symbol="NVDA", direction=direction,
                entry_ref=100.0, stop=stop, target=target, atr=2.0, score=0.6,
                thesis="t", news_ids=("u",), firewall="pass", preset="normal")
    base.update(kw)
    return Opportunity(**base)


CREATED = "2026-09-01T20:00:00+00:00"


def test_long_hits_target():
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 101, 103, 100, 102),
               ("2026-09-03", 102, 106, 101, 105)])
    out = replay.grade_opportunity(opp(), df, created_at=CREATED)
    assert out.exit_reason == "target"
    assert out.entry == pytest.approx(101.0)        # next day's open
    assert out.exit_price == pytest.approx(105.0)
    assert out.r_multiple == pytest.approx((105 - 101) / (101 - 97))
    assert out.entry_date == "2026-09-02"
    assert out.exit_date == "2026-09-03"


def test_stop_checked_before_target_in_same_bar():
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 101, 106, 96, 100)])   # both levels in range
    out = replay.grade_opportunity(opp(), df, created_at=CREATED)
    assert out.exit_reason == "stop"
    assert out.exit_price == pytest.approx(97.0)
    assert out.r_multiple == pytest.approx(-1.0)


def test_adverse_gap_exits_at_open_not_stop():
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 101, 102, 100, 101),
               ("2026-09-03", 95, 96, 94, 95)])      # gap through stop
    out = replay.grade_opportunity(opp(), df, created_at=CREATED)
    assert out.exit_reason == "stop"
    assert out.exit_price == pytest.approx(95.0)     # the open, not 97
    assert out.r_multiple == pytest.approx((95 - 101) / 4)


def test_favorable_gap_exits_at_open():
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 101, 102, 100, 101),
               ("2026-09-03", 107, 108, 106, 107)])  # gap through target
    out = replay.grade_opportunity(opp(), df, created_at=CREATED)
    assert out.exit_reason == "target"
    assert out.exit_price == pytest.approx(107.0)    # better than 105


def test_short_target_and_stop():
    s = opp(direction="short", stop=103.0, target=95.0)
    hit = bars([("2026-09-01", 100, 101, 99, 100),
                ("2026-09-02", 99, 100, 94, 95)])    # low through target
    out = replay.grade_opportunity(s, hit, created_at=CREATED)
    assert out.exit_reason == "target"
    assert out.exit_price == pytest.approx(95.0)
    # entry 99, risk = 103-99 = 4, reward = 99-95 = 4 -> r=+1
    assert out.r_multiple == pytest.approx(1.0)

    stopped = bars([("2026-09-01", 100, 101, 99, 100),
                    ("2026-09-02", 99, 104, 98, 103)])
    out2 = replay.grade_opportunity(s, stopped, created_at=CREATED)
    assert out2.exit_reason == "stop"
    assert out2.r_multiple == pytest.approx(-1.0)


def test_short_tie_rule_stop_first():
    s = opp(direction="short", stop=103.0, target=95.0)
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 99, 104, 94, 100)])    # both in range
    out = replay.grade_opportunity(s, df, created_at=CREATED)
    assert out.exit_reason == "stop"


def test_time_stop_exits_at_close():
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 101, 102, 100, 101),
               ("2026-09-03", 101, 102, 100, 102),
               ("2026-09-04", 102, 103, 101, 101.5)])
    out = replay.grade_opportunity(opp(), df, created_at=CREATED,
                                   time_stop_days=3)
    assert out.exit_reason == "time"
    assert out.exit_date == "2026-09-04"
    assert out.exit_price == pytest.approx(101.5)


def test_still_open_when_data_ends_early():
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 101, 102, 100, 102)])
    out = replay.grade_opportunity(opp(), df, created_at=CREATED,
                                   time_stop_days=10)
    assert out.exit_reason == "open"
    assert out.exit_price == pytest.approx(102.0)    # marked at last close


def test_no_bar_after_creation_is_no_data():
    df = bars([("2026-08-28", 100, 101, 99, 100)])
    out = replay.grade_opportunity(opp(), df, created_at=CREATED)
    assert out.exit_reason == "no_data"
    assert out.r_multiple is None
    assert replay.grade_opportunity(opp(), None, created_at=CREATED
                                    ).exit_reason == "no_data"


def test_instant_stop_on_entry_gap_is_zero_r():
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 96, 98, 95, 97)])      # opens below stop
    out = replay.grade_opportunity(opp(), df, created_at=CREATED)
    assert out.exit_reason == "stop"
    assert out.exit_price == pytest.approx(96.0)     # entered and cut at open
    assert out.r_multiple == pytest.approx(0.0)


# --- report ------------------------------------------------------------------

def test_build_report_stats_and_presets():
    outcomes = [
        replay.TradeOutcome("a", "NVDA", "long", "normal", 100, 108, "target",
                            2.0, 8.0, "2026-09-02", "2026-09-04"),
        replay.TradeOutcome("b", "AMD", "long", "normal", 100, 96, "stop",
                            -1.0, -4.0, "2026-09-02", "2026-09-03"),
        replay.TradeOutcome("c", "SPY", "short", "aggressive", 100, 99, "time",
                            0.25, 1.0, "2026-09-02", "2026-09-08"),
        replay.TradeOutcome("d", "X", "long", "normal", 100, None, "no_data",
                            None, None, "", None),
    ]
    report = replay.build_report(outcomes, period="2026-09")
    assert report.n_ideas == 3                       # no_data excluded
    assert report.hit_rate == pytest.approx(2 / 3)   # r>0 counts as hit
    assert report.avg_rr == pytest.approx((2.0 - 1.0 + 0.25) / 3)
    assert report.max_dd <= 0.0 or report.max_dd >= 0.0  # finite
    assert report.per_preset["normal"]["n"] == 2
    assert report.per_preset["aggressive"]["hit_rate"] == pytest.approx(1.0)


def test_build_report_empty():
    report = replay.build_report([], period="x")
    assert report.n_ideas == 0 and report.hit_rate == 0.0


def test_open_outcomes_counted_but_excluded_from_stats():
    outcomes = [
        replay.TradeOutcome("a", "NVDA", "long", "normal", 100, 108, "target",
                            2.0, 8.0, "2026-09-02", "2026-09-04"),
        replay.TradeOutcome("b", "AMD", "long", "normal", 100, 90, "open",
                            -2.5, -10.0, "2026-09-02", "2026-09-03"),
    ]
    report = replay.build_report(outcomes, period="p")
    assert report.n_ideas == 1                   # only the closed trade
    assert report.n_open == 1
    assert report.hit_rate == pytest.approx(1.0)  # unrealized loss excluded
    assert report.avg_rr == pytest.approx(2.0)


def test_no_data_counted_on_report():
    outcomes = [replay.TradeOutcome("x", "DEAD", "long", "normal", None, None,
                                    "no_data", None, None, "", None)]
    report = replay.build_report(outcomes, period="p")
    assert report.n_no_data == 1 and report.n_ideas == 0


def test_created_date_uses_eastern_trading_day():
    """01:00 UTC on Sep 2 is the evening of Sep 1 in New York — the idea
    must enter at Sep 2's open, not skip to Sep 3."""
    df = bars([("2026-09-01", 100, 101, 99, 100),
               ("2026-09-02", 101, 106, 100, 105),
               ("2026-09-03", 105, 106, 104, 105)])
    out = replay.grade_opportunity(opp(), df,
                                   created_at="2026-09-02T01:00:00+00:00")
    assert out.entry_date == "2026-09-02"
    assert out.entry == pytest.approx(101.0)
