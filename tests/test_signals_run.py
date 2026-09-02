"""W1-C4: analyze->signals orchestration + pipeline wiring (offline)."""
from __future__ import annotations

import json

import pytest

from news_agent.contracts.schemas import Opportunity
from news_agent.models import Headline, utcnow
from news_agent.signals.run import analyze_and_signal


class FakeRegistry:
    def __init__(self, response: str):
        self._response = response

    def available(self, role: str) -> bool:
        return True

    def complete(self, role: str, system: str, user: str) -> str:
        return self._response


def _headlines() -> list[Headline]:
    now = utcnow()
    return [Headline(title="Nvidia soars on AI demand", url="https://x/nvda",
                     vendor="Reuters", section="Markets", published=now,
                     summary="s", score=8.0)]


ANALYZE_RESP = json.dumps({"items": [
    {"id": 0, "sentiment": 0.8, "direction": "long", "tickers": ["NVDA"],
     "asset_class": "equity", "thesis": "AI demand accelerating"}]})

ENGINE_STUBS = dict(quote_fn=lambda s: 100.0, bars_fn=lambda s: object(),
                    fx_fn=lambda s: None, atr_fn=lambda b: 2.0)


def test_full_chain_writes_contract_valid_artifact(tmp_config):
    reg = FakeRegistry(ANALYZE_RESP)
    # Exercise the offline gate deliberately: reject every ticker so the chain
    # never reaches the real validate_symbol (which would hit the network). This
    # keeps the suite hermetic — see conftest's no-network guard (D8).
    result, path = analyze_and_signal(
        _headlines(), tmp_config, registry=reg, out_dir=tmp_config.output_dir,
        validate_fn=lambda t: False, **ENGINE_STUBS)
    assert result.opportunities == ()
    assert path is not None and path.exists()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["preset"] == "normal"
    assert "report" in payload and "analysis" in payload["report"]


def test_full_chain_with_validated_ticker(tmp_config):
    reg = FakeRegistry(ANALYZE_RESP)
    result, path = analyze_and_signal(
        _headlines(), tmp_config, registry=reg, out_dir=tmp_config.output_dir,
        validate_fn=lambda t: True, **ENGINE_STUBS)
    assert len(result.opportunities) == 1
    o = result.opportunities[0]
    assert o.symbol == "NVDA" and o.direction == "long"
    assert o.stop == pytest.approx(97.0) and o.target == pytest.approx(105.0)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert len(payload["opportunities"]) == 1
    # the artifact rows round-trip through the frozen contract
    restored = Opportunity.from_dict(payload["opportunities"][0])
    assert restored == o


def test_fail_open_without_llm(tmp_config):
    class DeadRegistry:
        def available(self, role):
            return False

        def complete(self, *a):     # pragma: no cover
            raise AssertionError("must not be called")

    result, path = analyze_and_signal(
        _headlines(), tmp_config, registry=DeadRegistry(),
        out_dir=tmp_config.output_dir, **ENGINE_STUBS)
    assert result.opportunities == ()
    assert path.exists()            # artifact still written, just empty


def test_bad_preset_fails_open_with_error_report(tmp_config):
    """An invalid preset from a programmatic caller must not crash the run —
    the chain degrades to an empty artifact carrying the error."""
    reg = FakeRegistry(ANALYZE_RESP)
    result, path = analyze_and_signal(
        _headlines(), tmp_config, registry=reg, out_dir=tmp_config.output_dir,
        preset="degen", validate_fn=lambda t: True, **ENGINE_STUBS)
    assert result.opportunities == ()
    assert "error" in result.report and "preset" in result.report["error"]
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert "error" in payload["report"]


def test_artifact_write_is_atomic_no_tmp_left(tmp_config):
    reg = FakeRegistry(ANALYZE_RESP)
    _, path = analyze_and_signal(
        _headlines(), tmp_config, registry=reg, out_dir=tmp_config.output_dir,
        validate_fn=lambda t: True, **ENGINE_STUBS)
    assert path.exists()
    assert not list(path.parent.glob("*.json.tmp"))


def test_ticker_gate_counters_in_analysis_report(tmp_config):
    """Gate rejecting everything must be visible (proposed vs kept), so a
    credentials regression is distinguishable from a quiet news day."""
    reg = FakeRegistry(ANALYZE_RESP)
    report: dict = {}
    analyze_and_signal(_headlines(), tmp_config, registry=reg, report=report,
                       validate_fn=lambda t: False, **ENGINE_STUBS)
    assert report["analysis"]["tickers_proposed"] == 1
    assert report["analysis"]["tickers_kept"] == 0


def test_pipeline_signals_flag(tmp_config, sample_headlines, monkeypatch):
    from news_agent import pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "fetch_all",
                        lambda sources, limit, workers: list(sample_headlines))

    captured = {}

    def fake_chain(headlines, cfg, *, preset, out_dir, report=None, **kw):
        captured["n"] = len(headlines)
        captured["preset"] = preset
        from news_agent.signals.engine import EngineResult
        return EngineResult(report={"stub": True}), out_dir / "opportunities_x.json"

    monkeypatch.setattr("news_agent.signals.run.analyze_and_signal", fake_chain)

    from news_agent.pipeline import run_pipeline
    from news_agent.sources import FeedSource
    sources = [FeedSource("Reuters", "Markets", "gnews", "https://x")]
    result = run_pipeline(tmp_config, sources=sources, signals=True,
                          preset="aggressive")
    assert captured["n"] == result.kept_count
    assert captured["preset"] == "aggressive"
    assert result.signals is not None
    assert result.signals_path is not None
