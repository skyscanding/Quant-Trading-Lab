"""W1-C4: options mapping v1 — deterministic advisory class hints."""
from __future__ import annotations

from news_agent.signals.options import MIN_SCORE_FOR_HINT, option_hint


def test_long_normal_is_atm_call():
    h = option_hint("long", "normal", "equity", 0.7)
    assert h["class"] == "call"
    assert h["expiry_bucket"] == "2-6w"
    assert h["moneyness"] == "ATM"
    assert "advisory" in h["note"]


def test_short_aggressive_is_otm_put_short_dated():
    h = option_hint("short", "aggressive", "equity", 0.8)
    assert h == {"class": "put", "expiry_bucket": "1-2w", "moneyness": "OTM",
                 "note": h["note"]}


def test_conservative_buys_time_and_delta():
    h = option_hint("long", "conservative", "etf", 0.9)
    assert h["expiry_bucket"] == "1-3m"
    assert h["moneyness"] == "ITM"


def test_fx_and_option_assets_get_no_hint():
    assert option_hint("long", "normal", "fx", 0.9) is None
    assert option_hint("long", "normal", "option", 0.9) is None


def test_score_threshold():
    assert option_hint("long", "normal", "equity", MIN_SCORE_FOR_HINT - 0.01) is None
    assert option_hint("long", "normal", "equity", MIN_SCORE_FOR_HINT) is not None
