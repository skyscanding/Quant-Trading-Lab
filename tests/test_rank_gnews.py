"""Coverage for the two previously-untested, contract-critical parsers:
the ranker's truncated-JSON salvage and the Google-News batch decoder.
"""
from __future__ import annotations

import json

from news_agent import gnews
from news_agent.rank import _parse_scores, _salvage_objects


# --- rank salvage ------------------------------------------------------------
def test_parse_scores_wrapped_object():
    raw = '{"scores":[{"id":0,"score":8,"reason":"big"},{"id":1,"score":2,"reason":"meh"}]}'
    out = _parse_scores(raw)
    assert out[0]["score"] == 8.0 and out[1]["score"] == 2.0


def test_parse_scores_bare_array_with_fences():
    raw = '```json\n[{"id":5,"score":7,"reason":"x"}]\n```'
    out = _parse_scores(raw)
    assert out[5]["score"] == 7.0


def test_salvage_recovers_from_truncation():
    # Array cut off mid-way (network truncation) — completed objects survive.
    truncated = '[{"id":0,"score":9,"reason":"a"},{"id":1,"score":4,"reason":"b"},{"id":2,"sc'
    out = _parse_scores(truncated)
    assert set(out) == {0, 1}
    assert out[0]["score"] == 9.0


def test_parse_scores_parses_affects():
    raw = '{"scores":[{"id":0,"score":9,"reason":"x","affects":[{"ticker":"nvda","channel":"Direct"}]}]}'
    out = _parse_scores(raw)
    assert out[0]["affects"] == [{"ticker": "NVDA", "channel": "direct"}]


# --- gnews batch decode ------------------------------------------------------
def _batch_body(url: str) -> str:
    """Reproduce Google's anti-hijack + length-framed batchexecute format."""
    inner = json.dumps(["garturlres", url])
    frame = json.dumps([["wrb.fr", "Fbv4je", inner, None, None, None, "generic"]])
    # )]}' guard, blank line, decimal length line, then the JSON frame line.
    return ")]}'\n\n" + f"{len(frame)}\n" + frame + "\n25\n" + json.dumps([["di", 48]])


def test_parse_batch_response_handles_length_framed_body():
    url = "https://real.example.com/article/123"
    assert gnews.parse_batch_response(_batch_body(url)) == url


def test_parse_batch_response_none_when_absent():
    assert gnews.parse_batch_response(")]}'\n\n25\n" + json.dumps([["di", 1]])) is None


def test_article_id_extraction():
    aid = gnews.article_id("https://news.google.com/rss/articles/CBMiABC123?oc=5")
    assert aid == "CBMiABC123"
    assert gnews.article_id("https://example.com/x") is None
