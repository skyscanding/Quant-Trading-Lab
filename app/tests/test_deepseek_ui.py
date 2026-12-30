import json
import sqlite3
import time
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from gridapp import deepseek
from gridapp.fake import FakeBroker
from gridapp.ui import worker
from gridapp.ui.window import Window

SECRET = "private-test-key"
START = '{"action":"START","symbol":"AAPL","lower":95,"upper":105,"levels":5,"shares":2,"floor":90,"reason":"The price is swinging."}'
HOLD = '{"action":"HOLD","reason":"<img src=x>"}'
EXIT = '{"action":"EXIT","reason":"Take profit."}'


def wait(condition, seconds: float = 5) -> None:
    until = time.monotonic() + seconds
    while not condition():
        QApplication.processEvents()
        assert time.monotonic() < until
        time.sleep(.005)
    QApplication.processEvents()


@pytest.fixture
def window(app, tmp_path, monkeypatch) -> Window:
    (tmp_path / ".env").write_text(f"\ufeff DEEPSEEK_API_KEY = '{SECRET}' ", encoding="utf8")
    monkeypatch.setattr(worker, "CYCLE_SECONDS", .09)
    monkeypatch.setattr(deepseek.requests, "post", Mock(side_effect=AssertionError("No network")))
    w = Window(True, tmp_path)
    w.messages = []
    w.thread.updated.connect(lambda data: w.messages.append(data["error"]))
    w.show()
    w._confirm = Mock(return_value=True)
    try:
        wait(lambda: w.chart.bars)
        w.tabs.setCurrentIndex(4)
        w.spend.setText("1500")
        w.loss.setText("150")
        yield w
    finally:
        if w.thread.isRunning():
            w.close()
        wait(lambda: not w.thread.isRunning() and not w.isVisible())


def rows(root: Path) -> list:
    db = sqlite3.connect(next((root / "state").glob("*.db")))
    try:
        return db.execute("SELECT * FROM decisions").fetchall()
    finally:
        db.close()


@pytest.mark.parametrize("error", [401, 402, 400, 422, 429, 500, 302, "timeout", "network",
                                   "blank", "length", "malformed", "echo"])
def test_errors_redacted(window, error, caplog, capsys) -> None:
    w = window
    post = deepseek.requests.post
    post.side_effect = None
    post.return_value.status_code = error if isinstance(error, int) else 200
    post.return_value.text = SECRET
    if error in ("timeout", "network"):
        post.side_effect = TimeoutError(SECRET) if error == "timeout" else OSError(SECRET)
    elif error == "malformed":
        post.return_value.json.side_effect = ValueError(SECRET)
    else:
        post.return_value.json.return_value = {"choices": [{
            "message": {"content": "  " if error == "blank" else SECRET},
            "finish_reason": "length" if error == "length" else "stop",
        }]}
    w.toggle.click()
    wait(lambda: w.decisions.rowCount() and any(w.messages))
    assert post.call_count == 1 and post.call_args.kwargs["allow_redirects"] is False
    assert w.data["auto"] == (error not in (401, 402))
    assert any("DeepSeek" in message for message in w.messages)
    saved = rows(w.thread.root)
    assert saved[0][-1] == "DeepSeek did not answer."
    assert SECRET not in str((w.data, w.messages, saved, caplog.text, capsys.readouterr()))
    assert not w.live


def test_missing_key_and_confirmation(window) -> None:
    w = window
    assert w.every.currentData() == 5
    (w.thread.root / ".env").unlink()
    w.toggle.click()
    wait(lambda: "Add DEEPSEEK_API_KEY to the .env file in Grid_agent." in w.messages)
    assert not w.data["auto"]
    assert "1,500" in w._confirm.call_args.args[0] and "150" in w._confirm.call_args.args[0]


@pytest.mark.parametrize("action", ["stop", "restart", "close"])
def test_hanging_http_and_late_answer(window, action, monkeypatch) -> None:
    w = window
    started, release, done = Event(), Event(), Event()

    def hang(key: str, facts: dict) -> str:
        if started.is_set():
            assert done.is_set()
            return HOLD
        started.set()
        release.wait(8)
        done.set()
        return START

    monkeypatch.setattr(deepseek, "ask", hang)
    w.toggle.click()
    try:
        wait(started.is_set)
        last = w.data["last"]
        wait(lambda: w.data["last"] > last)
        assert w.data["auto"] and not w.buttons["Start"].isEnabled()
        if action == "close":
            w.close()
            wait(lambda: not w.thread.isRunning(), 2)
            assert not done.is_set()
            return
        if action == "stop":
            w.buttons["Stop"].click()
        else:
            w.toggle.click()
        wait(lambda: not w.data["auto"])
        if action == "restart":
            w.toggle.click()
            wait(lambda: w.data["auto"])
        release.set()
        wait(done.is_set)
        if action == "restart":
            wait(lambda: w.decisions.item(0, 4).text() == "<img src=x>")
            assert "<img" not in w.decisions.item(0, 4).toolTip()
        last = w.data["last"]
        wait(lambda: w.data["last"] > last)
        assert not w.data["grid"] and not w.live
    finally:
        release.set()
        wait(done.is_set)


def test_demo_start_fill_exit_flat(window, monkeypatch) -> None:
    w = window
    offset = 0
    monkeypatch.setattr(worker, "monotonic", lambda: time.monotonic() + offset)
    ask = Mock(side_effect=[START, EXIT])
    monkeypatch.setattr(deepseek, "ask", ask)
    w.every.setCurrentIndex(0)
    w.toggle.click()
    wait(lambda: sum(w.data["held"]) > 0)
    assert w.state.text().endswith("Running (DeepSeek)") and w.sell_floor.isChecked()
    assert w.inputs["Lower price"].text() == "95.00" and not w.inputs["Levels"].isEnabled()
    assert w.buttons["Stop"].isEnabled() and w.buttons["Sell grid shares"].isEnabled()
    offset = 61
    wait(lambda: w.data["state"] == "Stopped" and not w.live and not sum(w.data["held"]))
    assert any(o.price is None and o.filled for o in w.data["orders"])
    assert w.data["auto"] and w.decisions.rowCount() == 2
    assert list(ask.call_args_list[1].args[1]["symbols"]) == ["AAPL"]
    saved = rows(w.thread.root)
    assert [row[2] for row in saved] == ["START", "EXIT"]
    facts = json.loads(saved[0][3])
    assert len(facts["symbols"]) == 6 and facts["budget"] == 1500
    assert "cash" not in facts and "account" not in str(facts) and SECRET not in str(saved)


def test_skip_missing_data_and_null_extras(window, monkeypatch) -> None:
    w = window
    bars = FakeBroker.bars
    monkeypatch.setattr(FakeBroker, "bars", lambda b, s, i: [] if s == "SPY" else bars(b, s, i))
    monkeypatch.setattr(FakeBroker, "capital_flow", Mock(side_effect=RuntimeError(SECRET)))
    ask = Mock(return_value=START.replace("AAPL", "SPY"))
    monkeypatch.setattr(deepseek, "ask", ask)
    w.toggle.click()
    wait(lambda: any("Refused" in message for message in w.messages))
    facts = ask.call_args.args[1]["symbols"]
    assert "SPY" not in facts and facts["AAPL"]["capital_flow"] is None
    assert not w.data["failed"] and not w.live and not w.data["grid"]


def test_slow_reads_do_not_age_the_question(window, monkeypatch) -> None:
    """Live, six symbols need over 40 seconds of reads, so the 60-second limit starts at the fresh ones."""
    offset = 0
    monkeypatch.setattr(worker, "monotonic", lambda: time.monotonic() + offset)

    def slow(broker, symbol) -> list:
        nonlocal offset
        offset += 15
        return []

    monkeypatch.setattr(FakeBroker, "capital_flow", slow)
    monkeypatch.setattr(deepseek, "ask", Mock(return_value=HOLD))
    window.toggle.click()
    wait(lambda: window.decisions.rowCount() and window.decisions.item(0, 3).text() == "Held")


def test_no_paid_questions_while_selling(window, monkeypatch) -> None:
    w = window
    offset = 0
    monkeypatch.setattr(worker, "monotonic", lambda: time.monotonic() + offset)
    ask = Mock(side_effect=[START, EXIT])
    monkeypatch.setattr(deepseek, "ask", ask)
    w.toggle.click()
    wait(lambda: w.data["state"] == "Running" and any(w.data["held"]))
    monkeypatch.setattr(FakeBroker, "positions", lambda b: {})  # the sale cannot finish
    offset += 301
    wait(lambda: w.data["state"] == "Stopping")
    offset += 301
    last = w.data["last"]
    wait(lambda: w.data["last"] > last)
    assert ask.call_count == 2 and "Waiting for the sale" in w.auto_status.text()


def test_stop_drops_queued_decisions(app) -> None:
    t = worker.Worker(True, None)
    for name in ("enable", "answer", "stop_all"):
        t.request(name)
    assert not t.commands


def test_no_paid_questions_outside_grid_hours(window, monkeypatch) -> None:
    w = window
    ask = Mock(return_value=HOLD)
    monkeypatch.setattr(deepseek, "ask", ask)
    monkeypatch.setattr(worker, "monotonic", lambda: time.monotonic() + 6 * 3600)
    wait(lambda: w.data["market"] is False)
    w.toggle.click()
    wait(lambda: "Waiting for market hours" in w.auto_status.text())
    last = w.data["last"]
    wait(lambda: w.data["last"] > last)
    ask.assert_not_called()


def test_permanent_failure_running_grid_continues(window, monkeypatch) -> None:
    w = window
    offset = 0
    monkeypatch.setattr(worker, "monotonic", lambda: time.monotonic() + offset)
    ask = Mock(side_effect=[START, deepseek.PermanentError(401)])
    monkeypatch.setattr(deepseek, "ask", ask)
    w.toggle.click()
    wait(lambda: w.data["state"] == "Running")
    offset += 301
    wait(lambda: not w.data["auto"])
    assert "continues" in w.error.text() and "key" in w.error.text()
    last = w.data["last"]
    wait(lambda: w.data["last"] > last)
    assert w.data["state"] == "Running" and w.live and w.sell_floor.isChecked()


def test_one_read_per_turn_slow_facts_kept_and_manual_orders_private(window, monkeypatch) -> None:
    w = window
    offset = 0
    monkeypatch.setattr(worker, "monotonic", lambda: time.monotonic() + offset)
    w.inputs["Limit price"].setText("50")
    w.buttons["Preview"].click()
    wait(lambda: w.place.isEnabled())
    w.place.click()
    wait(lambda: w.live)
    turns, reads = [], []
    original = w.thread._next

    def next_command(due: float, offline: bool) -> tuple:
        command = original(due, offline)
        turns.append([])
        return command

    monkeypatch.setattr(w.thread, "_next", next_command)
    for name in ("capital_flow", "earnings", "depth", "bars"):
        def read(b, symbol, *args, method=getattr(FakeBroker, name), name=name) -> object:
            turns[-1].append(name)
            reads.append((name, symbol, *args))
            return method(b, symbol, *args)
        monkeypatch.setattr(FakeBroker, name, read)
    ask = Mock(return_value=HOLD)
    monkeypatch.setattr(deepseek, "ask", ask)
    w.toggle.click()
    wait(lambda: w.decisions.rowCount() and w.decisions.item(0, 1).text() == "HOLD")
    offset = 301
    wait(lambda: ask.call_count == 2)
    assert all(len(turn) <= 1 for turn in turns)
    watch = w.data["watch"]
    for name in ("earnings", "capital_flow"):
        assert [r[1] for r in reads if r[0] == name] == watch
    five = [i for i, r in enumerate(reads) if r[0] == "depth"]
    assert len(five) == 2 * len(watch)  # fresh facts are read again, after the slow ones
    assert min(five) > max(i for i, r in enumerate(reads) if r[0] == "earnings")
    facts = ask.call_args.args[1]
    assert not facts["live_orders"] and facts["grid_orders_left_today"] == 44
    assert w.live[0].id not in str(facts)


def test_off_message_cleared_on_next_enable(window, monkeypatch) -> None:
    w = window
    ask = Mock(side_effect=[HOLD, "not json"])
    monkeypatch.setattr(deepseek, "ask", ask)
    w.toggle.click()
    wait(lambda: w.decisions.rowCount() and w.decisions.item(0, 1).text() == "HOLD")
    w.toggle.click()
    wait(lambda: not w.data["auto"])
    w.toggle.click()
    wait(lambda: w.decisions.item(0, 3).text().startswith("Refused"))
    assert any("Refused" in message for message in w.messages) and "is off" not in w.error.text()

def test_stop_during_answer_prevents_start(window, monkeypatch) -> None:
    w = window
    reading, release = Event(), Event()
    original = worker.Engine._read

    def pause_for_stop(e: worker.Engine, extra: str | None = None, *, cycle: bool = False) -> None:
        original(e, extra, cycle=cycle)
        if extra == "AAPL" and not cycle:
            reading.set()
            release.wait(5)

    monkeypatch.setattr(worker.Engine, "_read", pause_for_stop)
    monkeypatch.setattr(deepseek, "ask", Mock(return_value=START))
    w.toggle.click()
    try:
        wait(reading.is_set)
        w.buttons["Stop"].click()
        assert w.thread.stop_flag.is_set()
    finally:
        release.set()
    wait(lambda: not w.data["auto"] and not w.thread.stop_flag.is_set())
    assert not w.data["grid"] and not w.data["orders"]
    assert rows(w.thread.root)[0][-1] != "Started"


def test_missing_running_bars_skips_next_question(window, monkeypatch) -> None:
    w = window
    offset = 0
    monkeypatch.setattr(worker, "monotonic", lambda: time.monotonic() + offset)
    ask = Mock(return_value=START)
    monkeypatch.setattr(deepseek, "ask", ask)
    w.toggle.click()
    wait(lambda: w.data["state"] == "Running")
    monkeypatch.setattr(FakeBroker, "bars", Mock(return_value=[]))
    offset = 301
    wait(lambda: any("Skipped" in message for message in w.messages))
    assert ask.call_count == 1 and w.data["auto"] and not w.data["failed"]
