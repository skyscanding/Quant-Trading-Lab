"""Pytest bootstrap + hermetic-suite guarantees.

Puts the repo root on ``sys.path`` so ``import news_agent`` / ``import tests``
work, and installs the autouse fixtures that make the whole suite hermetic
(P2-0, defects D8/D9):

* no ``.env`` file is ever read (``_load_dotenv`` is neutralised in every
  module that calls it);
* market-data credentials are absent for the duration of each test;
* ``httpx.get`` / ``httpx.post`` / ``httpx.request`` raise — a test that needs
  a network response monkeypatches its own fake, so a *missing* fake surfaces
  as a hard failure instead of a silent live call;
* ``os.environ`` is snapshotted and restored wholesale around every test, so a
  raw ``os.environ[...] = ...`` in one test cannot leak into the next.

Shared object builders live in ``tests/factories.py`` — never import them from
a sibling ``test_*`` module.
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from news_agent.models import Headline, utcnow  # noqa: E402

# Modules that read the .env file on their first market-data / config touch.
_DOTENV_MODULES = (
    "news_agent.config",
    "news_agent.data.quotes",
    "news_agent.paper.alpaca_paper",
    "news_agent.macro.calendar",
)
# Credentials that must never be visible to a test (would enable a live call).
_MARKET_KEYS = (
    "FINNHUB_API_KEY",
    "ALPACA_API_KEY",
    "ALPACA_SECRET_KEY",
    "ALPACA_API_SECRET",
)
# Cross-provider keys whose presence must be identical at session start and end.
_WATCHED_KEYS = (
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "ALPACA_API_KEY",
    "ALPACA_API_SECRET",
)


def _blocked_network(*args, **kwargs):
    raise RuntimeError(
        "outbound network blocked in tests — monkeypatch a fake for this call")


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """Isolate every test from the network, the .env file, and env-var leaks."""
    for modname in _DOTENV_MODULES:
        mod = importlib.import_module(modname)
        if hasattr(mod, "_load_dotenv"):
            monkeypatch.setattr(mod, "_load_dotenv", lambda: None)

    monkeypatch.setattr(httpx, "get", _blocked_network)
    monkeypatch.setattr(httpx, "post", _blocked_network)
    monkeypatch.setattr(httpx, "request", _blocked_network)

    from news_agent.data import quotes
    for key in _MARKET_KEYS:
        monkeypatch.delenv(key, raising=False)
    quotes.clear_symbol_cache()

    env_snapshot = dict(os.environ)
    yield
    quotes.clear_symbol_cache()
    # Wholesale restore — undoes raw os.environ mutations monkeypatch can't see.
    os.environ.clear()
    os.environ.update(env_snapshot)


@pytest.fixture(scope="session", autouse=True)
def _env_leak_guard():
    """Fail the session if a watched credential's presence changed across it."""
    present_at_start = {k: (k in os.environ) for k in _WATCHED_KEYS}
    yield
    for key, was_present in present_at_start.items():
        assert (key in os.environ) == was_present, (
            f"env var {key} presence changed across the session "
            f"(start={was_present}, end={key in os.environ}) — a test leaked it")


@pytest.fixture
def sample_headlines() -> list[Headline]:
    now = utcnow()
    return [
        Headline(title="Nvidia soars on AI chip demand", url="https://ex.com/nvda",
                 vendor="Reuters", section="Markets", published=now,
                 summary="GPU demand strong"),
        Headline(title="Nvidia jumps on AI chip demand", url="https://other.com/nvda2",
                 vendor="Bloomberg", section="Markets", published=now,
                 summary="dup story"),
        Headline(title="Fed holds rates steady amid inflation watch",
                 url="https://ex.com/fed", vendor="CNBC", section="Macro",
                 published=now, summary="FOMC decision"),
    ]


@pytest.fixture
def tmp_config(tmp_path, monkeypatch):
    """A Config pointed entirely at a tmp dir, with no LLM keys (keyword mode)."""
    for var in ("GEMINI_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY", "RANK_MODEL", "GEMINI_MODEL",
                "FINNHUB_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY",
                "ALPACA_API_SECRET"):
        monkeypatch.delenv(var, raising=False)
    from news_agent.config import Config
    cfg = Config()
    cfg.output_dir = tmp_path
    cfg.db_path = tmp_path / "news_agent.db"
    cfg.user_sources_path = tmp_path / "sources.json"
    cfg.resolve_gnews = False
    cfg.rank_model = "deepseek-v4-flash"  # no key -> keyword fallback
    return cfg
