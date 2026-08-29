"""Contract-first tests for news_agent/contracts/schemas.py.

These freeze the producer/consumer boundary: NewsItem v2 (ingestion→analysis/UI),
Opportunity (signal engine→UI/backtester), MacroEvent, Directive, BacktestReport,
ApiState. Written before the implementation (TDD red→green).
"""
from __future__ import annotations

import dataclasses

import pytest

from news_agent.contracts import schemas as sc


# --- NewsItem v2 -------------------------------------------------------------
LEGACY_KEYS = {"title", "url", "vendor", "section", "published", "age_hours",
               "score", "reason", "keyword_hits", "affects", "alternates"}


def test_newsitem_legacy_dict_matches_headline_contract():
    """to_legacy_dict() must have EXACTLY the keys Trading_agent consumes."""
    from news_agent.models import Headline
    legacy = Headline(title="t", url="u", vendor="v", section="Markets",
                      published=None).to_dict()
    item = sc.NewsItem(title="t", url="u", vendor="v", section="Markets",
                       published=None, age_hours=None, score=None)
    assert set(item.to_legacy_dict()) == set(legacy) == LEGACY_KEYS


def test_newsitem_roundtrip_with_v2_fields():
    item = sc.NewsItem(
        title="Nvidia jumps", url="https://x", vendor="Reuters",
        section="Markets", published="2026-09-01T10:00:00+00:00",
        age_hours=1.5, score=8.0, reason="ai demand",
        keyword_hits=("nvidia",), affects=({"ticker": "NVDA", "channel": "direct"},),
        sentiment=0.7, direction="long", tickers=("NVDA",), asset_class="equity",
        thesis="AI capex accelerating")
    again = sc.NewsItem.from_dict(item.to_dict())
    assert again == item
    assert again.tickers == ("NVDA",)          # list coerced back to tuple


@pytest.mark.parametrize("field,value", [
    ("direction", "sideways"),
    ("asset_class", "crypto"),
])
def test_newsitem_rejects_bad_enums(field, value):
    kw = dict(title="t", url="u", vendor="v", section="Markets",
              published=None, age_hours=None, score=None)
    kw[field] = value
    with pytest.raises(ValueError):
        sc.NewsItem(**kw)


def test_newsitem_rejects_bad_affect_channel():
    with pytest.raises(ValueError):
        sc.NewsItem(title="t", url="u", vendor="v", section="Markets",
                    published=None, age_hours=None, score=None,
                    affects=({"ticker": "NVDA", "channel": "wormhole"},))


# --- Opportunity -------------------------------------------------------------
def _opp(**over):
    kw = dict(id="opp1", asset="equity", symbol="NVDA", direction="long",
              entry_ref=100.0, stop=95.0, target=110.0, atr=2.5, score=8.0,
              thesis="x", news_ids=("n1",), firewall="pass", preset="normal")
    kw.update(over)
    return sc.Opportunity(**kw)


def test_opportunity_roundtrip():
    opp = _opp(option_hint={"expiry_bucket": "1-2w", "moneyness": "ATM",
                            "class": "call"})
    assert sc.Opportunity.from_dict(opp.to_dict()) == opp


@pytest.mark.parametrize("field,value", [
    ("asset", "bond"),
    ("direction", "hold"),
    ("preset", "yolo"),
])
def test_opportunity_rejects_bad_enums(field, value):
    with pytest.raises(ValueError):
        _opp(**{field: value})


def test_opportunity_long_requires_stop_below_target():
    # A long idea with stop above entry / target below entry is incoherent.
    with pytest.raises(ValueError):
        _opp(direction="long", entry_ref=100.0, stop=105.0, target=110.0)
    with pytest.raises(ValueError):
        _opp(direction="short", entry_ref=100.0, stop=95.0, target=90.0)


# --- MacroEvent / Directive / BacktestReport ---------------------------------
def test_macroevent_kind_enum_and_roundtrip():
    ev = sc.MacroEvent(when="2026-09-05T12:30:00+00:00", country="US",
                       event="Nonfarm Payrolls", importance="high",
                       consensus=160.0, previous=175.0, actual=None,
                       kind="scheduled")
    assert sc.MacroEvent.from_dict(ev.to_dict()) == ev
    with pytest.raises(ValueError):
        dataclasses.replace(ev, kind="rumor")


def test_directive_roundtrip_and_preset_enum():
    d = sc.Directive(id="d1", reason="backtest cleared gates",
                     evidence_refs=("bt_2026-09-15",),
                     focus_tickers=("NVDA", "SPY"),
                     aggressiveness_preset="aggressive",
                     schedule_task={"name": "extra_scan", "when": "13:55"})
    assert sc.Directive.from_dict(d.to_dict()) == d
    with pytest.raises(ValueError):
        dataclasses.replace(d, aggressiveness_preset="reckless")


def test_backtest_report_roundtrip():
    r = sc.BacktestReport(period="2026-08", n_ideas=42, hit_rate=0.55,
                          avg_rr=1.8, max_dd=0.12,
                          per_preset={"normal": {"hit_rate": 0.55}})
    assert sc.BacktestReport.from_dict(r.to_dict()) == r


# --- Immutability + schema export -------------------------------------------
def test_contracts_are_frozen():
    opp = _opp()
    with pytest.raises(dataclasses.FrozenInstanceError):
        opp.score = 9.0  # type: ignore[misc]


def test_json_schema_export_shapes():
    schema = sc.json_schema(sc.Opportunity)
    assert schema["type"] == "object"
    assert "id" in schema["properties"] and "direction" in schema["properties"]
    assert set(schema["required"]) <= set(schema["properties"])
    # enum surfaced for constrained fields
    assert schema["properties"]["direction"].get("enum") == ["long", "short"]


def test_all_schemas_exportable():
    exported = sc.export_all()
    assert {"NewsItem", "Opportunity", "MacroEvent", "Directive",
            "BacktestReport", "ApiState"} <= set(exported)
