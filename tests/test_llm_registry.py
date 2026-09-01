"""Per-role model registry tests (no network — providers.complete_json mocked)."""
from __future__ import annotations

import pytest

from news_agent.config import Config
from news_agent.llm import providers
from news_agent.llm.ledger import Ledger
from news_agent.llm.registry import ModelSpec, Registry


@pytest.fixture
def cfg_with_key():
    return Config(deepseek_api_key="testkey", openai_api_key=None,
                  anthropic_api_key=None, gemini_api_key=None)


def test_default_roles_resolve(cfg_with_key):
    reg = Registry(cfg_with_key)
    assert reg.spec("rank").model == "deepseek-v4-flash"
    assert reg.spec("thesis").fallbacks == ("deepseek-v4-flash",)
    with pytest.raises(KeyError):
        reg.spec("nonsense")


def test_available_reflects_key():
    reg_ok = Registry(Config(deepseek_api_key="k"))
    reg_no = Registry(Config(deepseek_api_key=None, openai_api_key=None,
                             anthropic_api_key=None, gemini_api_key=None))
    assert reg_ok.available("rank") is True
    assert reg_no.available("rank") is False


def test_load_yaml_overrides(cfg_with_key, tmp_path):
    yml = tmp_path / "models.yaml"
    yml.write_text("rank:\n  model: gpt-4o-mini\n  temperature: 0.5\n",
                   encoding="utf-8")
    reg = Registry.load(cfg_with_key, yaml_path=yml)
    assert reg.spec("rank").model == "gpt-4o-mini"
    assert reg.spec("rank").temperature == 0.5
    assert reg.spec("analyze").model == "deepseek-v4-flash"   # unlisted -> default


def test_reload_picks_up_changes(cfg_with_key, tmp_path):
    yml = tmp_path / "models.yaml"
    yml.write_text("rank:\n  model: gpt-4o\n", encoding="utf-8")
    reg = Registry.load(cfg_with_key, yaml_path=yml)
    assert reg.spec("rank").model == "gpt-4o"
    yml.write_text("rank:\n  model: claude-haiku-4-5\n", encoding="utf-8")
    reg.reload(yaml_path=yml)
    assert reg.spec("rank").model == "claude-haiku-4-5"


def test_complete_uses_fallback_on_transient(cfg_with_key, monkeypatch):
    calls = []

    def fake(model, system, user, key, temperature=0.2, timeout=90.0):
        calls.append(model)
        if model == "deepseek-v4-flash":
            raise RuntimeError("429 rate limit")
        return '{"ok": 1}'

    monkeypatch.setattr(providers, "complete_json", fake)
    reg = Registry(cfg_with_key, {
        "rank": ModelSpec("rank", "deepseek-v4-flash", fallbacks=("deepseek-v4-pro",))})
    assert reg.complete("rank", "sys", "usr") == '{"ok": 1}'
    assert calls == ["deepseek-v4-flash", "deepseek-v4-pro"]   # walked the chain


def test_complete_fail_open_when_all_fail(cfg_with_key, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("503 unavailable")
    monkeypatch.setattr(providers, "complete_json", boom)
    reg = Registry(cfg_with_key, {
        "rank": ModelSpec("rank", "deepseek-v4-flash", fallbacks=("deepseek-v4-pro",))})
    with pytest.raises(RuntimeError, match="all models failed"):
        reg.complete("rank", "s", "u")


def test_complete_skips_role_without_key(monkeypatch):
    called = []
    monkeypatch.setattr(providers, "complete_json",
                        lambda *a, **k: called.append(1) or "{}")
    cfg = Config(deepseek_api_key=None, openai_api_key=None,
                 anthropic_api_key=None, gemini_api_key=None)
    reg = Registry(cfg, {"rank": ModelSpec("rank", "deepseek-v4-flash")})
    with pytest.raises(RuntimeError):
        reg.complete("rank", "s", "u")
    assert called == []                     # never attempted without a key


def test_ledger_records_on_complete(cfg_with_key, tmp_path, monkeypatch):
    monkeypatch.setattr(providers, "complete_json",
                        lambda *a, **k: '{"scored": true}')
    with Ledger(tmp_path / "l.db") as led:
        reg = Registry(cfg_with_key,
                       {"analyze": ModelSpec("analyze", "deepseek-v4-flash")},
                       ledger=led)
        reg.complete("analyze", "system prompt", "user prompt")
        stats = led.stats()
        assert len(stats) == 1
        assert stats[0]["role"] == "analyze" and stats[0]["ok"] == 1
