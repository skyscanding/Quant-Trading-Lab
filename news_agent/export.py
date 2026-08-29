"""JSON export — the stable interchange contract with Trading_agent.

Writes ``news_YYYY-MM-DD.json``: a list of ``Headline.to_dict()`` objects,
byte-compatible in shape with the original news-agent so
``Trading_agent/trading_agent/data/news_feed.py`` keeps working unchanged.
"""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

from .models import Headline

log = logging.getLogger("news_agent.export")


def export_json(headlines: list[Headline], out_dir: Path | str,
                on_date: date | None = None) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    day = (on_date or date.today()).isoformat()
    path = out_dir / f"news_{day}.json"
    path.write_text(
        json.dumps([h.to_dict() for h in headlines], ensure_ascii=False, indent=1),
        encoding="utf-8")
    log.info("exported %d headlines -> %s", len(headlines), path)
    return path
