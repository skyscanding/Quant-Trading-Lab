"""Frozen contracts shared by the ingestion engine and every consumer
(Qt UI, Trading_agent, backtester, autonomy controller).

Change protocol (ecc-contract-first): change the schema here first, regenerate
JSON Schemas (``python -m news_agent.contracts.export``), then implement.
"""
from __future__ import annotations

from .schemas import (ApiState, BacktestReport, Directive, MacroEvent,
                      NewsItem, Opportunity, export_all, json_schema)

__all__ = ["NewsItem", "Opportunity", "MacroEvent", "Directive",
           "BacktestReport", "ApiState", "json_schema", "export_all"]
