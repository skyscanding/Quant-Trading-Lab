from datetime import date
from decimal import Decimal as D

from gridapp import band, replay as rp


def test_gate_requires_prior_observations_and_accounts_for_gap():
    moves = [D(".02")] * 14
    assert band.bounds(D(90), D(100), moves) == (D("88.2"), D(102))
    assert band.bounds(D(100), D(90), moves) == (D("88.2"), D(102))
    assert band.bounds(D(100), D(100), moves[:-1]) is None
    assert band.bounds(D(100), D(100), moves[:-1] + [None]) is None


def test_hourly_gate_uses_only_this_checkpoint_and_previous_sessions():
    days = rp.sessions(date(2025, 1, 2), date(2025, 2, 6))[:16]
    times = [rp.starts(day)[0] for day in days]
    bars = {t: rp.Observed(t, D(100), D(102), D(97), D(98), 1000) for t in times}
    t = times[14]
    assert band.gate(bars, days[:14], t, D(100)) == "allow"
    bars[t] = rp.Observed(t, D(100), D(101), D(96), D(98), 10, raw_close=D("97.999"))
    assert band.gate(bars, days[:14], t, D(100)) == "below"
    del bars[times[-1]]
    assert band.gate(bars, days[:14], t, D(100)) == "below"
    bars[times[1]] = rp.Bar(times[1], D(100), D(102), D(97), D(98), 0)
    assert band.gate(bars, days[:14], t, D(100)) == "missing"
