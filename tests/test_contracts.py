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


# --- Quote (P2-1) ------------------------------------------------------------
def _quote(**over):
    kw = dict(symbol="NVDA", asset="equity", status="ok", level="tick",
              observed_at="2026-09-02T14:00:00+00:00", price=100.0,
              as_of="2026-09-02T13:59:55+00:00", delay_minutes=0,
              source="finnhub")
    kw.update(over)
    return sc.Quote(**kw)


def test_quote_price_iff_ok():
    # ok requires a positive price; a missing price under ok is incoherent.
    with pytest.raises(ValueError):
        _quote(status="ok", price=None)
    # a price under any non-ok status is incoherent (a miss must be a bare cause).
    with pytest.raises(ValueError):
        _quote(status="provider_error", price=1.0, source="finnhub")
    # a valid ok quote round-trips through the JSON contract.
    q = _quote()
    assert sc.Quote.from_dict(q.to_dict()) == q


def test_quote_enum_export():
    props = sc.export_all()["Quote"]["properties"]
    assert props["level"]["enum"] == list(sc.DATA_LEVELS)
    assert props["status"]["enum"] == list(sc.QUOTE_STATUS)
    # Optional[float] must export a real type, not {} (proves the exporter wiring).
    assert props["price"]["type"] == ["number", "null"]


def test_quote_axes_are_independent():
    # kind and staleness are separable: a fresh close and a delayed tick both hold.
    _quote(level="close", delay_minutes=0)
    _quote(level="tick", delay_minutes=15)
    # a negative declared delay is nonsense.
    with pytest.raises(ValueError):
        _quote(delay_minutes=-1)


def test_age_seconds_defaults_to_observed_at():
    q = _quote(observed_at="2026-09-02T14:00:00+00:00",
               as_of="2026-09-02T13:55:00+00:00")
    assert q.age_seconds() == 300.0            # no now arg, no local-clock read
    assert _quote(as_of=None).age_seconds() is None


def test_quote_definitive_only_for_symbol_answers():
    assert _quote(status="ok").definitive is True
    assert _quote(status="not_found", price=None).definitive is True
    assert _quote(status="provider_error", price=None).definitive is False
    assert _quote(status="no_provider", price=None).definitive is False


# --- exporter fixes (D20, D21) -----------------------------------------------
def test_optional_enum_export_allows_null():
    # A nullable enum field must carry None among its allowed values (D20).
    assert None in sc.export_all()["NewsItem"]["properties"]["direction"]["enum"]
    # A required enum field must NOT gain a spurious null.
    assert None not in sc.export_all()["Opportunity"]["properties"]["direction"]["enum"]


def test_pep604_union_exports_type():
    # PEP-604 X | None must export like typing.Optional, not silently drop to {} (D21).
    assert sc._json_type(str | None) == {"type": ["string", "null"]}


# --- P2-4: firewall verdict vocabulary + provenance fields (D5/D10/D18) ------

def _opp_kwargs(**over):
    base = dict(id="x1", asset="equity", symbol="NVDA", direction="long",
                entry_ref=100.0, stop=97.0, target=105.0, atr=2.0, score=0.6,
                thesis="t", news_ids=("u",), firewall="pass", preset="normal")
    base.update(over)
    return base


def test_firewall_verdict_vocabulary():
    sc.Opportunity(**_opp_kwargs(firewall="pass"))
    sc.Opportunity(**_opp_kwargs(firewall="clamped:STOP_CLAMPED+RR_CLAMPED"))
    with pytest.raises(ValueError):
        sc.Opportunity(**_opp_kwargs(firewall="veto:BAD_PRICE"))   # unreachable


def test_firewall_codes_and_provenance_round_trip():
    o = sc.Opportunity(**_opp_kwargs(
        firewall="clamped:STOP_CLAMPED", firewall_codes=("STOP_CLAMPED",),
        entry_as_of="2026-09-02T14:00:00+00:00", entry_level="tick",
        entry_source="finnhub", levels_source="fallback_pct",
        created_at="2026-09-02T14:00:01+00:00"))
    o2 = sc.Opportunity.from_dict(o.to_dict())
    assert o2 == o
    assert o2.firewall_codes == ("STOP_CLAMPED",)


def test_new_opportunity_fields_are_optional_with_safe_defaults():
    o = sc.Opportunity(**_opp_kwargs())
    assert o.entry_level == "unknown" and o.entry_source == ""
    assert o.levels_source == "" and o.firewall_codes == ()
    assert o.created_at is None
    # additive change: nothing new may become required (old rows must load)
    req = set(sc.export_all()["Opportunity"].get("required", []))
    assert req.isdisjoint({"entry_as_of", "entry_level", "entry_source",
                           "levels_source", "firewall_codes", "created_at"})


def test_bad_entry_level_rejected():
    with pytest.raises(ValueError):
        sc.Opportunity(**_opp_kwargs(entry_level="stale"))


# --- P2-4c: relevance is not evidence weight (D17) ---------------------------

def test_newsitem_weight_fields_round_trip():
    item = sc.NewsItem(title="t", url="u", vendor="v", section="Markets",
                       published=None, age_hours=None, score=7.0,
                       weight_source="llm_rank", evidence_weight=7.0)
    got = sc.NewsItem.from_dict(item.to_dict())
    assert got.weight_source == "llm_rank"
    assert got.evidence_weight == 7.0


def test_newsitem_weight_source_vocabulary():
    with pytest.raises(ValueError):
        sc.NewsItem(title="t", url="u", vendor="v", section="Markets",
                    published=None, age_hours=None, score=None,
                    weight_source="vibes")
    # None = untagged (pre-P2 producer) — always legal
    item = sc.NewsItem(title="t", url="u", vendor="v", section="Markets",
                       published=None, age_hours=None, score=None)
    assert item.weight_source is None and item.evidence_weight is None
