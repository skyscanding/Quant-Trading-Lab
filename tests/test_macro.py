"""W2-E: economic calendar adapter, blackout windows, geopolitics pass."""
from __future__ import annotations

import json

import pytest

from news_agent.contracts.schemas import MacroEvent
from news_agent.macro import calendar as cal
from news_agent.macro import geo, windows


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


# --- E1: calendar adapters ---------------------------------------------------

def test_finnhub_calendar_normalizes_to_macro_events(monkeypatch):
    payload = {"economicCalendar": [
        {"time": "2026-09-04 12:30:00", "country": "US",
         "event": "Nonfarm Payrolls", "impact": "high",
         "estimate": 180.0, "prev": 175.0, "actual": None},
        {"time": "2026-09-05 08:00:00", "country": "DE",
         "event": "Factory Orders", "impact": "", "estimate": None,
         "prev": 1.1, "actual": -0.3},
    ]}
    calls = []
    monkeypatch.setattr(cal.httpx, "get",
                        lambda url, params=None, timeout=None:
                        calls.append(url) or FakeResponse(payload))
    events = cal.fetch_economic_calendar("2026-09-01", "2026-09-07",
                                         finnhub_key="k")
    assert len(events) == 2
    ev = events[0]
    assert isinstance(ev, MacroEvent)
    assert ev.event == "Nonfarm Payrolls"
    assert ev.importance == "high"
    assert ev.kind == "scheduled"
    assert ev.consensus == pytest.approx(180.0)
    assert ev.when.startswith("2026-09-04T12:30:00")
    assert events[1].importance == "low"       # empty impact -> low
    assert "finnhub.io" in calls[0]


def test_fmp_fallback_when_no_finnhub_key(monkeypatch):
    payload = [{"date": "2026-09-10 12:30:00", "country": "US",
                "event": "CPI YoY", "impact": "High",
                "estimate": 2.9, "previous": 3.0, "actual": None}]
    calls = []
    monkeypatch.setattr(cal.httpx, "get",
                        lambda url, params=None, timeout=None:
                        calls.append(url) or FakeResponse(payload))
    events = cal.fetch_economic_calendar("2026-09-08", "2026-09-12",
                                         finnhub_key=None, fmp_key="k")
    assert len(events) == 1
    assert events[0].event == "CPI YoY"
    assert events[0].importance == "high"      # "High" normalized
    assert "financialmodelingprep.com" in calls[0]


def test_no_keys_no_network(monkeypatch):
    def boom(*a, **k):                         # any HTTP call is a failure
        raise AssertionError("network hit without keys")
    monkeypatch.setattr(cal.httpx, "get", boom)
    assert cal.fetch_economic_calendar("2026-09-01", "2026-09-07") == []


def test_calendar_fails_open_on_http_error(monkeypatch):
    monkeypatch.setattr(cal.httpx, "get",
                        lambda *a, **k: FakeResponse({}, status_code=500))
    assert cal.fetch_economic_calendar("2026-09-01", "2026-09-07",
                                       finnhub_key="k") == []


def test_calendar_fails_open_on_exception(monkeypatch):
    def boom(*a, **k):
        raise OSError("dns down")
    monkeypatch.setattr(cal.httpx, "get", boom)
    assert cal.fetch_economic_calendar("2026-09-01", "2026-09-07",
                                       finnhub_key="k") == []


# --- E2: blackout / high-alert windows + surprise detection ------------------

def _nfp(when="2026-09-04T12:30:00+00:00", importance="high", **kw):
    base = dict(when=when, country="US", event="Nonfarm payrolls",
                importance=importance, consensus=180.0, previous=175.0,
                actual=None, kind="scheduled")
    base.update(kw)
    return MacroEvent(**base)


def test_window_high_alert_before_and_after_event():
    events = [_nfp()]
    w = windows.classify_window("2026-09-04T11:00:00+00:00", events)
    assert w.state == "high_alert"             # 1.5h before, inside 2h pre
    assert w.active[0].event == "Nonfarm payrolls"
    w2 = windows.classify_window("2026-09-04T13:00:00+00:00", events)
    assert w2.state == "high_alert"            # 30min after, inside 1h post


def test_window_clear_outside_and_for_low_importance():
    events = [_nfp()]
    assert windows.classify_window("2026-09-04T08:00:00+00:00",
                                   events).state == "clear"
    low = [_nfp(importance="low")]
    assert windows.classify_window("2026-09-04T12:00:00+00:00",
                                   low).state == "clear"


def test_surprise_detection_relative_deviation():
    hit = _nfp(actual=210.0)                   # 16.7% off consensus > 10%
    miss = _nfp(actual=182.0)                  # 1.1% — within tolerance
    out = windows.detect_surprises([hit, miss])
    assert len(out) == 1
    assert out[0].kind == "surprise"
    assert out[0].actual == pytest.approx(210.0)


def test_surprise_needs_actual_and_consensus():
    assert windows.detect_surprises([_nfp(actual=None)]) == []
    assert windows.detect_surprises([_nfp(consensus=None, actual=99.0)]) == []


def test_surprise_zero_consensus_uses_absolute():
    ev = _nfp(consensus=0.0, actual=0.5)       # |delta| 0.5 >= 0.25 abs floor
    assert len(windows.detect_surprises(ev and [ev])) == 1


# --- E3: geopolitics LLM pass ------------------------------------------------

class FakeRegistry:
    def __init__(self, response="", *, available=True, raise_exc=None):
        self._response = response
        self._available = available
        self._raise = raise_exc

    def available(self, role):
        return self._available

    def complete(self, role, system, user):
        assert role == "macro"
        if self._raise:
            raise self._raise
        return self._response


def _headline_dicts():
    return [{"title": "Strait shipping halted after strikes", "vendor": "R",
             "section": "World"},
            {"title": "Celebrity opens restaurant", "vendor": "X",
             "section": "World"}]


def test_geo_pass_emits_surprise_events():
    resp = json.dumps({"events": [
        {"country": "XX", "event": "Shipping chokepoint closed by strikes",
         "importance": "high"}]})
    out = geo.geopolitics_pass(_headline_dicts(), FakeRegistry(resp),
                               now_iso="2026-09-04T00:00:00+00:00")
    assert len(out) == 1
    ev = out[0]
    assert isinstance(ev, MacroEvent)
    assert ev.kind == "surprise"
    assert ev.importance == "high"
    assert ev.when == "2026-09-04T00:00:00+00:00"


def test_geo_pass_fail_open():
    assert geo.geopolitics_pass(_headline_dicts(),
                                FakeRegistry(available=False),
                                now_iso="2026-09-04T00:00:00+00:00") == []
    assert geo.geopolitics_pass(_headline_dicts(),
                                FakeRegistry(raise_exc=RuntimeError("503")),
                                now_iso="2026-09-04T00:00:00+00:00") == []
    assert geo.geopolitics_pass([], FakeRegistry("{}"),
                                now_iso="2026-09-04T00:00:00+00:00") == []


def test_geo_pass_coerces_bad_rows():
    resp = json.dumps({"events": [
        {"country": "US", "event": "", "importance": "high"},      # no event
        {"country": "RU", "event": "Sanctions expanded",
         "importance": "extreme"},                                  # bad enum
    ]})
    out = geo.geopolitics_pass(_headline_dicts(), FakeRegistry(resp),
                               now_iso="2026-09-04T00:00:00+00:00")
    assert len(out) == 1
    assert out[0].importance == "medium"       # unknown -> medium
