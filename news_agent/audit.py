"""Per-day JSONL audit log (ported discipline from ai_qt_stock).

Every pipeline stage and, later, every LLM->firewall decision appends one JSON
line to ``output/audit/audit_YYYY-MM-DD.jsonl``. Append-only, fail-open: a
logging failure must never break a run.
"""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

from .models import utcnow

log = logging.getLogger("news_agent.audit")


class AuditLog:
    def __init__(self, audit_dir: Path | str) -> None:
        self.dir = Path(audit_dir)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:  # noqa: BLE001
            log.warning("could not create audit dir %s: %s", self.dir, e)

    def _path(self) -> Path:
        return self.dir / f"audit_{date.today().isoformat()}.jsonl"

    def event(self, event: str, **fields) -> None:
        record = {"ts": utcnow().isoformat(), "event": event, **fields}
        try:
            with self._path().open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as e:  # noqa: BLE001
            log.debug("audit write failed (%s): %s", event, e)
