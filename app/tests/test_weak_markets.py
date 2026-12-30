from decimal import Decimal as D

from gridapp import selection as s, weak_markets as w


def test_window_includes_first_loss_and_looks_beyond_end_for_recovery():
    rows = [dict(day=i, equity=D(x)) for i, x in enumerate([10000, 8000, 9000, 9999, 10000])]
    assert w.episode(rows, 1, 2) == dict(dd_pct=20, trough=1, recovery_sessions=3)
    assert w.episode(rows[:-1], 1, 2)["recovery_sessions"] == "open"
    assert w.episode(rows, 2, 4)["recovery_sessions"] == 0


def test_reset_peak_and_compound_returns_within_window():
    rows = [dict(day=i, equity=D(x), ret=D(r), matched=D(".01"), use=D(".4"))
            for i, (x, r) in enumerate([(11000, ".10"), (9900, "-.10")])]
    result = w.period(rows, 0, 1)
    assert result["dd_pct"] == 10 and result["net_pct"] == -1
    assert result["matched_pct"] == D("2.01") and result["exposure_pct"] == 40


def test_terminal_event_credits_shares_once_without_a_synthetic_fill():
    entry = s.Reading(D(100), D(1), D(4), D(2), D(2), D(1), D(1), True, False)
    panel = {1: {"A": entry}, 2: {"A": entry}, 3: {}, 4: {}}
    spy = dict.fromkeys(panel, D(100))
    rows, trades = s.simulate(panel, spy, "risk", 5, settlements={3: {"A": D(80)}})
    assert len(trades) == 1 and trades[0]["qty"] == 19
    assert rows[1]["settled"] == ["A"] and not rows[1]["names"]
    assert rows[2]["equity"] == rows[1]["cash"] == rows[0]["cash"] + 19*80
    rows, trades = s.simulate(panel, spy, "risk", 5, settlements={2: {"A": D(80)}, 3: {"A": D(80)}})
    assert not trades and rows[-1]["equity"] == 10000
