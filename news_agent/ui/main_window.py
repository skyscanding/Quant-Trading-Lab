"""Main window (W4-J2/J3/J4) — renders ApiState snapshots, nothing else.

The window owns no engine, no store, no network: it displays the immutable
snapshot handed to :meth:`apply_snapshot` and forwards every button press to
the callbacks injected by :mod:`.app`. All callbacks receive plain data.
"""
from __future__ import annotations

import logging
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QTableWidget, QTableWidgetItem,
                               QTabWidget, QTextEdit, QVBoxLayout, QWidget)

from ..contracts.schemas import ApiState

log = logging.getLogger("news_agent.ui.window")

_BADGE = ("padding: 2px 10px; border-radius: 9px; font-size: 12px; "
          "background: {bg}; color: {fg};")
_PRESET_COLORS = {"conservative": ("#F1EFE8", "#444441"),
                  "normal": ("#FAEEDA", "#633806"),
                  "aggressive": ("#FAECE7", "#712B13")}


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectRows)
    t.verticalHeader().setVisible(False)
    return t


def _fill(table: QTableWidget, rows: list[list[str]]) -> None:
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            table.setItem(r, c, QTableWidgetItem(str(value)))


class MainWindow(QWidget):
    def __init__(self, callbacks: dict[str, Callable]) -> None:
        super().__init__()
        self._cb = callbacks
        self.setWindowTitle("News_agent — alerts only, never trades")
        self.resize(1080, 720)
        root = QVBoxLayout(self)

        # --- header ----------------------------------------------------------
        header = QHBoxLayout()
        title = QLabel("News_agent monitor")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.session_badge = QLabel("session: –")
        self.preset_badge = QLabel("preset: –")
        self.running_badge = QLabel("stopped")
        for b in (self.session_badge, self.preset_badge, self.running_badge):
            b.setStyleSheet(_BADGE.format(bg="#E6F1FB", fg="#0C447C"))
        self.pause_btn = QPushButton("Pause monitor")
        self.pause_btn.clicked.connect(lambda: self._cb["toggle_run"]())
        self.kill_btn = QPushButton("Kill switch")
        self.kill_btn.setObjectName("killSwitch")
        self.kill_btn.setStyleSheet("color: #A32D2D; font-weight: 600;")
        self.kill_btn.clicked.connect(self._confirm_kill)
        header.addWidget(title)
        header.addStretch(1)
        for w in (self.session_badge, self.preset_badge, self.running_badge,
                  self.pause_btn, self.kill_btn):
            header.addWidget(w)
        root.addLayout(header)

        # --- tabs ------------------------------------------------------------
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)
        self.tabs.addTab(self._opportunities_tab(), "Opportunities")
        self.tabs.addTab(self._watchlist_tab(), "Watchlist")
        self.tabs.addTab(self._macro_tab(), "Macro")
        self.tabs.addTab(self._sources_tab(), "Sources")
        self.tabs.addTab(self._models_tab(), "Models")
        self.tabs.addTab(self._autonomy_tab(), "Autonomy")
        self.tabs.addTab(self._backtest_tab(), "Backtest")
        self.tabs.addTab(self._status_tab(), "Status")

    # --- tab builders --------------------------------------------------------
    def _opportunities_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        note = QLabel("Vetoed candidates keep their reason codes — nothing "
                      "is silently discarded. Alerts only; you place trades.")
        note.setStyleSheet("color: #5F5E5A; font-size: 12px;")
        self.opp_table = _table(["symbol", "dir", "entry", "stop", "target",
                                 "score", "firewall", "option hint", "thesis"])
        lay.addWidget(note)
        lay.addWidget(self.opp_table)
        return w

    def _watchlist_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        controls = QHBoxLayout()
        self.watch_input = QLineEdit()
        self.watch_input.setPlaceholderText("Add symbol (e.g. NVDA or EURUSD)")
        add_btn = QPushButton("Add to watchlist")
        add_btn.clicked.connect(
            lambda: self._cb["add_symbol"](self.watch_input.text()))
        hist_btn = QPushButton("History for selected")
        hist_btn.clicked.connect(self._show_watch_history)
        controls.addWidget(self.watch_input)
        controls.addWidget(add_btn)
        controls.addWidget(hist_btn)
        self.watch_table = _table(["symbol", "state", "since"])
        lay.addLayout(controls)
        lay.addWidget(self.watch_table)
        return w

    def _macro_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.macro_table = _table(["when (UTC)", "country", "event",
                                   "importance", "consensus", "actual", "kind"])
        lay.addWidget(self.macro_table)
        return w

    def _sources_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        controls = QHBoxLayout()
        self.src_vendor = QLineEdit()
        self.src_vendor.setPlaceholderText("vendor name")
        self.src_url = QLineEdit()
        self.src_url.setPlaceholderText("https://site/feed.xml")
        self.src_section = QComboBox()
        self.src_section.addItems(["Business", "Technology", "World",
                                   "Markets", "Macro", "FX"])
        self.src_mode = QComboBox()
        self.src_mode.addItems(["native", "gnews", "scrape"])
        add_src_btn = QPushButton("Add source")
        add_src_btn.clicked.connect(
            lambda: self._cb["add_source"](
                self.src_vendor.text(), self.src_url.text(),
                self.src_section.currentText(), self.src_mode.currentText()))
        for widget in (self.src_vendor, self.src_url, self.src_section,
                       self.src_mode, add_src_btn):
            controls.addWidget(widget)
        self.sources_table = _table(["kind", "section", "mode", "vendor",
                                     "url", "enabled"])
        lay.addLayout(controls)
        lay.addWidget(self.sources_table)
        return w

    def _models_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.models_table = _table(["role", "model", "provider", "fallbacks",
                                    "key env", "ready"])
        controls = QHBoxLayout()
        test_btn = QPushButton("Test selected role")
        test_btn.clicked.connect(self._test_selected_role)
        controls.addWidget(test_btn)
        controls.addStretch(1)
        self.key_env = QComboBox()
        self.key_env.addItems(["DEEPSEEK_API_KEY", "OPENAI_API_KEY",
                               "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
                               "FINNHUB_API_KEY", "FMP_API_KEY",
                               "ALPACA_API_KEY", "ALPACA_SECRET_KEY"])
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.Password)
        self.key_input.setPlaceholderText("paste API key (stored in .env)")
        save_key_btn = QPushButton("Save key")
        save_key_btn.clicked.connect(self._save_key)
        controls.addWidget(self.key_env)
        controls.addWidget(self.key_input)
        controls.addWidget(save_key_btn)
        cost_label = QLabel("LLM cost ledger")
        cost_label.setStyleSheet("font-weight: 600; margin-top: 8px;")
        self.cost_table = _table(["role", "model", "calls", "tokens",
                                  "cost $", "ok"])
        self.cost_total = QLabel("total: $0.0000")
        lay.addWidget(self.models_table)
        lay.addLayout(controls)
        lay.addWidget(cost_label)
        lay.addWidget(self.cost_table)
        lay.addWidget(self.cost_total)
        return w

    def _autonomy_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        controls = QHBoxLayout()
        self.autonomy_label = QLabel("Aggressiveness: –")
        self.autonomy_label.setStyleSheet("font-weight: 600;")
        force_btn = QPushButton("Force conservative")
        force_btn.clicked.connect(lambda: self._cb["force_conservative"]())
        controls.addWidget(self.autonomy_label)
        controls.addStretch(1)
        controls.addWidget(force_btn)
        note = QLabel("Every directive is guard-validated and audited. "
                      "Promotion needs 3 consecutive passing backtests; "
                      "demotion is immediate. Kill switch (top right) stops "
                      "the monitor and clears scheduled tasks.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #5F5E5A; font-size: 12px;")
        self.directives_table = _table(["id", "reason", "preset", "focus",
                                        "scheduled task"])
        lay.addLayout(controls)
        lay.addWidget(note)
        lay.addWidget(self.directives_table)
        return w

    def _backtest_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        controls = QHBoxLayout()
        run_btn = QPushButton("Run backtest now")
        run_btn.clicked.connect(lambda: self._cb["run_backtest"]())
        self.backtest_status = QLabel("")
        controls.addWidget(run_btn)
        controls.addWidget(self.backtest_status)
        controls.addStretch(1)
        self.backtest_table = _table(["period", "closed", "open", "no data",
                                      "hit %", "avg RR", "max DD"])
        lay.addLayout(controls)
        lay.addWidget(self.backtest_table)
        return w

    def _status_tab(self) -> QWidget:
        w = QWidget()
        lay = QGridLayout(w)
        self.status_table = _table(["key", "value"])
        alerts_label = QLabel("Recent alerts")
        alerts_label.setStyleSheet("font-weight: 600;")
        self.alerts_log = QTextEdit()
        self.alerts_log.setReadOnly(True)
        lay.addWidget(self.status_table, 0, 0)
        lay.addWidget(alerts_label, 1, 0)
        lay.addWidget(self.alerts_log, 2, 0)
        return w

    # --- snapshot rendering --------------------------------------------------
    def apply_snapshot(self, snap: ApiState, *, extras: dict | None = None) -> None:
        extras = extras or {}
        self.session_badge.setText(f"session: {snap.session}")
        preset = str(snap.monitor_status.get("preset") or
                     extras.get("preset") or "–")
        bg, fg = _PRESET_COLORS.get(preset, ("#E6F1FB", "#0C447C"))
        self.preset_badge.setText(f"preset: {preset}")
        self.preset_badge.setStyleSheet(_BADGE.format(bg=bg, fg=fg))
        running = bool(extras.get("running"))
        self.running_badge.setText("running" if running else "stopped")
        self.running_badge.setStyleSheet(_BADGE.format(
            bg="#E1F5EE" if running else "#FCEBEB",
            fg="#085041" if running else "#791F1F"))
        self.pause_btn.setText("Pause monitor" if running else "Resume monitor")

        _fill(self.opp_table, [[
            o.get("symbol"), o.get("direction"),
            f"{o.get('entry_ref', 0):.4g}", f"{o.get('stop', 0):.4g}",
            f"{o.get('target', 0):.4g}", f"{o.get('score', 0):.2f}",
            o.get("firewall"),
            (f"{h.get('class')} {h.get('expiry_bucket')} {h.get('moneyness')}"
             if (h := o.get("option_hint")) else "–"),
            o.get("thesis", "")] for o in snap.opportunities])
        _fill(self.watch_table, [[w_.get("symbol"), w_.get("state"),
                                  str(w_.get("at", ""))[:16]]
                                 for w_ in snap.watchlist])
        _fill(self.macro_table, [[
            str(e.get("when", ""))[:16], e.get("country"), e.get("event"),
            e.get("importance"), e.get("consensus"), e.get("actual"),
            e.get("kind")] for e in snap.macro])
        _fill(self.status_table,
              [[k, str(v)] for k, v in sorted(snap.monitor_status.items())])

    def apply_models(self, rows: list[dict], cost_rows: list[dict],
                     cost_total: float) -> None:
        _fill(self.models_table, [[
            r["role"], r["model"], r["provider"], r["fallbacks"] or "–",
            r["key_env"], "yes" if r["available"] else "NO KEY"]
            for r in rows])
        _fill(self.cost_table, [[
            c.get("role") or "–", c.get("model") or "–", c.get("calls", 0),
            c.get("tokens") or 0, f"{c.get('cost') or 0:.4f}",
            c.get("ok", 0)] for c in cost_rows])
        self.cost_total.setText(f"total: ${cost_total:.4f}")

    def apply_sources(self, feeds: list) -> None:
        _fill(self.sources_table, [[
            f.kind, f.section, f.mode, f.vendor, f.url,
            "yes" if f.enabled else "no"] for f in feeds])

    def apply_directives(self, rows: list) -> None:
        _fill(self.directives_table, [[
            d.id, d.reason,
            d.aggressiveness_preset or "–",
            ", ".join((*d.focus_sections, *d.focus_tickers)) or "–",
            (f"{d.schedule_task.get('name')} @{d.schedule_task.get('when')} ET"
             if d.schedule_task else "–")] for d in rows])
        current = rows[0].aggressiveness_preset if rows else None
        if current:
            self.autonomy_label.setText(f"Aggressiveness: {current} "
                                        "(latest directive)")

    def apply_backtests(self, reports: list) -> None:
        _fill(self.backtest_table, [[
            r.period, r.n_ideas, r.n_open, r.n_no_data,
            f"{r.hit_rate:.0%}", f"{r.avg_rr:.2f}", f"{r.max_dd:.1%}"]
            for r in reports])

    def append_alert(self, text: str) -> None:
        self.alerts_log.append(text)

    def show_message(self, title: str, text: str) -> None:
        QMessageBox.information(self, title, text)

    # --- button handlers -----------------------------------------------------
    def _confirm_kill(self) -> None:
        answer = QMessageBox.question(
            self, "Kill switch",
            "Stop the monitor and clear all scheduled tasks?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            self._cb["kill_switch"]()

    def _show_watch_history(self) -> None:
        row = self.watch_table.currentRow()
        if row < 0:
            self.show_message("Watchlist", "Select a symbol first.")
            return
        symbol = self.watch_table.item(row, 0).text()
        history = self._cb["watch_history"](symbol)
        dialog = QDialog(self)
        dialog.setWindowTitle(f"{symbol} lifecycle")
        lay = QVBoxLayout(dialog)
        table = _table(["state", "reason", "at"])
        _fill(table, [[h["state"], h["reason"], str(h["at"])[:19]]
                      for h in history])
        lay.addWidget(table)
        dialog.resize(560, 320)
        dialog.exec()

    def _test_selected_role(self) -> None:
        row = self.models_table.currentRow()
        if row < 0:
            self.show_message("Models", "Select a role row first.")
            return
        self._cb["test_role"](self.models_table.item(row, 0).text())

    def _save_key(self) -> None:
        value = self.key_input.text().strip()
        if not value:
            self.show_message("Models", "Paste a key first.")
            return
        self._cb["save_key"](self.key_env.currentText(), value)
        self.key_input.clear()
