"""P2-0 backtest orchestration test (D23): run_backtest reads the store, routes
FX through Yahoo's ``=X`` convention, caches bars per distinct symbol, tolerates
missing frames, and returns a well-formed BacktestReport — all offline.
"""
from __future__ import annotations

from news_agent.backtest import replay
from news_agent.contracts.schemas import BacktestReport, Opportunity
from news_agent.storage import RecordStore
from tests.factories import make_opp


def test_run_backtest_routes_caches_and_tolerates_missing(tmp_path):
    calls = []

    def bars_fn(symbol, lookback_days):
        calls.append(symbol)
        return None                       # every frame missing -> all no-data

    with RecordStore(tmp_path / "t.db") as store:
        store.save_opportunities([
            make_opp(id="nvda-1", symbol="NVDA"),
            make_opp(id="nvda-2", symbol="NVDA"),          # same symbol -> cached
            make_opp(id="eur-1", symbol="EURUSD", asset="fx"),
        ])
        report = replay.run_backtest(store, bars_fn=bars_fn, days=30)

    # (a) FX routed as EURUSD=X, equity requested bare.
    assert "NVDA" in calls and "EURUSD=X" in calls
    # (b) one fetch per distinct symbol despite two NVDA ideas (frames cache).
    assert calls.count("NVDA") == 1
    assert sorted(calls) == ["EURUSD=X", "NVDA"]
    # (c) a well-formed report.
    assert isinstance(report, BacktestReport)
    assert report.period == "last-30d"
    for field in ("n_ideas", "hit_rate", "avg_rr", "max_dd", "n_open", "n_no_data"):
        assert hasattr(report, field)
    # (d) missing frames counted, no exception raised.
    assert report.n_no_data > 0


def test_opportunities_since_days_round_trip(tmp_path):
    with RecordStore(tmp_path / "t.db") as store:
        store.save_opportunities([make_opp(id="rt-1", symbol="NVDA")])
        rows = store.opportunities_since_days(30)

    assert len(rows) == 1
    (opp, created_at), = rows
    assert isinstance(opp, Opportunity)
    assert opp.id == "rt-1" and opp.symbol == "NVDA"
    assert isinstance(created_at, str) and created_at        # ISO timestamp
