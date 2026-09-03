"""Main window (W4-J2/J3/J4, restyled to a dense trading-terminal shell) —
renders ApiState snapshots, nothing else.

The window owns no engine, no store, no network: it displays the immutable
snapshot handed to :meth:`apply_snapshot` and forwards every button press to
the callbacks injected by :mod:`.app`. All callbacks receive plain data.

Layout: a dark left navigation rail (replacing the old top tab bar) selects
between a dominant "Workspace" view (watchlist + candlestick chart + quote
panel + read-only opportunity/alert detail — no order entry anywhere) and
the other dense management panels (Sources, Models, Autonomy, Backtest,
Status, plus full Opportunities/Watchlist/Macro tables).
"""
from __future__ import annotations

import logging
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QSplitter, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QTextEdit,
                               QVBoxLayout, QWidget)

from ..contracts.schemas import ApiState
from .chart import PriceVolumeChart
from .theme import COLORS, MONO_FAMILY, stylesheet

log = logging.getLogger("news_agent.ui.window")

_BADGE = ("padding: 1px 8px; border-radius: 2px; font-size: 11px; "
          "font-weight: 600; background: {bg}; color: {fg};")
_PRESET_COLORS = {"conservative": ("#EEF0F3", "#5A6270"),
                  "normal": ("#E7EEFD", "#1B4FC4"),
                  "aggressive": ("#FCEBEB", "#B32323")}
_RUNNING_COLORS = {True: ("#E3F6EE", "#0E9F6E"), False: ("#FCEBEB", "#E02424")}

_NAV_ITEMS = ("Workspace", "Opportunities", "Watchlist", "Macro", "Sources",
              "Models", "Autonomy", "Backtest", "Status")

_LOOKBACK_DAYS = 150


# --- small builders ------------------------------------------------------------
def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.horizontalHeader().setHighlightSections(False)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(21)
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectRows)
    t.setSelectionMode(QTableWidget.SingleSelection)
    t.setAlternatingRowColors(False)
    t.setShowGrid(False)
    return t


def _cell(value: str, numeric: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(str(value))
    if numeric:
        item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        item.setFont(QFont(MONO_FAMILY, 9))
    return item


def _fill(table: QTableWidget, rows: list[list], numeric_cols: tuple = ()) -> None:
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            table.setItem(r, c, _cell(value, numeric=c in numeric_cols))


def _hline() -> QFrame:
    f = QFrame()
    f.setProperty("role", "hline")
    f.setFixedHeight(1)
    return f


def _panel_title(text: str) -> QLabel:
    lbl = QLabel(text.upper())
    lbl.setProperty("role", "panelTitle")
    return lbl


def _note(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("role", "note")
    lbl.setWordWrap(True)
    return lbl


def _kv_value_label() -> QLabel:
    lbl = QLabel("–")
    lbl.setProperty("role", "kv-value")
    lbl.setWordWrap(True)
    return lbl


def _page(title: str) -> tuple[QWidget, QVBoxLayout]:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(_panel_title(title))
    body = QVBoxLayout()
    body.setContentsMargins(8, 6, 8, 8)
    body.setSpacing(6)
    lay.addLayout(body)
    return w, body


class MainWindow(QWidget):
    def __init__(self, callbacks: dict[str, Callable]) -> None:
        super().__init__()
        self._cb = callbacks
        self._snapshot: ApiState | None = None
        self._selected_symbol: str | None = None
        self.setWindowTitle("News_agent — alerts only, never trades")
        self.setStyleSheet(stylesheet())
        self.resize(1440, 900)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_topbar())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_nav_rail())
        body.addWidget(self._build_stack(), 1)
        root.addLayout(body)

    # --- chrome ------------------------------------------------------------
    def _build_topbar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("topBar")
        bar.setFixedHeight(34)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(8)

        title = QLabel("NEWS_AGENT")
        title.setObjectName("appTitle")
        self.session_badge = QLabel("session: –")
        self.preset_badge = QLabel("preset: –")
        self.running_badge = QLabel("stopped")
        self.errors_badge = QLabel("")           # D19: shown only when a read fails
        self.errors_badge.setVisible(False)
        for b in (self.session_badge, self.preset_badge, self.running_badge):
            b.setStyleSheet(_BADGE.format(bg=COLORS["header_bg"],
                                          fg=COLORS["text_secondary"]))
        self.pause_btn = QPushButton("Pause monitor")
        self.pause_btn.clicked.connect(lambda: self._cb["toggle_run"]())
        self.kill_btn = QPushButton("Kill switch")
        self.kill_btn.setObjectName("killSwitch")
        self.kill_btn.clicked.connect(self._confirm_kill)

        lay.addWidget(title)
        lay.addSpacing(12)
        for w in (self.session_badge, self.preset_badge, self.running_badge,
                  self.errors_badge):
            lay.addWidget(w)
        lay.addStretch(1)
        lay.addWidget(self.pause_btn)
        lay.addWidget(self.kill_btn)
        return bar

    def _build_nav_rail(self) -> QWidget:
        self.nav_list = QListWidget()
        self.nav_list.setObjectName("navRail")
        self.nav_list.setFixedWidth(132)
        self.nav_list.setFocusPolicy(Qt.NoFocus)
        for name in _NAV_ITEMS:
            QListWidgetItem(name, self.nav_list)
        self.nav_list.currentRowChanged.connect(self._on_nav_changed)
        return self.nav_list

    def _build_stack(self) -> QWidget:
        self.stack = QStackedWidget()
        self.stack.addWidget(self._workspace_page())
        self.stack.addWidget(self._opportunities_page())
        self.stack.addWidget(self._watchlist_page())
        self.stack.addWidget(self._macro_page())
        self.stack.addWidget(self._sources_page())
        self.stack.addWidget(self._models_page())
        self.stack.addWidget(self._autonomy_page())
        self.stack.addWidget(self._backtest_page())
        self.stack.addWidget(self._status_page())
        self.nav_list.setCurrentRow(0)
        return self.stack

    def _on_nav_changed(self, row: int) -> None:
        if row >= 0:
            self.stack.setCurrentIndex(row)

    # --- Workspace: watchlist + chart + quote + alert detail --------------
    def _workspace_page(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(1)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._ws_watchlist_panel())
        splitter.addWidget(self._ws_chart_panel())
        splitter.addWidget(self._ws_right_panel())
        splitter.setSizes([230, 780, 300])
        outer.addWidget(splitter)
        return w

    def _ws_watchlist_panel(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(_panel_title("Watchlist"))
        self.ws_watch_table = _table(["symbol", "state"])
        self.ws_watch_table.itemSelectionChanged.connect(self._on_ws_watch_selected)
        lay.addWidget(self.ws_watch_table)
        return w

    def _ws_chart_panel(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(_panel_title("Chart"))

        header = QHBoxLayout()
        header.setContentsMargins(8, 4, 8, 4)
        self.chart_symbol_label = QLabel("Select a symbol")
        self.chart_symbol_label.setStyleSheet(
            f"font-size: 13px; font-weight: 600; color: {COLORS['text_primary']};")
        self.chart_price_label = QLabel("")
        self.chart_price_label.setStyleSheet(
            f"font-family: '{MONO_FAMILY}'; font-size: 13px; font-weight: 600;")
        header.addWidget(self.chart_symbol_label)
        header.addSpacing(10)
        header.addWidget(self.chart_price_label)
        header.addStretch(1)
        lay.addLayout(header)
        lay.addWidget(_hline())

        self.chart = PriceVolumeChart()
        lay.addWidget(self.chart, 1)
        return w

    def _ws_right_panel(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        lay.addWidget(_panel_title("Quote"))
        quote_grid = QGridLayout()
        quote_grid.setContentsMargins(8, 6, 8, 8)
        quote_grid.setHorizontalSpacing(10)
        quote_grid.setVerticalSpacing(3)
        self._quote_labels: dict[str, QLabel] = {}
        quote_fields = [("last", "Last"), ("chg", "Chg"), ("chg_pct", "Chg %"),
                        ("open", "Open"), ("high", "High"), ("low", "Low"),
                        ("volume", "Volume"), ("asof", "As of")]
        for i, (key, caption) in enumerate(quote_fields):
            r, c = divmod(i, 2)
            key_lbl = QLabel(caption)
            key_lbl.setProperty("role", "kv-key")
            val_lbl = _kv_value_label()
            self._quote_labels[key] = val_lbl
            pair = QVBoxLayout()
            pair.setSpacing(0)
            pair.addWidget(key_lbl)
            pair.addWidget(val_lbl)
            quote_grid.addLayout(pair, r, c)
        quote_wrap = QWidget()
        quote_wrap.setLayout(quote_grid)
        lay.addWidget(quote_wrap)
        lay.addWidget(_hline())

        lay.addWidget(_panel_title("Opportunity / Alert Detail"))
        detail_lay = QVBoxLayout()
        detail_lay.setContentsMargins(8, 6, 8, 8)
        detail_lay.setSpacing(3)
        self._detail_labels: dict[str, QLabel] = {}
        detail_fields = [("symbol", "Symbol"), ("direction", "Direction"),
                         ("entry_ref", "Entry ref"), ("stop", "Stop"),
                         ("target", "Target"), ("score", "Score"),
                         ("firewall", "Firewall verdict"),
                         ("option_hint", "Option hint")]
        for key, caption in detail_fields:
            row = QHBoxLayout()
            row.setSpacing(6)
            key_lbl = QLabel(caption)
            key_lbl.setProperty("role", "kv-key")
            key_lbl.setFixedWidth(96)
            val_lbl = _kv_value_label()
            self._detail_labels[key] = val_lbl
            row.addWidget(key_lbl)
            row.addWidget(val_lbl, 1)
            detail_lay.addLayout(row)
        thesis_key = QLabel("Thesis")
        thesis_key.setProperty("role", "kv-key")
        self._detail_labels["thesis"] = _kv_value_label()
        detail_lay.addWidget(thesis_key)
        detail_lay.addWidget(self._detail_labels["thesis"])
        detail_lay.addStretch(1)
        detail_wrap = QWidget()
        detail_wrap.setLayout(detail_lay)
        lay.addWidget(detail_wrap, 1)
        return w

    # --- other pages ---------------------------------------------------------
    def _opportunities_page(self) -> QWidget:
        w, body = _page("Opportunities")
        body.addWidget(_note(
            "Vetoed candidates keep their reason codes — nothing is silently "
            "discarded. Alerts only; you place trades."))
        self.opp_table = _table(["symbol", "dir", "entry", "stop", "target",
                                 "score", "firewall", "levels", "when",
                                 "option hint", "thesis"])
        body.addWidget(self.opp_table)
        return w

    def _watchlist_page(self) -> QWidget:
        w, body = _page("Watchlist")
        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.watch_input = QLineEdit()
        self.watch_input.setPlaceholderText("Add symbol (e.g. NVDA or EURUSD)")
        add_btn = QPushButton("Add")
        add_btn.clicked.connect(
            lambda: self._cb["add_symbol"](self.watch_input.text()))
        hist_btn = QPushButton("History for selected")
        hist_btn.clicked.connect(self._show_watch_history)
        controls.addWidget(self.watch_input, 1)
        controls.addWidget(add_btn)
        controls.addWidget(hist_btn)
        self.watch_table = _table(["symbol", "state", "since"])
        body.addLayout(controls)
        body.addWidget(self.watch_table)
        return w

    def _macro_page(self) -> QWidget:
        w, body = _page("Macro")
        self.macro_table = _table(["when (UTC)", "country", "event",
                                   "importance", "consensus", "actual", "kind"])
        body.addWidget(self.macro_table)
        return w

    def _sources_page(self) -> QWidget:
        w, body = _page("Sources")
        controls = QHBoxLayout()
        controls.setSpacing(6)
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
        body.addLayout(controls)
        body.addWidget(self.sources_table)
        return w

    def _models_page(self) -> QWidget:
        w, body = _page("Models")
        self.models_table = _table(["role", "model", "provider", "fallbacks",
                                    "key env", "ready"])
        controls = QHBoxLayout()
        controls.setSpacing(6)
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
        body.addWidget(self.models_table)
        body.addLayout(controls)
        body.addWidget(_panel_title("LLM cost ledger"))
        self.cost_table = _table(["role", "model", "calls", "tokens",
                                  "cost $", "ok"])
        self.cost_total = QLabel("total: $0.0000")
        self.cost_total.setProperty("role", "note")
        body.addWidget(self.cost_table)
        body.addWidget(self.cost_total)
        return w

    def _autonomy_page(self) -> QWidget:
        w, body = _page("Autonomy")
        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.autonomy_label = QLabel("Aggressiveness: –")
        self.autonomy_label.setStyleSheet("font-weight: 600;")
        force_btn = QPushButton("Force conservative")
        force_btn.clicked.connect(lambda: self._cb["force_conservative"]())
        controls.addWidget(self.autonomy_label)
        controls.addStretch(1)
        controls.addWidget(force_btn)
        body.addLayout(controls)
        body.addWidget(_note(
            "Every directive is guard-validated and audited. Promotion "
            "needs 3 consecutive passing backtests; demotion is immediate. "
            "Kill switch (top toolbar) stops the monitor and clears "
            "scheduled tasks."))
        self.directives_table = _table(["id", "reason", "preset", "focus",
                                        "scheduled task"])
        body.addWidget(self.directives_table)
        return w

    def _backtest_page(self) -> QWidget:
        w, body = _page("Backtest")
        controls = QHBoxLayout()
        controls.setSpacing(6)
        run_btn = QPushButton("Run backtest now")
        run_btn.clicked.connect(lambda: self._cb["run_backtest"]())
        self.backtest_status = QLabel("")
        self.backtest_status.setProperty("role", "note")
        controls.addWidget(run_btn)
        controls.addWidget(self.backtest_status)
        controls.addStretch(1)
        self.backtest_table = _table(["period", "closed", "open", "no data",
                                      "hit %", "avg RR", "max DD"])
        body.addLayout(controls)
        body.addWidget(self.backtest_table)
        return w

    def _status_page(self) -> QWidget:
        w, body = _page("Status")
        self.status_table = _table(["key", "value"])
        self.status_table.setMaximumHeight(220)
        body.addWidget(self.status_table)
        body.addWidget(_panel_title("Recent alerts"))
        self.alerts_log = QTextEdit()
        self.alerts_log.setReadOnly(True)
        body.addWidget(self.alerts_log, 1)
        return w

    # --- snapshot rendering --------------------------------------------------
    def apply_snapshot(self, snap: ApiState, *, extras: dict | None = None) -> None:
        extras = extras or {}
        self._snapshot = snap
        self.session_badge.setText(f"session: {snap.session}")
        preset = str(snap.monitor_status.get("preset") or
                     extras.get("preset") or "–")
        bg, fg = _PRESET_COLORS.get(preset, (COLORS["header_bg"],
                                             COLORS["text_secondary"]))
        self.preset_badge.setText(f"preset: {preset}")
        self.preset_badge.setStyleSheet(_BADGE.format(bg=bg, fg=fg))
        running = bool(extras.get("running"))
        self.running_badge.setText("running" if running else "stopped")
        bg, fg = _RUNNING_COLORS[running]
        self.running_badge.setStyleSheet(_BADGE.format(bg=bg, fg=fg))
        self.pause_btn.setText("Pause monitor" if running else "Resume monitor")

        errs = getattr(snap, "section_errors", ())
        self.errors_badge.setVisible(bool(errs))
        if errs:                                 # D19: a broken read is not a quiet market
            self.errors_badge.setText("⚠ read errors: " + ", ".join(errs))
            self.errors_badge.setToolTip(
                "These panels failed to load from the store and may be showing "
                "stale or empty data — check logs, keys, and the database.")
            self.errors_badge.setStyleSheet(_BADGE.format(
                bg=COLORS["header_bg"], fg=COLORS.get("negative", "#E02424")))

        _fill(self.opp_table, [[
            o.get("symbol"), o.get("direction"),
            f"{o.get('entry_ref', 0):.4g}", f"{o.get('stop', 0):.4g}",
            f"{o.get('target', 0):.4g}", f"{o.get('score', 0):.2f}",
            o.get("firewall"),
            ("pct" if o.get("levels_source") == "fallback_pct"
             else o.get("levels_source") or "–"),          # D25: visible, not just stored
            str(o.get("created_at") or "–")[:16],          # D10: "when" column
            (f"{h.get('class')} {h.get('expiry_bucket')} {h.get('moneyness')}"
             if (h := o.get("option_hint")) else "–"),
            o.get("thesis", "")] for o in snap.opportunities],
            numeric_cols=(2, 3, 4, 5))

        watch_rows = [[w_.get("symbol"), w_.get("state"),
                      str(w_.get("at", ""))[:16]] for w_ in snap.watchlist]
        _fill(self.watch_table, watch_rows)
        _fill(self.ws_watch_table, [[r[0], r[1]] for r in watch_rows])

        _fill(self.macro_table, [[
            str(e.get("when", ""))[:16], e.get("country"), e.get("event"),
            e.get("importance"), e.get("consensus"), e.get("actual"),
            e.get("kind")] for e in snap.macro], numeric_cols=(4, 5))
        _fill(self.status_table,
              [[k, str(v)] for k, v in sorted(snap.monitor_status.items())])

        self._maybe_autoselect()
        self._refresh_detail_panel()

    def _maybe_autoselect(self) -> None:
        """First snapshot with watchlist rows and no selection yet: pick row 0
        so the workspace chart isn't empty on launch."""
        if self._selected_symbol is not None or self.ws_watch_table.rowCount() == 0:
            return
        self.ws_watch_table.selectRow(0)

    def _on_ws_watch_selected(self) -> None:
        row = self.ws_watch_table.currentRow()
        if row < 0:
            return
        symbol = self.ws_watch_table.item(row, 0).text()
        if symbol == self._selected_symbol:
            return
        self._selected_symbol = symbol
        self.chart_symbol_label.setText(symbol)
        self.chart_price_label.setText("loading…")
        self.chart.set_data(symbol, None)
        self._refresh_detail_panel()
        self._cb["get_bars"](symbol, _LOOKBACK_DAYS)

    def apply_chart(self, symbol: str, bars) -> None:
        """Delivered asynchronously by the get_bars callback. Dropped if the
        user has since selected a different symbol (stale-response guard)."""
        if symbol != self._selected_symbol:
            return
        self.chart.set_data(symbol, bars)
        if bars is None or bars.empty:
            self.chart_price_label.setText("")
            for lbl in self._quote_labels.values():
                lbl.setText("–")
            return
        last_row = bars.iloc[-1]
        last = float(last_row["close"])
        prior = float(bars.iloc[-2]["close"]) if len(bars) > 1 else last
        chg = last - prior
        chg_pct = (chg / prior * 100.0) if prior else 0.0
        color = COLORS["positive"] if chg >= 0 else COLORS["negative"]
        self.chart_price_label.setText(f"{last:,.2f}")
        self.chart_price_label.setStyleSheet(
            f"font-family: '{MONO_FAMILY}'; font-size: 13px; font-weight: 600; "
            f"color: {color};")
        self._quote_labels["last"].setText(f"{last:,.2f}")
        self._quote_labels["chg"].setText(f"{chg:+,.2f}")
        self._quote_labels["chg"].setStyleSheet(
            f"color: {color}; font-family: '{MONO_FAMILY}'; font-size: 12px; "
            "font-weight: 600;")
        self._quote_labels["chg_pct"].setText(f"{chg_pct:+.2f}%")
        self._quote_labels["chg_pct"].setStyleSheet(
            f"color: {color}; font-family: '{MONO_FAMILY}'; font-size: 12px; "
            "font-weight: 600;")
        self._quote_labels["open"].setText(f"{float(last_row['open']):,.2f}")
        self._quote_labels["high"].setText(f"{float(last_row['high']):,.2f}")
        self._quote_labels["low"].setText(f"{float(last_row['low']):,.2f}")
        self._quote_labels["volume"].setText(f"{float(last_row.get('volume', 0)):,.0f}")
        self._quote_labels["asof"].setText(str(bars.index[-1])[:10])

    def _refresh_detail_panel(self) -> None:
        """Latest opportunity matching the selected symbol, if any."""
        labels = self._detail_labels
        opp = None
        if self._snapshot is not None and self._selected_symbol:
            for o in self._snapshot.opportunities:
                if o.get("symbol") == self._selected_symbol:
                    opp = o
                    break
        if opp is None:
            for key in ("symbol", "direction", "entry_ref", "stop", "target",
                       "score", "firewall", "option_hint", "thesis"):
                labels[key].setText("–")
            if self._selected_symbol:
                labels["symbol"].setText(
                    f"{self._selected_symbol} (no active opportunity)")
            return
        labels["symbol"].setText(str(opp.get("symbol")))
        direction = str(opp.get("direction", "–"))
        labels["direction"].setText(direction.upper())
        labels["direction"].setStyleSheet(
            f"font-family: '{MONO_FAMILY}'; font-weight: 700; color: "
            f"{COLORS['positive'] if direction == 'long' else COLORS['negative']};")
        labels["entry_ref"].setText(f"{opp.get('entry_ref', 0):.4g}")
        labels["stop"].setText(f"{opp.get('stop', 0):.4g}")
        labels["target"].setText(f"{opp.get('target', 0):.4g}")
        labels["score"].setText(f"{opp.get('score', 0):.2f}")
        firewall = str(opp.get("firewall", "–"))
        if opp.get("levels_source") == "fallback_pct":
            firewall += " (pct)"
        labels["firewall"].setText(firewall)
        # vetoes never produce a record (D18) — the states are pass / clamped
        fw_color = (COLORS["positive"] if firewall.startswith("pass")
                    else COLORS["warning"] if firewall.startswith("clamped")
                    else COLORS["text_secondary"])
        labels["firewall"].setStyleSheet(f"color: {fw_color}; font-weight: 700;")
        hint = opp.get("option_hint")
        labels["option_hint"].setText(
            f"{hint.get('class')} {hint.get('expiry_bucket')} "
            f"{hint.get('moneyness')}" if hint else "–")
        labels["thesis"].setText(opp.get("thesis") or "–")

    def apply_models(self, rows: list[dict], cost_rows: list[dict],
                     cost_total: float) -> None:
        _fill(self.models_table, [[
            r["role"], r["model"], r["provider"], r["fallbacks"] or "–",
            r["key_env"], "yes" if r["available"] else "NO KEY"]
            for r in rows])
        _fill(self.cost_table, [[
            c.get("role") or "–", c.get("model") or "–", c.get("calls", 0),
            c.get("tokens") or 0, f"{c.get('cost') or 0:.4f}",
            c.get("ok", 0)] for c in cost_rows], numeric_cols=(2, 3, 4))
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
            for r in reports], numeric_cols=(1, 2, 3, 4, 5, 6))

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
