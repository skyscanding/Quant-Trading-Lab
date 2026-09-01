"""W4-K1: shadow paper track — paper-endpoint-only, opt-in, fail-open."""
from __future__ import annotations

import inspect

import pytest

from news_agent.paper import alpaca_paper
from tests.test_storage_taxonomy import make_opp


def test_only_paper_endpoint_exists_in_module():
    src = inspect.getsource(alpaca_paper)
    assert alpaca_paper.PAPER_BASE_URL == "https://paper-api.alpaca.markets"
    # the live host must not appear anywhere (as its own URL)
    assert "https://api.alpaca.markets" not in src


def test_disabled_by_default_no_network(monkeypatch):
    monkeypatch.delenv("NEWS_AGENT_PAPER_TRACK", raising=False)

    def boom(*a):                                    # any call is a failure
        raise AssertionError("network hit while disabled")

    assert alpaca_paper.submit_shadow_orders([make_opp()], post_fn=boom) == []


def test_submits_bracket_to_paper_url(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
    calls = []

    class Resp:
        status_code = 200

    def post(url, payload, headers):
        calls.append((url, payload))
        return Resp()

    out = alpaca_paper.submit_shadow_orders(
        [make_opp(), make_opp(id="short-1", symbol="INTC", direction="short",
                              stop=103.0, target=95.0)],
        post_fn=post, enabled=True)
    assert all(u.startswith("https://paper-api.alpaca.markets")
               for u, _ in calls)
    assert calls[0][1]["side"] == "buy"
    assert calls[0][1]["order_class"] == "bracket"
    assert calls[0][1]["take_profit"] == {"limit_price": 105.0}
    assert calls[0][1]["stop_loss"] == {"stop_price": 97.0}
    assert calls[1][1]["side"] == "sell"             # short maps to sell
    assert [r["status"] for r in out] == ["submitted", "submitted"]


def test_fx_skipped_and_errors_fail_open(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")

    def post(url, payload, headers):
        raise OSError("down")

    fx = make_opp(id="fx-1", symbol="EURUSD", asset="fx", entry_ref=1.1,
                  stop=1.09, target=1.12)
    out = alpaca_paper.submit_shadow_orders([fx, make_opp()],
                                            post_fn=post, enabled=True)
    assert out[0]["status"] == "skipped"
    assert out[1]["status"] == "error"               # logged, not raised


def test_missing_keys_yield_nothing(monkeypatch):
    monkeypatch.setattr(alpaca_paper, "_load_dotenv", lambda: None)
    for var in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "ALPACA_API_SECRET"):
        monkeypatch.delenv(var, raising=False)
    out = alpaca_paper.submit_shadow_orders([make_opp()], enabled=True,
                                            post_fn=lambda *a: None)
    assert out == []
