"""P2-3 / D1: AppController.save_key side effects (no Qt instantiation)."""
from __future__ import annotations

from types import SimpleNamespace


def _bare_controller(ui_app):
    """AppController without Qt: __new__ + the duck-typed attrs save_key uses."""
    controller = ui_app.AppController.__new__(ui_app.AppController)
    controller.window = SimpleNamespace(append_alert=lambda *a, **k: None)
    controller.refresh_models = lambda: None
    return controller


def test_save_key_clears_symbol_cache_for_market_data_keys(tmp_path, monkeypatch):
    from news_agent.data import quotes
    from news_agent.ui import app as ui_app

    monkeypatch.setattr(ui_app, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    quotes._symbol_cache["NVDA"] = object()          # poisoned memo, any shape
    try:
        _bare_controller(ui_app).save_key("FINNHUB_API_KEY", "k")
        assert quotes._symbol_cache == {}            # un-blacklisted (D1)
        env = (tmp_path / ".env").read_text(encoding="utf-8")
        assert "FINNHUB_API_KEY=k" in env
    finally:
        quotes.clear_symbol_cache()


def test_save_key_keeps_cache_for_llm_keys(tmp_path, monkeypatch):
    from news_agent.data import quotes
    from news_agent.ui import app as ui_app

    monkeypatch.setattr(ui_app, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    marker = object()
    quotes._symbol_cache["NVDA"] = marker
    try:
        _bare_controller(ui_app).save_key("GEMINI_API_KEY", "k")
        assert quotes._symbol_cache.get("NVDA") is marker   # untouched
    finally:
        quotes.clear_symbol_cache()
