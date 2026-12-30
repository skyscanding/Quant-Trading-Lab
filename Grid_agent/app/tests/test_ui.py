import os
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from threading import Event, get_ident
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QLineEdit, QComboBox

from gridapp.fake import FakeBroker
from gridapp.grid import Order, Grid
from gridapp.models import Quote, Unclear
from gridapp.store import NY, Store
from gridapp.ui.window import Window, lock_database
from gridapp.ui import worker


def wait(condition, seconds=4):
    until = time.monotonic() + seconds
    while not condition():
        QApplication.processEvents()
        assert time.monotonic() < until
        time.sleep(0.005)
    QApplication.processEvents()


def button(w, name):
    return next(b for b in w.findChildren(QPushButton) if b.text() == name)


def field(w, name):
    return next(b for b in w.findChildren(QLineEdit) if b.accessibleName() == name)


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "CYCLE_SECONDS", 0.12)
    monkeypatch.setattr(QMessageBox, "question", Mock(return_value=QMessageBox.Yes))
    monkeypatch.setattr(
        QMessageBox,
        "exec",
        lambda box: QMessageBox.question(box.parent(), box.windowTitle(), box.text()),
    )
    w = Window(demo=True, root=tmp_path)
    w.show()
    wait(lambda: w.watch.rowCount() == 6 and w.chart.bars)
    yield w
    w.close()
    wait(lambda: not w.thread.isRunning() and not w.isVisible())


def test_demo_watch_chart_labels_and_layout(window):
    w = window
    assert "DEMO" in w.mode.text() and w.windowTitle() == "Grid Agent"
    assert w.state.text().endswith("Stopped")
    assert w.minimumSizeHint().width() <= 1366 and w.minimumSizeHint().height() <= 710
    for x in w.findChildren(QLineEdit) + w.findChildren(QComboBox):
        assert x.accessibleName()
    assert w.levels.rowCount() >= 2 and "step" in w.summary.text().lower()
    field(w, "Add symbol").setText("amd")
    button(w, "Add").click()
    wait(lambda: w.watch.rowCount() == 7)
    w.watch.selectRow(6)
    wait(lambda: w.chart.symbol == "AMD")
    w.interval.setCurrentText("1 hour")
    wait(lambda: w.chart.bars and (w.chart.bars[-1].time - w.chart.bars[-2].time).seconds == 3600)
    button(w, "Remove").click()
    wait(lambda: w.watch.rowCount() == 6)
    assert [w.tabs.tabText(i) for i in range(4)] == [
        "Positions",
        "Open orders",
        "Order history",
        "Log",
    ]


def test_intervals_and_refresh(window, monkeypatch):
    box = window.interval
    assert [box.itemText(i) for i in range(box.count())] == ["1 min", "5 min", "1 hour", "1 day"]
    assert box.currentText() == "5 min" and "3 seconds" in box.toolTip()
    box.setCurrentText("1 min")
    wait(lambda: len(window.chart.bars) == 200)
    assert window.chart.bars[-1].time - window.chart.bars[-2].time == timedelta(minutes=1)
    t = worker.Worker(True, None)
    monkeypatch.setattr(worker, "monotonic", lambda: 100)
    for interval in ("M1", "M5", "M60", "D"):
        t.request("chart", "KO", interval)
        assert t._next(200, False) == ("chart", ("KO", interval))
        assert t.chart_due == (115 if interval == "M1" else 160)


def test_indicator_warmup_and_short_chart(window, monkeypatch):
    from gridapp.ui import chart

    widget = window.chart
    closes = [float(b.close) for b in widget.bars]
    assert len(closes) == 200
    for name in ("macd", "rsi"):
        monkeypatch.setattr(chart, name, Mock(wraps=getattr(chart, name)))
    widget.setFixedHeight(330)
    widget.grab()
    chart.macd.assert_called_with(closes)
    chart.rsi.assert_called_with(closes)
    chart.macd.reset_mock()
    chart.rsi.reset_mock()
    widget.setFixedHeight(320)
    widget.grab()
    chart.macd.assert_not_called()
    chart.rsi.assert_not_called()


def test_statistics_and_six_visible_rows(window):
    w = window
    assert w.watch.parentWidget().width() == 249
    assert w.watch.rowViewportPosition(5) + w.watch.rowHeight(5) <= w.watch.viewport().height()
    assert len(w.stats) == 12
    wait(lambda: w.stats["average"].text() != "—")
    assert all(v.isVisible() and v.text() != "—" for v in w.stats.values())
    w.watch.selectRow(2)
    assert w.stats["pre_close"].text() == "499.00"
    w.data["quotes"]["QQQ"] = Quote(D("495"), None, stats={
        "turnover": D("0.004393"), "yield": D("0.003198"),
        "market_value": D("4910000000000"), "volume": D("146210000"),
    })
    w._quote()
    for key, text in [("open", "—"), ("turnover", "0.44%"), ("yield", "0.32%"),
                      ("market_value", "4.91T"), ("volume", "146.21M")]:
        assert w.stats[key].text() == text


def test_daily_volume_excludes_new_york_today_and_uses_exactly_twenty():
    # Just past midnight UTC is still the previous day in New York.
    now = datetime(2026, 12, 22, 1, tzinfo=UTC)
    bars = FakeBroker(lambda: now).bars("KO", "D")
    bars = [replace(b, volume=i) for i, b in enumerate(bars)]
    today = now.astimezone(NY).date()
    assert worker.average_volume(bars, today) == D("188.5")
    assert worker.average_volume(bars[:-1], today) == D("188.5")
    with pytest.raises(Unclear):
        worker.average_volume(bars[-20:], today)


def test_average_after_chart_retries_and_caches_by_symbol_and_day(app, tmp_path, monkeypatch):
    t = worker.Worker(True, tmp_path)
    calls, results = [], []
    now = 0
    bars = FakeBroker.bars

    def fetch(broker, symbol, period):
        calls.append((now, symbol, period))
        if period == "D" and now == 0:
            raise worker.Refused("Daily bars unavailable.")
        return bars(broker, symbol, period)

    def commands():
        nonlocal now
        yield "cycle", ()
        for now, symbol in [(0, "KO"), (59, "KO"), (60, "KO"), (61, "SPY"), (62, "KO"),
                            (10 * 3600, "KO"), (14 * 3600 + 1, "KO")]:
            t.request("chart", symbol, "M1")
            yield worker.Worker._next(t, float("inf"), False)
            if t.average_symbol:
                yield worker.Worker._next(t, float("inf"), False)
        yield "quit", ()

    monkeypatch.setattr(FakeBroker, "bars", fetch)
    monkeypatch.setattr(worker, "monotonic", lambda: now)
    monkeypatch.setattr(t, "_next", Mock(side_effect=commands()))
    t.updated.connect(results.append)
    t.run()
    assert calls[:2] == [(0, "KO", "M1"), (0, "KO", "D")]
    assert [(at, s) for at, s, p in calls if p == "D"] == [
        (0, "KO"), (60, "KO"), (61, "SPY"), (14 * 3600 + 1, "KO")
    ]
    assert any("Daily bars unavailable" in d["error"] for d in results)
    assert not any(d["failed"] for d in results)
    assert results[-1]["averages"]["KO"] > 0


def test_daily_chart_reuses_success_after_failure(app, tmp_path, monkeypatch):
    t = worker.Worker(True, tmp_path)
    results = []
    bars = FakeBroker.bars
    now = 0

    def fetch(broker, symbol, period):
        nonlocal now
        now += 1
        if now == 1:
            raise Unclear("No daily chart.")
        return bars(broker, symbol, period)

    def commands():
        nonlocal now
        yield "cycle", ()
        for now in (0, 60, 120):
            yield "chart", ("KO", "D")
        yield "quit", ()

    monkeypatch.setattr(FakeBroker, "bars", fetch)
    monkeypatch.setattr(worker, "monotonic", lambda: now)
    monkeypatch.setattr(t, "_next", Mock(side_effect=commands()))
    t.updated.connect(results.append)
    t.run()
    assert results[1]["error"] == "No daily chart."
    assert results[2]["averages"]["KO"] > 0
    assert results[3]["averages"] == results[2]["averages"]


def test_grid_heading_selection_warning_and_confirmation(window):
    w = window
    saved = w._grid()
    w.data.update(grid=saved, held=[3])
    w.watch.selectRow(2)
    assert "QQQ" in w.grid_title.text() and "AAPL holds 3 shares" in w.grid_title.text()
    w.send = Mock()
    for last, warning in [(495, "above this range. Buy orders can still be placed. They need a fall to fill."),
                          (96, "at or below this range. No buys until it rises."),
                          (95, "at or below this range. No buys until it rises."),
                          (104, ""), (100, ""), (None, "")]:
        w.data["quotes"]["QQQ"] = Quote(D(last) if last else None, None)
        w._plan()
        expected = f"QQQ is at {last:.2f}, {warning}" if warning else ""
        assert w.range_note.text().replace("\n", " ") == expected
        button(w, "Start").click()
        text = QMessageBox.question.call_args.args[2]
        assert expected in text.replace("\n", " ") if warning else "this range" not in text
        assert w.send.call_args.args[0] == "start" and w.send.call_args.args[1].symbol == "QQQ"
    w.data["state"] = "Stopping"
    w._plan()
    assert "AAPL" in w.grid_title.text() and "QQQ" not in w.grid_title.text()


def test_demo_keeps_separate_fresh_records(app, tmp_path):
    state = tmp_path / "state"
    for i in range(2):
        w = Window(demo=True, root=tmp_path)
        w.show()
        try:
            wait(lambda: w.data)
            assert not any(msg == "First run" for _, msg in w.data["logs"])
            w.send("error", "First run" if not i else "Second run")
            wait(lambda: w.error.text())
        finally:
            w.close()
            wait(lambda: not w.thread.isRunning() and not w.isVisible())
        assert not (state / "grid.db").exists()
        files = list(state.glob(f"demo-????????-??????-{os.getpid()}.db"))
        assert len(files) == i + 1
    messages = set()
    for file in files:
        with closing(Store(file)) as db:
            messages.update(msg for _, msg in db.logs())
    assert {"First run", "Second run"} <= messages


def test_preview_place_confirm_cancel_selected(window):
    w = window
    field(w, "Limit price").setText("50")
    assert not button(w, "Place").isEnabled()
    button(w, "Preview").click()
    wait(lambda: button(w, "Place").isEnabled())
    button(w, "Place").click()
    wait(lambda: w.orders.rowCount() == 1)
    text = QMessageBox.question.call_args.args[2].upper()
    assert all(s in text for s in ("AAPL", "BUY", "1", "50"))
    w.orders.selectRow(0)
    button(w, "Cancel selected").click()
    wait(lambda: w.orders.rowCount() == 0)
    assert w.history.rowCount() == 1


def test_s8_running_demo_grid_buys_sells_stop_sell_reaches_engine(window):
    w = window
    button(w, "Start").click()
    wait(lambda: w.state.text().endswith("Running") and w.chart.lines)
    assert "AAPL" in QMessageBox.question.call_args.args[2]
    wait(lambda: {o.side for o in w.data["orders"] if o.filled} == {"BUY", "SELL"})
    button(w, "Stop").click()
    wait(lambda: "Stopped" in w.state.text() and not w.live)
    button(w, "Sell grid shares").click()
    wait(lambda: any("Requested sale" in m for _, m in w.data["logs"]))
    assert "market" in QMessageBox.question.call_args.args[2].lower()


def test_s7_stop_all_while_cycle_busy_worker_owns_broker(app, window, monkeypatch):
    started, release = Event(), Event()
    tids = []
    place = FakeBroker.place

    def slow(self, o):
        tids.append(get_ident())
        started.set()
        release.wait(2)
        place(self, o)

    monkeypatch.setattr(FakeBroker, "place", slow)
    button(window, "Start").click()
    wait(started.is_set)
    QMessageBox.question.reset_mock()
    button(window, "Stop all").click()
    assert window.thread.stop_flag.is_set()
    QMessageBox.question.assert_not_called()
    release.set()
    wait(lambda: window.state.text().endswith("Stopped") and window.history.rowCount())
    assert len(tids) == 1 and tids[0] != get_ident()


def test_s13_error_line_and_log_no_confirmation_on_invalid(window):
    w = window
    field(w, "Lower price").setText("zero")
    button(w, "Start").click()
    wait(lambda: w.error.text() and any(w.error.text() == m for _, m in w.data["logs"]))
    QMessageBox.question.assert_not_called()
    assert not w.data["orders"]


def test_s11_close_stops_all_waits_and_names_unconfirmed(window, monkeypatch):
    w = window
    monkeypatch.setattr(FakeBroker, "cancel", lambda self, key: None)
    button(w, "Start").click()
    wait(lambda: w.orders.rowCount())
    key = w.data["orders"][0].id
    QMessageBox.question.reset_mock()
    QMessageBox.question.return_value = QMessageBox.No
    w.close()
    started = w.close_timer.isActive()
    assert w.isVisible() and w.close_timer.interval() == 15000
    w.close_timer.timeout.emit()
    assert key in QMessageBox.question.call_args.args[2]
    assert w.isVisible()
    QMessageBox.question.return_value = QMessageBox.Yes
    w.close()
    w.close_timer.timeout.emit()
    wait(lambda: not w.thread.isRunning())
    assert started


def test_s12_one_copy_per_database(app, tmp_path):
    lock = lock_database(tmp_path)
    with pytest.raises(ValueError):
        lock_database(tmp_path)
    lock.unlock()
    lock_database(tmp_path).unlock()


def test_s1_s13_bad_settings_in_tmp_show_error_and_close_cleanly(app, tmp_path):
    w = Window(demo=False, root=tmp_path)
    w.show()
    wait(lambda: w.error.text())
    assert "SANDBOX" in w.mode.text()
    assert w.data["logs"] and not w.data["orders"]
    w.close()
    wait(lambda: not w.thread.isRunning() and not w.isVisible())


def test_s7_stopping_visible_until_slow_cancellation_confirmed(window, monkeypatch):
    w = window
    started, release, cancelling, finish = Event(), Event(), Event(), Event()
    place, cancel = FakeBroker.place, FakeBroker.cancel

    def pause(self, o):
        started.set()
        release.wait(2)
        place(self, o)

    def slow(self, key):
        cancelling.set()
        finish.wait(2)
        cancel(self, key)

    monkeypatch.setattr(FakeBroker, "place", pause)
    monkeypatch.setattr(FakeBroker, "cancel", slow)
    button(w, "Start").click()
    wait(started.is_set)
    button(w, "Stop all").click()
    release.set()
    wait(cancelling.is_set)
    try:
        assert w.state.text().endswith("Stopping")
    finally:
        finish.set()
    wait(lambda: w.state.text().endswith("Stopped") and not w.live)


def test_s11_close_with_orders_cancels_then_quits_without_prompt(window, monkeypatch):
    w = window
    confirmed = []
    cancel = FakeBroker.cancel

    def record(self, key):
        cancel(self, key)
        confirmed.append(key)

    monkeypatch.setattr(FakeBroker, "cancel", record)
    field(w, "Limit price").setText("50")
    button(w, "Preview").click()
    wait(lambda: button(w, "Place").isEnabled())
    button(w, "Place").click()
    wait(lambda: w.orders.rowCount() == 1)
    key = w.live[0].id
    QMessageBox.question.reset_mock()
    w.close()
    wait(lambda: not w.thread.isRunning() and not w.isVisible())
    assert key in confirmed and not w.live
    QMessageBox.question.assert_not_called()


def test_disconnected_startup_cannot_accept_commands(app, tmp_path):
    w = Window(demo=False, root=tmp_path)
    w.show()
    try:
        wait(lambda: w.error.text())
        assert not button(w, "Start").isEnabled()
        assert not button(w, "Preview").isEnabled()
        assert w.log.isEnabled()
    finally:
        w.close()
        wait(lambda: not w.isVisible())


def test_s13_invalid_ticket_and_declined_confirmation_never_send(window):
    w = window
    field(w, "Shares").setText("1.5")
    button(w, "Preview").click()
    wait(lambda: "whole number" in w.error.text())
    w.send = Mock(wraps=w.send)
    QMessageBox.question.return_value = QMessageBox.No
    button(w, "Start").click()
    QMessageBox.question.assert_called_once()
    assert not any(c.args[0] == "start" for c in w.send.call_args_list)
    assert not w.data["orders"]


def test_r16_worker_survives_unexpected_command_and_cycle(window, monkeypatch):
    w = window

    def bad(*args):
        raise RuntimeError("PRIVATE")

    monkeypatch.setattr(FakeBroker, "preview", bad)
    button(w, "Preview").click()
    wait(lambda: w.error.text() or not w.thread.isRunning())
    assert w.thread.isRunning() and "RuntimeError" in w.error.text()
    assert "PRIVATE" not in str(w.data)
    monkeypatch.setattr(FakeBroker, "advance", bad)
    wait(lambda: w.data["failed"] or not w.thread.isRunning())
    assert w.thread.isRunning()


def seed_orders(path, n=1, held=False):
    state = path / "state"
    state.mkdir()
    db = Store(state / "grid.db")
    now = datetime(2026, 12, 21, 15, tzinfo=UTC)
    if held:
        gid = db.save_grid(Grid("KO", D(10), D("12.10"), 2, 3, D(63), D(9), False))
        db.save(Order("grid", "KO", "BUY", 3, D(10), gid, 0, "FILLED", 3, created=now))
    for i in range(n):
        db.save(
            Order(
                str(i),
                "AAPL",
                "BUY",
                i + 1,
                D(50),
                status="FAILED" if i else "SUBMITTED",
                created=now,
            )
        )
    db.close()


@pytest.fixture
def sandbox(app, tmp_path, monkeypatch):
    from gridapp import broker

    now = datetime(2026, 12, 21, 15, tzinfo=UTC)
    b = FakeBroker(lambda: now)
    b.set_price("AAPL", D(100))
    connect = Mock(return_value=b)
    monkeypatch.setattr(broker, "Broker", connect)
    monkeypatch.setattr(QMessageBox, "question", Mock(return_value=QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: QMessageBox.Yes)
    windows = []

    def create():
        w = Window(demo=False, root=tmp_path)
        windows.append(w)
        w.show()
        return w

    yield create, connect, b
    for w in windows:
        w.close()
        if w.close_timer.isActive():
            w.close_timer.timeout.emit()
        wait(lambda: not w.thread.isRunning() and not w.isVisible())


def test_r17_reconnect_keeps_saved_orders_and_unknown_market(sandbox, tmp_path, monkeypatch):
    create, connect, b = sandbox
    seed_orders(tmp_path)
    connect.side_effect = [Unclear("Unavailable"), b]
    monkeypatch.setattr(worker, "RETRY_SECONDS", 0.3, raising=False)
    w = create()
    wait(lambda: w.data)
    assert w.orders.rowCount() == 1 and "unknown" in w.market.text().lower()
    assert connect.call_count == 1 and w.thread.isRunning()
    wait(lambda: connect.call_count == 2 and "Connected" in w.connection.text())
    assert w.orders.rowCount() == 1


def test_r18_stop_then_due_cycle_then_commands_latest_chart(window, monkeypatch):
    w = window
    events = []
    entered, release = Event(), Event()

    def bars(self, symbol, period):
        events.append(symbol)
        if symbol == "BUSY":
            entered.set()
            release.wait(2)
        return []

    def record_stop(self, *args, **kwargs):
        events.append("stop")

    def record_cycle(self):
        events.append("cycle")

    monkeypatch.setattr(FakeBroker, "bars", bars)
    monkeypatch.setattr(worker.Engine, "stop", record_stop)
    monkeypatch.setattr(worker.Engine, "cycle", record_cycle)
    w.send("chart", "BUSY", "D")
    wait(entered.is_set)
    events.clear()
    w.send("chart", "OLD", "D")
    w.send("chart", "NEW", "D")
    button(w, "Stop all").click()
    time.sleep(0.15)
    release.set()
    wait(lambda: "NEW" in events and "cycle" in events and "stop" in events)
    assert events[:3] == ["stop", "cycle", "NEW"] and "OLD" not in events


def test_due_cycle_runs_before_queued_commands(app):
    t = worker.Worker(True, None)
    t.request("preview", "KO")
    assert t._next(0, False)[0] == "cycle"
    assert t._next(float("inf"), False)[0] == "preview"


def test_s7_stop_drops_queued_orders_only(app):
    t = worker.Worker(True, None)
    for name in ("start", "manual", "sell", "add"):
        t.request(name)
    t.request("stop")
    assert [t._next(float("inf"), False)[0] for _ in range(2)] == ["stop", "add"]
    assert not t.commands


def test_s7_flag_stays_until_every_stop_is_answered(window):
    w = window
    w.thread.request("stop")
    w.thread.request("stop_all")
    w._update({**w.data, "stopped": 1})
    assert w.thread.stop_flag.is_set()
    wait(lambda: w.thread.pending_stops <= 0)


def test_r19_s11_quit_while_busy_drains_and_saves_stop(window, monkeypatch):
    w = window
    entered, release = Event(), Event()
    seen = []

    def busy(self, *args):
        entered.set()
        release.wait(2)
        return []

    save = Store.request_cancel

    def record(self, *args):
        save(self, *args)
        seen.extend(self.pending())

    field(w, "Limit price").setText("50")
    button(w, "Preview").click()
    wait(lambda: button(w, "Place").isEnabled())
    button(w, "Place").click()
    wait(lambda: w.live)
    key = w.live[0].id
    monkeypatch.setattr(Store, "request_cancel", record)
    monkeypatch.setattr(FakeBroker, "bars", busy)
    cancel = Mock()
    monkeypatch.setattr(FakeBroker, "cancel", cancel)
    w.send("chart", "BUSY", "D")
    wait(entered.is_set)
    w.close()
    assert w.close_timer.isActive()
    w.close_timer.timeout.emit()
    release.set()
    wait(lambda: not w.thread.isRunning())
    assert key in seen
    cancel.assert_called_with(key)


def test_r19_s11_dead_worker_warns_to_check_webull(window):
    w = window
    w.thread.requestInterruption()
    w.thread.request("quit")
    wait(lambda: not w.thread.isRunning())
    assert "Webull app" in w.error.text() and "open" in w.error.text()


def test_r20_s14_dismiss_after_price_hiccup(window, monkeypatch):
    w = window
    monkeypatch.setattr(FakeBroker, "place", Mock(side_effect=worker.Refused("Order refused.")))
    button(w, "Start").click()
    wait(lambda: "refused" in w.error.text())
    w.send("error", "Chart unavailable")
    wait(lambda: any("Chart unavailable" in msg for _, msg in w.data["logs"]))
    assert "refused" in w.error.text()
    button(w, "Dismiss").click()
    wait(lambda: not w.error.text())


def test_r21_s16_grid_locked_matches_settings_while_browsing(window):
    w = window
    button(w, "Start").click()
    wait(lambda: w.state.text().endswith("Running"))
    w.watch.selectRow(1)
    assert "AAPL" in w.grid_title.text()
    assert all(not field(w, k).isEnabled() for k, _ in w.settings)
    assert not w.sell_floor.isEnabled() and not button(w, "Start").isEnabled()
    assert field(w, "Lower price").text() == "96"
    button(w, "Stop").click()
    wait(lambda: field(w, "Lower price").isEnabled())


@pytest.mark.parametrize("held", [False, True])
def test_r21_s16_restart_state(sandbox, tmp_path, held):
    create, _, _ = sandbox
    seed_orders(tmp_path, 0 if held else 1, held)
    w = create()
    wait(lambda: w.data)
    assert ("holds 3 shares" if held else "orders still open") in w.state.text()
    if held:
        assert "Start to resume or Sell grid shares" in w.state.text()


def test_r22_s8_sell_confirms_bound_and_manual_buy_cancellation(window):
    w = window
    w.sell_floor.setChecked(True)
    button(w, "Start").click()
    wait(lambda: w.live)
    assert "manual buys" in QMessageBox.question.call_args.args[2]
    w.send = Mock()
    maximum = sum(w.data["held"]) + sum(o.remaining for o in w.live if o.side == "BUY")
    button(w, "Sell grid shares").click()
    text = QMessageBox.question.call_args.args[2]
    assert "manual buys" in text and str(maximum) in text
    w.send.assert_called_once_with("sell", w.data["grid_id"], maximum)


def test_r23_every_confirmation_has_immediate_stop_all(window, monkeypatch):
    w = window
    w.send = Mock()

    def stop(box):
        button(box, "Stop all").click()
        return QMessageBox.Rejected

    monkeypatch.setattr(QMessageBox, "exec", stop)
    assert not w._confirm("Place order?")
    w.send.assert_called_once_with("stop_all")


def test_r24_blank_sandbox_prices_and_budget(sandbox):
    create, _, _ = sandbox
    w = create()
    wait(lambda: w.data)
    for name in ["Lower price", "Upper price", "Floor price", "Limit price", "Budget (USD)"]:
        assert field(w, name).text() == ""


def test_r25_history_dated_newest_300_all_live(sandbox, tmp_path):
    create, _, _ = sandbox
    seed_orders(tmp_path, 303)
    w = create()
    wait(lambda: w.data)
    assert w.history.rowCount() == 300 and w.orders.rowCount() == 1
    assert w.history.item(0, 2).text() == "303" and w.history.item(299, 2).text() == "4"
    assert "2026-12-21" in w.history.item(0, 8).text()
    assert w.live[0].id == "0"


def test_r16_s9_worker_recovers_if_history_read_fails_once(window, monkeypatch):
    original = Store.orders
    fail = Event()

    def orders(self, *args, **kwargs):
        if kwargs.get("history") and not fail.is_set():
            fail.set()
            raise RuntimeError("PRIVATE")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, "orders", orders)
    window.send("error", "Check next update")
    wait(fail.is_set)
    wait(
        lambda: (
            not window.thread.isRunning()
            or any("RuntimeError" in m for _, m in window.data["logs"])
        )
    )
    assert window.thread.isRunning()
    assert "PRIVATE" not in str(window.data)


def test_r16_s11_cancel_exception_does_not_strand_stop(window, monkeypatch):
    w = window
    original = FakeBroker.cancel
    keys = []

    def cancel(self, key):
        keys.append(key)
        if len(keys) == 1:
            raise RuntimeError("PRIVATE")
        original(self, key)

    monkeypatch.setattr(FakeBroker, "cancel", cancel)
    button(w, "Start").click()
    wait(lambda: len(w.live) > 1)
    button(w, "Stop all").click()
    wait(lambda: not w.live)
    assert not w.thread.stop_flag.is_set()
    assert any("RuntimeError" in m for _, m in w.data["logs"])
    assert "PRIVATE" not in str(w.data)


def test_r21_s16_running_settings_restored_after_pending_start(window):
    w = window
    button(w, "Start").click()
    field(w, "Lower price").setText("1")
    wait(lambda: w.data["state"] == "Running")
    assert field(w, "Lower price").text() == "96"


def test_r22_s8_sale_growth_asks_again_before_selling(window):
    w = window
    button(w, "Start").click()
    wait(lambda: w.live)
    QMessageBox.question.reset_mock()
    QMessageBox.question.return_value = QMessageBox.No
    w.send("sell", w.data["grid_id"], 0)
    wait(lambda: QMessageBox.question.called or "confirm again" in w.error.text())
    assert QMessageBox.question.called
    assert "shares in total" in QMessageBox.question.call_args.args[2]
    assert w.data["state"] == "Running"

def test_n1_window_waits_for_saved_stop(window,monkeypatch):
    w=window
    original=Store.request_cancel
    broken=Event()
    broken.set()
    attempts=[]
    def persist(db,keys,now):
        if broken.is_set():
            db.db.execute("""CREATE TEMP TRIGGER IF NOT EXISTS fail_second BEFORE INSERT ON cancellations
              WHEN (SELECT count(*) FROM cancellations)=1 BEGIN SELECT RAISE(ABORT,'full'); END""")
        else:
            db.db.execute("DROP TRIGGER IF EXISTS fail_second")
        try:
            original(db,keys,now)
        finally:
            attempts.append(db.pending())
    monkeypatch.setattr(Store,"request_cancel",persist)
    button(w,"Start").click()
    wait(lambda:len(w.live)>=2)
    button(w,"Stop all").click()
    try:
        wait(lambda:attempts and w.error.text())
        assert not attempts[0] and w.thread.stop_flag.is_set()
        assert w.state.text().endswith("Stopping")
    finally:
        broken.clear()
    wait(lambda:not w.thread.stop_flag.is_set() and not w.live)
    assert any(attempts)


def test_n9_queued_dismiss_cannot_erase_new_refusal(window,monkeypatch):
    w=window
    entered,release=Event(),Event()
    def refuse(self,o):
        entered.set()
        release.wait(2)
        raise worker.Refused("Broker refused")
    monkeypatch.setattr(FakeBroker,"place",refuse)
    updates=[]
    w.thread.updated.connect(lambda data:updates.append(data["error"]))
    button(w,"Start").click()
    w.send("error","Previous chart error")
    try:
        wait(entered.is_set)
        assert w.error.text()=="Previous chart error"
        updates.clear()
        button(w,"Dismiss").click()
    finally:
        release.set()
    wait(lambda:len(updates)>=2)
    assert all("refused" in text for text in updates)
    assert "refused" in w.error.text()


def test_n1_stop_survives_unwritable_log(window,monkeypatch):
    import sqlite3
    w=window
    button(w,"Start").click()
    wait(lambda:len(w.live)>=2)
    with monkeypatch.context() as patch:
        patch.setattr(Store,"log",Mock(side_effect=sqlite3.OperationalError("PRIVATE")))
        button(w,"Stop all").click()
        wait(lambda:w.error.text() or not w.thread.isRunning())
        assert w.thread.isRunning() and w.thread.stop_flag.is_set()
        assert "PRIVATE" not in w.error.text()
    wait(lambda:not w.live and not w.thread.stop_flag.is_set())


def test_n1_saved_stop_refreshes_despite_cancel_errors(window,monkeypatch):
    w=window
    button(w,"Start").click()
    wait(lambda:len(w.live)>=2)
    cancel=FakeBroker.cancel
    def broken(b,key):
        cancel(b,key)
        raise RuntimeError()
    with monkeypatch.context() as patch:
        patch.setattr(FakeBroker,"cancel",broken)
        button(w,"Stop all").click()
        wait(lambda:not w.live and not w.thread.stop_flag.is_set(),seconds=1.5)


def test_s11_close_anyway_ends_worker_that_cannot_save(window, monkeypatch):
    w = window
    monkeypatch.setattr(Store, "log", Mock(side_effect=sqlite3.OperationalError("disk full")))
    w.close()
    wait(lambda: "Could not complete" in w.error.text())
    w.close_timer.timeout.emit()
    wait(lambda: not w.thread.isRunning() and not w.isVisible())


def test_r6_dismiss_is_not_offered_for_an_unnumbered_local_message(window):
    w = window
    w.dismiss.show()
    w._problem("Enter a whole number for shares.")
    assert w.error.text() and w.dismiss.isHidden()
    w.send("error", "From the worker")
    wait(lambda: "worker" in w.error.text() and not w.dismiss.isHidden())


def test_fund_without_pe_shows_a_dash():
    from gridapp.ui.window import statistic_text

    assert statistic_text("pe_ratio", D(0)) == "—"
    assert statistic_text("pe_ratio", D("37.62")) == "37.62"
