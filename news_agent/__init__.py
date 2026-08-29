"""News_agent — fused daily news → market-signal agent.

M0 scope: durable multi-source news ingestion (concurrent fetch, user-added
sources, full-article body), multi-provider LLM ranking, SQLite storage +
JSONL audit, and a stable ``news_YYYY-MM-DD.json`` export that the sibling
``Trading_agent`` continues to consume.

Later milestones (see ``WORKSPACE_INSPECTION.md``) add directional long/short
ideas with ATR-based SL/TP, continuous overnight monitoring, macro-event
tracking, source/asset self-discovery, and a PySide6 desktop UI.
"""
from __future__ import annotations

__version__ = "0.1.0"  # M0
