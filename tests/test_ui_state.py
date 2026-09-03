"""W4-J1: headless ApiState builder — zero Qt imports anywhere in this path."""
from __future__ import annotations

import sys
from datetime import datetime, timezone

import pytest

from news_agent.contracts.schemas import ApiState, MacroEvent
from news_agent.storage import RecordStore
from news_agent.ui import state as ui_state
from tests.factories import make_opp


@pytest.fixture
def store(tmp_path):
    with RecordStore(tmp_path / "ui.db") as s:
        yield s


def now_fn():
    return datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)


def test_no_qt_imports_in_state_path(store):
    ui_state.build_api_state(store, now_fn=now_fn)
    assert not any(m.startswith("PySide6") for m in sys.modules), \
        "ui.state must stay importable/runnable with no Qt"


def test_snapshot_assembles_all_sections(store):
    store.save_opportunities([make_opp()])
    store.watchlist_set("NVDA", "MONITORING", "opp accepted",
                        at=now_fn().isoformat())
    store.upsert_macro_events([MacroEvent(
        when="2026-09-05T12:30:00+00:00", country="US", event="NFP",
        importance="high", consensus=180.0, previous=None, actual=None,
        kind="scheduled")])
    store.state_set("monitor", {"session": "regular", "preset": "normal",
                                "failures": {"news": 0}})

    snap = ui_state.build_api_state(store, extra_status={"running": True},
                                    now_fn=now_fn)
    assert isinstance(snap, ApiState)
    assert snap.session == "regular"
    assert snap.monitor_status["preset"] == "normal"
    assert snap.monitor_status["running"] is True
    assert snap.watchlist[0]["symbol"] == "NVDA"
    assert snap.opportunities[0]["id"] == make_opp().id
    assert snap.macro[0]["event"] == "NFP"
    # frozen contract round-trip (what the Qt layer receives)
    assert ApiState.from_dict(snap.to_dict()).session == "regular"


def test_empty_store_yields_valid_snapshot(store):
    snap = ui_state.build_api_state(store, now_fn=now_fn)
    assert snap.session == "unknown"
    assert snap.watchlist == () and snap.opportunities == ()


def test_broken_section_degrades_not_blanks(store, monkeypatch):
    store.save_opportunities([make_opp()])
    monkeypatch.setattr(store, "watchlist_states",
                        lambda: (_ for _ in ()).throw(Exception("boom")))
    snap = ui_state.build_api_state(store, now_fn=now_fn)
    assert snap.watchlist == ()                      # degraded
    assert len(snap.opportunities) == 1              # others intact


def test_model_registry_rows_no_secrets(tmp_config):
    rows = ui_state.model_registry_rows(tmp_config)
    assert {r["role"] for r in rows} == {"rank", "analyze", "thesis", "macro",
                                         "focus", "narrate"}
    for row in rows:
        assert row["key_env"].endswith("_API_KEY")
        # never leak actual key material
        assert all(not str(v).startswith("sk-") for v in row.values())


def test_cost_ledger_rows(tmp_path):
    rows, total = ui_state.cost_ledger_rows(tmp_path / "ledger.db")
    assert rows == [] and total == 0.0


# --- P2-4: created_at surfaced, panel not silently empty (D5/D10) ------------

def test_opportunities_panel_not_silently_empty(store):
    store.save_opportunities([make_opp()])
    snap = ui_state.build_api_state(store, now_fn=now_fn)
    assert snap.opportunities                    # guards _safe masking a break


def test_opportunity_carries_created_at(store):
    store.save_opportunities([make_opp()])
    snap = ui_state.build_api_state(store, now_fn=now_fn)
    assert snap.opportunities[0].get("created_at")        # D10: stamp survives


# --- P2-4d: a failed panel read is visible, not a quiet empty market (D19) ----

def test_section_error_is_reported(store, monkeypatch):
    monkeypatch.setattr(store, "recent_opportunities",
                        lambda *a, **k: (_ for _ in ()).throw(Exception("boom")))
    snap = ui_state.build_api_state(store, now_fn=now_fn)
    assert snap.opportunities == ()                  # degraded to empty
    assert "opportunities" in snap.section_errors    # ...but the break is surfaced


def test_no_section_errors_when_all_read_ok(store):
    store.save_opportunities([make_opp()])
    snap = ui_state.build_api_state(store, now_fn=now_fn)
    assert snap.section_errors == ()
