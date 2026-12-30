import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from unittest.mock import Mock

import pytest

from gridapp import broker, deepseek
from gridapp.autopilot import Decision, parse, symbol_facts
from gridapp.fake import FakeBroker
from gridapp.grid import InputError

START = dict(action="START", symbol="AAPL", lower=90.055, upper=110, floor=80,
             levels=3, shares=1, reason="Range.")


@pytest.mark.parametrize("change", [
    {"action": "BUY"}, {"symbol": "<html>"}, {"reason": None}, {"reason": " "},
    {"levels": True}, {"levels": "3"}, {"shares": 1.0}, {"shares": False},
    {"upper": "110"}, {"floor": True}, {"lower": [1]}, {"upper": float("inf")},
    {"lower": float("nan")}, {"reason": {}}, {"shares": 10**500},
])
def test_strict(change: dict) -> None:
    with pytest.raises(InputError):
        parse(json.dumps(START | change))


@pytest.mark.parametrize("text", [
    "[]", "null", "bad", '{"action":"START"}', '{"action":"HOLD","reason":3}',
    '{"action":"EXIT","reason":"ok","action":"HOLD"}', "["*5000 + "]"*5000,
    json.dumps(START).replace("110", "1e99999999999999999999"),
    json.dumps(START).replace("110", "1e300"),
])
def test_malformed(text: str) -> None:
    with pytest.raises(InputError):
        parse(text)


def test_unused_fields_do_not_lose_a_decision() -> None:
    d = parse('{"action":"EXIT","reason":"Broke.","symbol":"AAPL","lower":null,"extra":1}')
    assert d == Decision("EXIT", "Broke.")


def test_cents_and_reason() -> None:
    d = parse(json.dumps(START | {"reason": "<b>\x00\n" + "x"*300}))
    assert d.reason == "<b>" + "x"*197 and d.lower == D("90.06") and d.upper == D(110)


def test_facts() -> None:
    now = datetime(2026, 12, 21, 15, tzinfo=UTC)
    b = FakeBroker(lambda: now)
    b.set_price("AAPL", D(100))
    bars = [replace(bar, high=D(102+i), low=D(82+i), close=D(92+i), volume=10)
            for i, bar in enumerate(b.bars("AAPL", "D")[-21:])]
    flow = [dict(date="20261221", large_in="4", large_out="5", medium_in="7", medium_out="2",
                 small_in="1", small_out="1")]
    earnings = [{"expected_publish_date": f"2026-12-{day}"} for day in (1, 25, 21)]
    facts = symbol_facts(b.prices["AAPL"], bars, bars, now.date(), flow, earnings)
    assert "order_flow" not in json.dumps(facts, allow_nan=False)
    assert facts["daily"]["average_volume_20"] == 10
    assert facts["daily"]["high_20"] == 122 and facts["daily"]["low_20"] == 83
    assert facts["five_minute"]["average_20"] == 102.5
    assert len(facts["daily"]["closes"]) == 20 and facts["daily"]["rsi_14"] == 100
    assert facts["capital_flow"][0]["large"] == -1
    assert facts["next_earnings"] == "2026-12-21" and facts["order_book"] is None
    cost = facts["estimated_cost_distribution"]
    assert cost["average"] == 102 and cost["below_last_pct"] == 38.1
    assert len(cost["volume_pct"]) == 10 and sum(cost["volume_pct"]) == pytest.approx(100, abs=.05)


def test_depth() -> None:
    b = broker.Broker.__new__(broker.Broker)
    b.data = Mock()
    b.data.get_quotes.side_effect = broker.ServerException("ILLEGAL_PARAMETER", "depth not more than 1", 417)
    assert b.depth("KO") is None and b.depth("AAPL") is None
    b.data.get_quotes.assert_called_once_with("KO", "US_STOCK", depth="10")


def test_request(monkeypatch) -> None:
    post = Mock()
    monkeypatch.setattr(deepseek.requests, "post", post)
    post.return_value.status_code = 200
    post.return_value.json.return_value = {"choices": [
        {"finish_reason": "stop", "message": {"content": "answer"}}]}
    assert deepseek.ask("secret", {"last": 99}) == "answer"
    assert post.call_count == 1
    args, kwargs = post.call_args
    assert args == ("https://api.deepseek.com/chat/completions",)
    assert kwargs["headers"]["Authorization"] == "Bearer secret"
    assert kwargs["timeout"] == (5, 30) and kwargs["allow_redirects"] is False
    body = kwargs["json"]
    messages = body.pop("messages")
    assert body == dict(model="deepseek-flash", thinking={"type": "disabled"}, temperature=0,
                        max_tokens=500, response_format={"type": "json_object"}, stream=False)
    assert "json" in messages[0]["content"].lower() and json.loads(messages[1]["content"]) == {"last": 99}

def test_extra_reads_only_keep_public_book_fields() -> None:
    b = broker.Broker.__new__(broker.Broker)
    b.data, b.fundamentals = Mock(), Mock()
    b.data.get_quotes.return_value.json.return_value = dict(
        symbol="KO", asks=[dict(price="65.12", size="7", private="omit")],
        bids=[dict(price="65.10", size="5")])
    assert b.depth("KO") == {"asks": [{"price": 65.12, "size": 7}], "bids": [{"price": 65.10, "size": 5}]}
    for read, get in [(b.earnings, b.fundamentals.get_earnings_calendar),
                      (b.capital_flow, b.fundamentals.get_capital_flow)]:
        get.return_value.json.return_value = []
        assert read("KO") == []
        get.assert_called_once_with("KO")


@pytest.mark.parametrize("field", list(START))
def test_missing_field(field: str) -> None:
    obj = START.copy()
    del obj[field]
    with pytest.raises(InputError):
        parse(json.dumps(obj))
