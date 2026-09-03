"""W1-B: analysis enrichment + ticker-validation gate tests."""
from __future__ import annotations

import json

import pytest

from news_agent import analyze as an
from news_agent.contracts.schemas import NewsItem
from news_agent.models import Headline, utcnow


class FakeRegistry:
    """Stand-in for llm.Registry with a canned analyze response."""

    def __init__(self, response: str = "", *, raise_exc: Exception | None = None,
                 available: bool = True):
        self._response = response
        self._raise = raise_exc
        self._available = available
        self.calls: list[str] = []

    def available(self, role: str) -> bool:
        return self._available

    def complete(self, role: str, system: str, user: str) -> str:
        self.calls.append(user)
        if self._raise:
            raise self._raise
        return self._response


def _headlines(n: int = 1) -> list[Headline]:
    now = utcnow()
    return [Headline(title=f"Story {i}", url=f"https://x/{i}", vendor="Reuters",
                     section="Markets", published=now, summary="s", score=7.0)
            for i in range(n)]


def _resp(items: list[dict]) -> str:
    return json.dumps({"items": items})


def test_enriches_direction_tickers_sentiment_thesis():
    reg = FakeRegistry(_resp([{"id": 0, "sentiment": 0.8, "direction": "long",
                               "tickers": ["NVDA"], "asset_class": "equity",
                               "thesis": "AI demand accelerating"}]))
    out = an.analyze_headlines(_headlines(1), reg, validate_fn=lambda t: True)
    assert len(out) == 1 and isinstance(out[0], NewsItem)
    assert out[0].direction == "long"
    assert out[0].tickers == ("NVDA",)
    assert out[0].sentiment == pytest.approx(0.8)
    assert out[0].asset_class == "equity"
    assert "AI demand" in out[0].thesis


def test_ticker_gate_drops_hallucinated_symbols():
    reg = FakeRegistry(_resp([{"id": 0, "direction": "long",
                               "tickers": ["NVDA", "FAKE", "ZZZZ"],
                               "asset_class": "equity"}]))
    # Only NVDA validates against a real quote.
    out = an.analyze_headlines(_headlines(1), reg, validate_fn=lambda t: t == "NVDA")
    assert out[0].tickers == ("NVDA",)


def test_bad_enums_coerced_to_none():
    reg = FakeRegistry(_resp([{"id": 0, "direction": "sideways",
                               "asset_class": "crypto", "tickers": []}]))
    out = an.analyze_headlines(_headlines(1), reg, validate_fn=lambda t: True)
    assert out[0].direction is None          # invalid enum -> None (NewsItem stays valid)
    assert out[0].asset_class is None


def test_validate_fn_called_only_for_unique_tickers():
    seen = []
    reg = FakeRegistry(_resp([{"id": 0, "tickers": ["NVDA", "NVDA", "AMD"]}]))
    an.analyze_headlines(_headlines(1), reg, validate_fn=lambda t: seen.append(t) or True)
    assert seen == ["NVDA", "AMD"]           # deduped before validation


def test_fail_open_when_llm_errors():
    reg = FakeRegistry(raise_exc=RuntimeError("503 unavailable"))
    out = an.analyze_headlines(_headlines(2), reg, validate_fn=lambda t: True)
    assert len(out) == 2
    for item in out:                          # un-enriched but still valid NewsItems
        assert item.direction is None and item.tickers == ()
        assert set(item.to_legacy_dict()) == {
            "title", "url", "vendor", "section", "published", "age_hours",
            "score", "reason", "keyword_hits", "affects", "alternates"}


def test_unavailable_role_skips_llm():
    reg = FakeRegistry(available=False)
    out = an.analyze_headlines(_headlines(1), reg, validate_fn=lambda t: True)
    assert reg.calls == []                    # never called the model
    assert out[0].direction is None


def test_default_gate_accepts_fx_pairs_without_quote_lookup(monkeypatch):
    """FX pairs must not be validated against equity quote endpoints
    (Alpaca /stocks 404s on USDJPY) — the default gate recognizes them
    structurally instead."""
    from news_agent.data import quotes

    monkeypatch.setattr(quotes, "validate_symbol", lambda t: False)
    reg = FakeRegistry(_resp([{"id": 0, "direction": "long",
                               "tickers": ["USDJPY", "EURUSD", "FAKEXY"],
                               "asset_class": "fx"}]))
    out = an.analyze_headlines(_headlines(1), reg)   # default gate
    assert out[0].tickers == ("USDJPY", "EURUSD")    # FAKEXY: not a ccy pair


def test_no_validation_keeps_all_tickers():
    reg = FakeRegistry(_resp([{"id": 0, "tickers": ["NVDA", "MADEUP"]}]))
    out = an.analyze_headlines(_headlines(1), reg, validate=False)
    assert out[0].tickers == ("NVDA", "MADEUP")   # gate disabled


def test_salvages_truncated_json():
    truncated = '{"items":[{"id":0,"direction":"long","tickers":["NVDA"]},{"id":1,"dir'
    reg = FakeRegistry(truncated)
    out = an.analyze_headlines(_headlines(2), reg, validate_fn=lambda t: True)
    assert out[0].direction == "long" and out[0].tickers == ("NVDA",)
    assert out[1].direction is None           # the truncated item degrades cleanly


# --- P2-4c: weight provenance flows Headline -> NewsItem (D17) ---------------

def test_weight_provenance_copied_to_newsitem():
    reg = FakeRegistry(_resp([{"id": 0, "sentiment": 0.5, "direction": "long",
                               "tickers": [], "asset_class": "equity",
                               "thesis": "t"}]))
    [h] = _headlines(1)
    h.score, h.weight_source = 7.5, "llm_rank"
    [item] = an.analyze_headlines([h], reg, validate_fn=lambda t: True)
    assert item.weight_source == "llm_rank"
    assert item.evidence_weight == 7.5


def test_untagged_headline_yields_untagged_item():
    reg = FakeRegistry(available=False)            # keyword-fallback mode
    [h] = _headlines(1)
    h.score = 4.0                                  # scored, origin unknown
    [item] = an.analyze_headlines([h], reg, validate_fn=lambda t: True)
    assert item.weight_source is None
    assert item.evidence_weight is None            # unknown origin != evidence
