import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from gridapp import assessment as a
from gridapp import deepseek
from gridapp.broker import Broker
from gridapp.engine import Engine
from gridapp.store import Store
from test_replay import ROUND_TRIP, play

REPORT = Path(__file__).resolve().parents[2] / "dev/claude/03-baseline/summary.json"
VALID = {"summary": "Exposure differs across variants.",
         "limitations": "Only one symbol was tested.",
         "checks": "Compare matched exposure."}


@pytest.fixture
def post(monkeypatch):
    mock = Mock()
    mock.return_value.status_code = 200
    mock.return_value.json.return_value = {
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(VALID)}}],
        "usage": {"total_tokens": 88, "other": "private"}}
    monkeypatch.setattr(deepseek.requests, "post", mock)
    return mock


def test_preview_never_sends_or_loads_a_key(post, monkeypatch, capsys):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert a.main([str(REPORT)]) == 0
    out = capsys.readouterr().out
    assert "return_pct" in out and "sha256" not in out and "paid" in out
    post.assert_not_called()


@pytest.mark.parametrize("path", ["", "variants", "variants.A", "variants.B.second", "costs"])
def test_unexpected_keys_fail_before_network(path, tmp_path, post):
    data = json.loads(REPORT.read_text())
    obj = data
    for part in path.split(".") if path else []:
        obj = obj[part]
    obj["private"] = "sensitive"
    with pytest.raises(ValueError):
        a.payload(json.dumps(data))
    post.assert_not_called()


@pytest.mark.parametrize("bad", ["sensitive", True, {"order": 5}, float("inf"), "NaN"])
def test_summaries_cannot_hide_text_in_a_number(bad):
    data = json.loads(REPORT.read_text())
    data["variants"]["D"]["first"]["fees"] = bad
    with pytest.raises(ValueError):
        a.payload(json.dumps(data))


def test_mock_assessment_is_separate_and_replay_is_unchanged(post, tmp_path, monkeypatch):
    before = play(ROUND_TRIP)
    original = REPORT.read_bytes()
    with monkeypatch.context() as m:
        for cls in (Broker, Engine, Store):
            m.setattr(cls, "__init__", lambda *args, **kwargs: pytest.fail("trading path"))
        m.setattr(Engine, "apply", lambda *args: pytest.fail("execution"))
        m.setenv("DEEPSEEK_API_KEY", "mock-key")
        m.setattr(a, "RESULTS", tmp_path)
        assert a.main([str(REPORT), "--paid-assessment"]) == 0
    report = json.loads(next(tmp_path.iterdir()).read_text())
    assert report["assessment"] == VALID and report["usage"] == {"total_tokens": 88}
    assert "mock-key" not in str(report) and REPORT.read_bytes() == original
    assert post.call_count == 1
    body = post.call_args.kwargs["json"]
    assert body["messages"][0]["content"] == a.PROMPT
    assert json.loads(body["messages"][1]["content"]) == a.payload(original)
    after = play(ROUND_TRIP)
    assert before.cycles == after.cycles and before.equity == after.equity
    assert before.broker.fills == after.broker.fills


@pytest.mark.parametrize("bad", ["", "{", '{"summary":"a","summary":"b"}',
                                 json.dumps(dict(VALID, action="EXIT")),
                                 json.dumps(dict(VALID, summary="START")),
                                 json.dumps(dict(VALID, checks="EXIT")),
                                 json.dumps(dict(VALID, checks="Buy at $10"))])
def test_reject_actions_and_malformed_answers(bad, post):
    post.return_value.json.return_value["choices"][0]["message"]["content"] = bad
    result = a.assess(REPORT.read_bytes(), "mock-key")
    assert result["error"] == "invalid_response" and "assessment" not in result
    assert post.call_count == 1


@pytest.mark.parametrize("status", [401, 402, 429, 500, 503, None])
def test_http_errors_are_sanitized_and_never_retried(status, post):
    if status:
        post.return_value.status_code = status
    else:
        post.side_effect = deepseek.requests.Timeout("mock-key")
    result = a.assess(REPORT.read_bytes(), "mock-key")
    assert result["error"] and "mock-key" not in str(result)
    assert "assessment" not in result and post.call_count == 1
