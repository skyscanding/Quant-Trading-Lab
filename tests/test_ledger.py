"""LLM cost/token ledger tests."""
from __future__ import annotations

import pytest

from news_agent.llm.ledger import (Ledger, cost_usd, estimate_tokens,
                                    price_for)


def test_estimate_tokens():
    assert estimate_tokens(0) == 0
    assert estimate_tokens(4) == 1
    assert estimate_tokens(4000) == 1000


def test_price_prefix_longest_match():
    # deepseek-v4-pro must win over the shorter "deepseek" prefix.
    assert price_for("deepseek-v4-pro") == (0.00055, 0.00219)
    assert price_for("deepseek-v4-flash") == (0.00027, 0.00110)
    assert price_for("gpt-4o-mini") == (0.00015, 0.00060)
    assert price_for("totally-unknown-model") == (0.0, 0.0)


def test_cost_math():
    # deepseek-v4-flash: 1000 in + 1000 out = 0.00027 + 0.00110 = 0.00137
    assert cost_usd("deepseek-v4-flash", 1000, 1000) == pytest.approx(0.00137)
    assert cost_usd("unknown", 5000, 5000) == 0.0


def test_record_and_stats(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        c1 = led.record(role="rank", provider="deepseek", model="deepseek-v4-flash",
                        prompt_chars=4000, completion_chars=400,
                        latency_ms=123.4, ok=True)
        led.record(role="rank", provider="deepseek", model="deepseek-v4-flash",
                   prompt_chars=4000, completion_chars=400,
                   latency_ms=200.0, ok=True)
        led.record(role="analyze", provider="deepseek", model="deepseek-v4-pro",
                   prompt_chars=8000, completion_chars=800, latency_ms=999.0,
                   ok=False, error="429")
        assert c1 == pytest.approx(cost_usd("deepseek-v4-flash", 1000, 100))
        stats = led.stats()
        by_role = {(r["role"], r["model"]): r for r in stats}
        assert by_role[("rank", "deepseek-v4-flash")]["calls"] == 2
        assert by_role[("rank", "deepseek-v4-flash")]["ok"] == 2
        assert by_role[("analyze", "deepseek-v4-pro")]["ok"] == 0
        assert led.total_cost() > 0
