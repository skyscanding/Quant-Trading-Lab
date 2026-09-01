"""Pytest bootstrap: put the repo root on sys.path so ``import news_agent`` works,
and provide shared fixtures.
"""
from __future__ import annotations

import sys
from datetime import timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from news_agent.models import Headline, utcnow  # noqa: E402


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
                "ANTHROPIC_API_KEY", "RANK_MODEL", "GEMINI_MODEL"):
        monkeypatch.delenv(var, raising=False)
    from news_agent.config import Config
    cfg = Config()
    cfg.output_dir = tmp_path
    cfg.db_path = tmp_path / "news_agent.db"
    cfg.user_sources_path = tmp_path / "sources.json"
    cfg.resolve_gnews = False
    cfg.rank_model = "deepseek-v4-flash"  # no key -> keyword fallback
    return cfg


RSS_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Test</title>
<item><title>{title}</title><link>{link}</link>
<pubDate>Wed, 27 Aug 2026 10:00:00 GMT</pubDate>
<description>{desc}</description></item>
</channel></rss>"""


def make_rss(title="Test headline about markets", link="https://ex.com/x",
             desc="body") -> bytes:
    return RSS_TEMPLATE.format(title=title, link=link, desc=desc).encode("utf-8")
