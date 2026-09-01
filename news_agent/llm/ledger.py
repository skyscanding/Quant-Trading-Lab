"""Per-call LLM cost/token ledger.

Every registry call is recorded to the ``llm_calls`` SQLite table (role, model,
tokens, latency, estimated cost). Token counts are estimated from character
length (~4 chars/token) since not all providers return usage; the estimate is
clearly marked and good enough for budgeting. Cost comes from a per-model price
table (USD per 1K tokens, input/output).
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from ..models import utcnow

log = logging.getLogger("news_agent.llm.ledger")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_calls (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ts                TEXT NOT NULL,
    role              TEXT,
    provider          TEXT,
    model             TEXT,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    total_tokens      INTEGER,
    latency_ms        REAL,
    cost_usd          REAL,
    ok                INTEGER,
    error             TEXT
);
CREATE INDEX IF NOT EXISTS idx_llm_role ON llm_calls(role);
"""

# USD per 1K tokens (input, output). Longest matching prefix wins, so more
# specific model names must be listed; unknown models cost 0 (logged as such).
PRICES: dict[str, tuple[float, float]] = {
    "deepseek-v4-pro": (0.00055, 0.00219),
    "deepseek": (0.00027, 0.00110),   # deepseek-v4-flash + generic
    "gpt-4o-mini": (0.00015, 0.00060),
    "gpt-4o": (0.00250, 0.01000),
    "gpt-": (0.00250, 0.01000),
    "o1": (0.01500, 0.06000),
    "o3": (0.00200, 0.00800),
    "claude-haiku": (0.00080, 0.00400),
    "claude-3-5-haiku": (0.00080, 0.00400),
    "claude": (0.00300, 0.01500),
    "gemini": (0.00015, 0.00060),
}


def estimate_tokens(chars: int) -> int:
    """~4 characters per token, floored at 1 for any non-empty text."""
    return max(1, round(chars / 4)) if chars > 0 else 0


def price_for(model: str) -> tuple[float, float]:
    """Longest-prefix price match; (0, 0) for unknown models."""
    m = (model or "").lower()
    best: tuple[str, tuple[float, float]] | None = None
    for prefix, price in PRICES.items():
        if m.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, price)
    return best[1] if best else (0.0, 0.0)


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    inp, out = price_for(model)
    return inp * prompt_tokens / 1000.0 + out * completion_tokens / 1000.0


class Ledger:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def record(self, *, role: str, provider: str, model: str, prompt_chars: int,
               completion_chars: int, latency_ms: float, ok: bool,
               error: str = "") -> float:
        pt = estimate_tokens(prompt_chars)
        ct = estimate_tokens(completion_chars)
        c = cost_usd(model, pt, ct)
        self.conn.execute(
            "INSERT INTO llm_calls (ts, role, provider, model, prompt_tokens, "
            "completion_tokens, total_tokens, latency_ms, cost_usd, ok, error) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (utcnow().isoformat(), role, provider, model, pt, ct, pt + ct,
             round(latency_ms, 1), round(c, 6), int(ok), error))
        self.conn.commit()
        return c

    def stats(self) -> list[dict]:
        cur = self.conn.execute(
            "SELECT role, model, COUNT(*) AS calls, SUM(total_tokens) AS tokens, "
            "SUM(cost_usd) AS cost, SUM(ok) AS ok "
            "FROM llm_calls GROUP BY role, model ORDER BY cost DESC")
        return [dict(r) for r in cur.fetchall()]

    def total_cost(self) -> float:
        row = self.conn.execute("SELECT SUM(cost_usd) FROM llm_calls").fetchone()
        return float(row[0] or 0.0)
