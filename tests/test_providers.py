"""Multi-provider LLM router tests (no network — httpx.post is monkeypatched)."""
from __future__ import annotations

import json

import httpx
import pytest

from news_agent.config import Config
from news_agent.llm import providers


@pytest.mark.parametrize("model,expected", [
    ("deepseek-v4-flash", "deepseek"),
    ("deepseek-v4-pro", "deepseek"),
    ("gpt-4o-mini", "openai"),
    ("o3-mini", "openai"),
    ("openai:gpt-4o", "openai"),
    ("claude-sonnet-5", "anthropic"),
    ("gemini-2.5-flash", "gemini"),
    ("some-unknown-model", "gemini"),
])
def test_provider_name_routing(model, expected):
    assert providers.provider_name(model) == expected


def test_api_key_for_selects_right_key():
    cfg = Config(gemini_api_key="g", deepseek_api_key="d",
                 openai_api_key="o", anthropic_api_key="a")
    assert providers.api_key_for("deepseek-v4-flash", cfg) == "d"
    assert providers.api_key_for("gpt-4o", cfg) == "o"
    assert providers.api_key_for("claude-x", cfg) == "a"
    assert providers.api_key_for("gemini-x", cfg) == "g"


def test_env_var_for():
    assert providers.env_var_for("gpt-4o") == "OPENAI_API_KEY"
    assert providers.env_var_for("claude-x") == "ANTHROPIC_API_KEY"


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_openai_compatible_route_parses_content(monkeypatch):
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None, **kw):
        captured["url"] = url
        captured["headers"] = headers
        return _FakeResp({"choices": [{"message": {"content": '{"scores": []}'}}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    out = providers.complete_json("deepseek-v4-flash", "sys", "user", "KEY")
    assert out == '{"scores": []}'
    assert captured["url"] == providers._DEEPSEEK_URL
    assert captured["headers"]["Authorization"] == "Bearer KEY"


def test_openai_prefix_strips_and_uses_openai_url(monkeypatch):
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None, **kw):
        captured["url"] = url
        captured["model"] = json["model"]
        return _FakeResp({"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    providers.complete_json("openai:gpt-4o", "s", "u", "K")
    assert captured["url"] == providers._OPENAI_URL
    assert captured["model"] == "gpt-4o"          # prefix stripped


def test_anthropic_route_concatenates_text_blocks(monkeypatch):
    def fake_post(url, headers=None, json=None, timeout=None, **kw):
        assert headers["x-api-key"] == "AK"
        assert headers["anthropic-version"]
        return _FakeResp({"content": [{"type": "text", "text": '{"scores":[]}'}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    out = providers.complete_json("claude-sonnet-5", "s", "u", "AK")
    assert json.loads(out) == {"scores": []}
