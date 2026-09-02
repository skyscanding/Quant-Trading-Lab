"""P2-0 wiring tests (D22): the default (no-kwarg) code paths must bind the
real market-data adapters. The engine/feed/replay all fall back to call-time
imports from ``news_agent.data.*``; patching the *source* module suffices.

These are characterization tests — they lock in that "no fn passed" means "use
the real adapter", so a future refactor that silently drops the fallback
(and thus quietly stops fetching prices) fails loudly here.
"""
from __future__ import annotations

from news_agent.data import daily, fx, quotes
from news_agent.monitor import feed
from news_agent.signals import engine
from news_agent.storage import RecordStore
from tests.factories import make_item, make_opp


def test_engine_defaults_bind_real_adapters(monkeypatch):
    # P2-4: the engine's defaults are the Quote-returning producers
    # (get_quote_result / get_fx_quote), so entry provenance can flow.
    seen = {}
    monkeypatch.setattr(quotes, "get_quote_result",
                        lambda s: seen.__setitem__("quote", s) or 100.0)
    monkeypatch.setattr(fx, "get_fx_quote",
                        lambda s: seen.__setitem__("fx", s) or 1.1)
    monkeypatch.setattr(daily, "get_daily_bars",
                        lambda s: seen.setdefault("bars", []).append(s) or object())
    monkeypatch.setattr(daily, "compute_atr",
                        lambda b: seen.__setitem__("atr", True) or 2.0)

    items = [
        make_item(url="https://x/1", score=8.0, sentiment=0.8, direction="long",
                  tickers=["NVDA"], asset_class="equity"),
        make_item(url="https://x/2", score=9.0, sentiment=0.8, direction="long",
                  tickers=["EURUSD"], asset_class="fx"),
    ]
    engine.build_opportunities(items)          # no fn kwargs -> real adapters

    assert seen["quote"] == "NVDA"             # equity quote via get_quote
    assert seen["fx"] == "EURUSD"              # fx rate via get_fx_rate
    assert "NVDA" in seen["bars"] and "EURUSD=X" in seen["bars"]
    assert seen.get("atr") is True             # ATR computed from the bars


def test_feed_defaults_bind_real_adapters(monkeypatch):
    seen = {}
    monkeypatch.setattr(quotes, "get_quote",
                        lambda s: seen.__setitem__("quote", s) or 100.0)
    monkeypatch.setattr(fx, "get_fx_rate",
                        lambda s: seen.__setitem__("fx", s) or 1.1)

    snaps = feed.snapshot_prices(["NVDA", "EURUSD"])   # no fn kwargs

    assert seen["quote"] == "NVDA"
    assert seen["fx"] == "EURUSD"
    assert set(snaps) == {"NVDA", "EURUSD"}


def test_replay_defaults_bind_real_adapters(tmp_path, monkeypatch):
    seen = []

    def probe(symbol, lookback_days=None):
        seen.append(symbol)
        return None                            # None frame -> graded as no-data

    monkeypatch.setattr(daily, "get_daily_bars", probe)

    from news_agent.backtest import replay
    with RecordStore(tmp_path / "t.db") as store:
        store.save_opportunities([make_opp()])           # one equity idea
        replay.run_backtest(store)                        # no bars_fn -> real adapter

    assert seen == ["NVDA"]                     # equity requested bare, once
