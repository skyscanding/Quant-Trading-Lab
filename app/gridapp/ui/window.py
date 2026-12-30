import re
from html import escape
from decimal import Decimal, DecimalException

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..grid import Grid
from ..runtime import ROOT, lock_database
from .chart import PriceVolumeChart
from .theme import COLORS
from .worker import Worker


def label(text="", role=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName(role)
    return widget


def button(text, action, role=""):
    widget = QPushButton(text)
    widget.setAccessibleName(text)
    widget.setObjectName(role)
    widget.clicked.connect(action)
    return widget


def row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(7)
    for widget in widgets:
        if widget is None:
            layout.addStretch()
        else:
            layout.addWidget(widget)
    return layout


def panel(layout, padding=10):
    container = QWidget()
    layout.setContentsMargins(padding, padding, padding, padding)
    layout.setSpacing(7)
    container.setLayout(layout)
    return container


def table(*titles):
    t = QTableWidget(0, len(titles))
    t.setHorizontalHeaderLabels(titles)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.verticalHeader().hide()
    t.verticalHeader().setMinimumSectionSize(21)
    t.verticalHeader().setDefaultSectionSize(25)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.setMinimumSize(0, 0)
    return t


def fill(t, rows):
    t.blockSignals(True)
    t.setRowCount(len(rows))
    for i, values in enumerate(rows):
        for j, value in enumerate(values):
            if t.item(i, j) and t.item(i, j).text() == str(value):
                continue
            item = QTableWidgetItem(str(value))
            item.setToolTip(escape(str(value)) if t.objectName() == "decisions" else str(value))
            item.setTextAlignment(Qt.AlignCenter)
            t.setItem(i, j, item)
    t.blockSignals(False)


def money(x):
    return "—" if x is None else f"{x:,.2f}"


def statistic_text(key, value):
    if value is None or (key == "pe_ratio" and not value):  # Webull sends 0 for funds
        return "—"
    if key in ("turnover", "yield"):
        return f"{value:.2%}"
    if key in ("volume", "average", "market_value"):
        for scale, suffix in ((10**12, "T"), (10**9, "B"), (10**6, "M"), (1000, "K")):
            if value >= scale:
                return f"{value / scale:.2f}{suffix}"
        return f"{value:,.0f}"
    return money(value)


def change(q):
    return f"{q.change:+.2%}" if q and q.change is not None else "—"


def amount(widget, whole=False):
    text = widget.text().strip()
    if not re.fullmatch(r"[0-9]{1,12}" if whole else r"[0-9]{1,12}(?:\.[0-9]{1,2})?", text):
        what = "whole number" if whole else "dollar amount"
        raise ValueError(f"Enter a {what} for {widget.accessibleName().lower()}.")
    return int(text) if whole else Decimal(text)


class Window(QMainWindow):
    def __init__(self, demo, root=ROOT):
        super().__init__()
        self.lock = None if demo else lock_database(root / "state")
        self.setWindowTitle("Grid Agent")
        self.resize(1300, 684)
        self.thread = Worker(demo, root)
        self.send = self.thread.request
        self.data = {}
        self.symbol = ""
        self.previewed = None
        self.loaded = None
        self.locked = False
        self.closing = self.ack = self.quitting = False
        self.close_timer = QTimer(self, singleShot=True, interval=15000)
        self.close_timer.timeout.connect(self._timeout)
        self.thread.updated.connect(self._update)
        self.thread.problem.connect(self._problem)
        self.thread.finished.connect(self._finished)
        board = QWidget()
        board.setObjectName("board")
        layout = QGridLayout(board)
        layout.setSpacing(1)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._header(demo), 0, 0, 1, 3)
        layout.addWidget(self._watchlist(), 1, 0)
        layout.addWidget(self._chart(), 1, 1)
        layout.addWidget(self._ticket(), 1, 2, 2, 1)
        layout.addWidget(self._tabs(), 2, 0, 1, 2)
        layout.setColumnStretch(1, 1)
        layout.setRowStretch(1, 2)
        layout.setRowStretch(2, 1)
        self.error = label("", "error")
        self.error.setMinimumHeight(23)
        self.dismiss = button("Dismiss", lambda: self.send("dismiss", self.data.get("message_id")))
        self.dismiss.hide()
        layout.addWidget(panel(row(self.error, None, self.dismiss), 1), 3, 0, 1, 3)
        self.buttons = {b.text(): b for b in board.findChildren(QPushButton)}
        self.setCentralWidget(board)
        self.thread.start()

    def _header(self, demo):
        self.mode = label("DEMO" if demo else "SANDBOX", "mode")
        self.cash = label("USD cash —")
        self.market = label("US market unknown")
        self.connection = label("Connecting")
        self.state = label("Grid  ·  Stopped")
        bar = panel(
            row(
                label("Grid Agent", "appTitle"),
                self.mode,
                None,
                self.cash,
                None,
                self.market,
                None,
                self.connection,
                None,
                self.state,
                None,
                button("Stop all", lambda: self._stop(True), "kill"),
            ),
            12,
        )
        bar.setObjectName("topBar")
        return bar

    def _watchlist(self):
        layout = QVBoxLayout()
        self.watch = table("Symbol", "Last", "Change")
        self.watch.currentCellChanged.connect(self._select)
        row_height = self.watch.verticalHeader().minimumSectionSize()
        self.watch.verticalHeader().setDefaultSectionSize(row_height)
        self.watch.setMinimumHeight(6 * row_height + self.watch.horizontalHeader().sizeHint().height())
        self.add_symbol = QLineEdit()
        self.add_symbol.setAccessibleName("Add symbol")
        self.add_symbol.setPlaceholderText("Symbol")
        self.add_symbol.returnPressed.connect(self._add)
        layout.addWidget(label("Watchlist", "heading"))
        layout.addLayout(
            row(self.add_symbol, button("Add", self._add), button("Remove", self._remove))
        )
        layout.addWidget(self.watch, 1)
        self.stats_title = label("", "heading")
        layout.addWidget(self.stats_title)
        stats = QGridLayout()
        stats.setVerticalSpacing(0)
        self.stats = {}
        for i, (key, title) in enumerate([
            ("open", "Open"), ("high", "High"), ("low", "Low"), ("pre_close", "Previous close"),
            ("volume", "Volume"), ("average", "Average volume (20 days)"),
            ("turnover", "Turnover rate"), ("fifty_two_wk_high", "52-week high"),
            ("fifty_two_wk_low", "52-week low"), ("market_value", "Market value"),
            ("pe_ratio", "P/E"), ("yield", "Dividend yield"),
        ]):
            stats.addWidget(label(title, "note"), i, 0)
            self.stats[key] = label("—")
            stats.addWidget(self.stats[key], i, 1, Qt.AlignRight)
        layout.addLayout(stats)
        box = panel(layout)
        layout.setContentsMargins(10, 4, 10, 4)
        layout.setSpacing(5)
        box.setFixedWidth(249)
        return box

    def _chart(self):
        layout = QVBoxLayout()
        self.title = label("Select a symbol", "price")
        self.interval = QComboBox()
        self.interval.setAccessibleName("Chart interval")
        for title, period in [("1 min", "M1"), ("5 min", "M5"), ("1 hour", "M60"), ("1 day", "D")]:
            self.interval.addItem(title, period)
        self.interval.setCurrentText("5 min")
        self.interval.setToolTip("Changes the chart only. The grid uses live prices every 3 seconds.")
        self.interval.currentIndexChanged.connect(self._load_bars)
        self.chart = PriceVolumeChart()
        layout.addLayout(
            row(
                self.title,
                None,
                label("20-bar average   /   Volume   /   UTC", "note"),
                self.interval,
            )
        )
        layout.addWidget(self.chart)
        return panel(layout)

    def _ticket(self):
        layout = QVBoxLayout()
        self.bid, self.ask = label("Bid —", "bid"), label("Ask —", "ask")
        layout.addLayout(row(self.bid, self.ask))
        layout.addLayout(
            row(label("Manual order", "heading"), None, label("Day  ·  Regular hours", "note"))
        )
        self.side = QComboBox()
        self.side.setAccessibleName("Side")
        self.side.addItems(["Buy", "Sell"])
        self.side.currentIndexChanged.connect(self._invalidate)
        self.inputs = {}

        def fields(items, changed):
            form = QGridLayout()
            form.setHorizontalSpacing(8)
            form.setVerticalSpacing(3)
            for index, (key, value) in enumerate(items):
                r, c = divmod(index, 3)
                widget = self.side if key == "Side" else QLineEdit(value)
                widget.setAccessibleName(key)
                if widget != self.side:
                    widget.textChanged.connect(changed)
                self.inputs[key] = widget
                heading = label(key, "note")
                heading.setBuddy(widget)
                form.addWidget(heading, 2 * r, c)
                form.addWidget(widget, 2 * r + 1, c)
                form.setColumnStretch(c, 1)
            layout.addLayout(form)

        fields(
            [("Side", ""), ("Shares", "1"), ("Limit price", "100.00" if self.thread.demo else "")],
            self._invalidate,
        )
        self.place = button("Place", self._place, "primary")
        self.place.setEnabled(False)
        self.estimate = label("Preview to check value and fees.", "note")
        layout.addLayout(row(button("Preview", self._preview), self.place))
        layout.addWidget(self.estimate)
        self.grid_title = label("Grid", "heading")
        layout.addWidget(self.grid_title)
        self.settings = [
            ("Lower price", "96" if self.thread.demo else ""),
            ("Upper price", "104" if self.thread.demo else ""),
            ("Levels", "6"),
            ("Shares per level", "3"),
            ("Budget (USD)", "2000" if self.thread.demo else ""),
            ("Floor price", "93" if self.thread.demo else ""),
        ]
        fields(self.settings, self._plan)
        self.sell_floor = QCheckBox("Sell the grid's shares if the price falls to the floor")
        self.sell_floor.setAccessibleName(self.sell_floor.text())
        layout.addWidget(self.sell_floor)
        self.summary = label("", "note")
        layout.addWidget(self.summary)
        self.range_note = label("", "note")
        self.range_note.hide()
        layout.addWidget(self.range_note)
        self.levels = table("Buy", "Sell", "Profit before fees")
        self.levels.setMinimumHeight(84)
        layout.addWidget(self.levels, 1)
        layout.addLayout(
            row(
                button("Start", self._start, "primary"),
                button("Stop", lambda: self._stop(False)),
                button("Sell grid shares", self._sell),
            )
        )
        box = panel(layout, 12)
        box.setFixedWidth(380)
        return box

    def _tabs(self):
        self.tabs = QTabWidget()
        self.positions = table("Symbol", "Shares", "Average cost", "Last", "Open gain / loss")
        cols = (
            "Symbol",
            "Side",
            "Shares",
            "Price",
            "Filled",
            "Average",
            "Status",
            "Source",
            "Time UTC",
        )
        self.orders = table(*cols)
        self.history = table(*cols[:-1], "Date and time UTC")
        self.history.horizontalHeader().setSectionResizeMode(8, QHeaderView.Fixed)
        self.history.setColumnWidth(8, 155)
        self.log = table("Time UTC", "Activity")
        self.log.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.log.setColumnWidth(0, 158)
        opens = QVBoxLayout()
        opens.addWidget(self.orders)
        opens.addLayout(row(None, button("Cancel selected", self._cancel)))
        for widget, name in [
            (self.positions, "Positions"),
            (panel(opens, 3), "Open orders"),
            (self.history, "Order history"),
            (self.log, "Log"),
            (self._deepseek(), "DeepSeek"),
        ]:
            self.tabs.addTab(widget, name)
        return self.tabs

    def _deepseek(self) -> QWidget:
        layout = QVBoxLayout()
        self.spend, self.loss = QLineEdit(), QLineEdit()
        for field, title in ((self.spend, "Most to spend (USD)"), (self.loss, "Most to lose (USD)")):
            field.setAccessibleName(title)
            field.setMaximumWidth(100)
        self.every = QComboBox()
        self.every.setAccessibleName("Ask every")
        for minutes in (1, 5, 15):
            self.every.addItem(f"{minutes} min", minutes)
        self.every.setCurrentIndex(1)
        self.toggle = button("Let DeepSeek trade", self._toggle, "primary")
        layout.addLayout(row(label(self.spend.accessibleName()), self.spend,
                             label(self.loss.accessibleName()), self.loss,
                             label("Ask every"), self.every, None, self.toggle))
        self.auto_status = label("Off", "note")
        layout.addWidget(self.auto_status)
        self.decisions = table("Time UTC", "Decision", "Symbol", "Result", "Reason")
        self.decisions.setObjectName("decisions")
        for i, width in enumerate((158, 85, 80, 175)):
            self.decisions.horizontalHeader().setSectionResizeMode(i, QHeaderView.Fixed)
            self.decisions.setColumnWidth(i, width)
        layout.addWidget(self.decisions)
        box = panel(layout, 5)
        layout.setSpacing(3)
        return box

    def _toggle(self) -> None:
        if self.data.get("auto"):
            self.send("disable")
            return
        try:
            budget, loss = amount(self.spend), amount(self.loss)
        except ValueError as exc:
            self._invalid(str(exc))
            return
        minutes = self.every.currentData()
        if self._confirm(
            "Let DeepSeek start grids and sell grid shares by itself without asking each time?\n"
            f"Sandbox or demo money only. Most to spend ${budget:,.2f}. Most to lose ${loss:,.2f}.\n"
            "A price jump or overnight gap can take the loss past this limit.\n"
            "An exit cancels manual buys in the symbol and blocks manual orders until finished.\n"
            "Prices, market data, grid settings, limits, grid orders and results go to DeepSeek. "
            "Each question costs a little, even in demo mode."
        ):
            self.send("enable", budget, loss, minutes)

    def _problem(self, text):
        self.dismiss.hide()  # only numbered worker messages can be dismissed
        self.error.setText(text)
        self.error.setToolTip(text)

    def _invalid(self, text):
        self._problem(text)
        self.send("error", text)

    def _add(self):
        self.send("add", self.add_symbol.text().strip().upper())
        self.add_symbol.clear()

    def _remove(self):
        if self.symbol:
            self.send("remove", self.symbol)

    def _select(self):
        item = self.watch.item(self.watch.currentRow(), 0)
        self.symbol = item.text() if item else ""
        self._invalidate()
        self._load_bars()
        self._plan()
        self._quote()

    def _load_bars(self):
        self.period = self.interval.currentData()
        self.chart.set_data(self.symbol, [], [])
        if self.symbol:
            self.send("chart", self.symbol, self.period)

    def _invalidate(self):
        self.previewed = None
        self.estimate.setText("Preview to check value and fees.")
        self.place.setEnabled(False)

    def _args(self):
        return (
            self.symbol,
            self.side.currentText().upper(),
            amount(self.inputs["Shares"], True),
            amount(self.inputs["Limit price"]),
        )

    def _preview(self):
        self._invalidate()
        try:
            self.send("preview", *self._args())
        except ValueError as exc:
            self._invalid(str(exc))

    def _confirm(self, text):
        box = QMessageBox(
            QMessageBox.Question, "Confirm order", text, QMessageBox.Yes | QMessageBox.No, self
        )
        box.setDefaultButton(QMessageBox.No)
        stop = box.addButton("Stop all", QMessageBox.ActionRole)
        stop.setObjectName("kill")
        stop.clicked.connect(lambda: self._stop(True))
        return box.exec() == QMessageBox.Yes

    def _place(self):
        if not self.previewed:
            return
        symbol, side, qty, price = self.previewed
        if self._confirm(f"{side} {qty} shares of {symbol} at ${price:.2f} per share?"):
            self.send("manual", symbol, side, qty, price)
            self._invalidate()

    def _grid(self):
        args = [amount(self.inputs[name], i in (2, 3)) for i, (name, _) in enumerate(self.settings)]
        saved = self.data.get("grid")
        symbol = saved.symbol if self.data.get("state") == "Running" else self.symbol
        g = Grid(symbol, *args, self.sell_floor.isChecked())
        resume = saved == g and (any(self.data["held"]) or any(o.grid_id for o in self.live))
        g.validate(g.budget if resume else self.data.get("cash", Decimal(0)))
        return g

    def _plan(self):
        saved = self.data.get("grid")
        active = self.data.get("state") in ("Running", "Stopping") or self.thread.stop_flag.is_set()
        symbol = saved.symbol if saved and active else self.symbol
        heading = f"Grid   ·   {symbol}" if symbol else "Grid"
        held = sum(self.data.get("held", []))
        if saved and held:
            if saved.symbol != symbol:
                unit = "share" if held == 1 else "shares"
                heading += f"   /   {saved.symbol} holds {held} {unit}"
            else:
                heading += f"   /   {held} held"
        self.grid_title.setText(heading)
        warning = ""
        try:
            g = self._grid()
            q = self.data.get("quotes", {}).get(symbol)
            if q and q.last is not None and q.last.is_finite() and q.last > 0:
                if q.last > g.upper:
                    warning = (
                        "above this range.\nBuy orders can still be placed. They need a fall to fill."
                    )
                elif q.last <= g.lower:
                    warning = "at or below this range.\nNo buys until it rises."
                if warning:
                    warning = f"{symbol} is at {money(q.last)}, {warning}"
            self.summary.setText(
                f"Maximum ${g.cost:,.2f}   ·   Step {g.step:.2f}%   ·   {g.n} levels"
            )
            fill(
                self.levels,
                [
                    (money(g.lines[i]), money(g.lines[i + 1]), money(p))
                    for i, p in enumerate(g.profits)
                ],
            )
        except (ValueError, DecimalException) as exc:
            self.summary.setText(str(exc))
            self.levels.setRowCount(0)
        self.range_note.setText(warning)
        self.range_note.setVisible(bool(warning))

    def _start(self):
        try:
            g = self._grid()
        except ValueError as exc:
            self._invalid(str(exc))
            return
        text = (
            f"Start {g.symbol} with up to {g.shares} shares per level?\n"
            f"Buy at ${g.lines[0]} to ${g.lines[-2]}. Sell at ${g.lines[1]} to ${g.lines[-1]}.\n"
            f"Maximum cost ${g.cost:,.2f}. Stop at ${g.floor:.2f}."
        )
        if self.range_note.text():
            text += "\n" + self.range_note.text()
        if g.sell_floor:
            text += f"\nSell all grid shares (up to {g.n * g.shares}) at market at the floor."
        text += f"\nSelling the grid cancels manual buys and blocks manual orders in {g.symbol} until finished."
        if self._confirm(text):
            self.send("start", g)

    def _stop(self, all_orders):
        self.state.setText("Grid  ·  Stopping")
        self.send("stop_all" if all_orders else "stop")

    def _sell(self):
        g = self.data.get("grid")
        if not g:
            self._invalid("No grid to sell.")
            return
        grid_id = self.data["grid_id"]
        held = sum(self.data["held"])
        pending = sum(o.remaining for o in self.live if o.grid_id and o.side == "BUY")
        if self._confirm(
            f"Stop the grid and sell {held} {g.symbol} shares at market?\n"
            f"Include buys filled during cancellation, up to {held + pending} shares in total.\n"
            f"This cancels manual buys and blocks manual orders in {g.symbol} until finished."
        ):
            self.send("sell", grid_id, held + pending)

    def _cancel(self):
        index = self.orders.currentRow()
        if index >= 0:
            self.send("cancel", self.live[index].id)
        else:
            self._invalid("Select an open order first.")

    @property
    def live(self):
        return self.data.get("live", [])

    def _quote(self):
        q = self.data.get("quotes", {}).get(self.symbol)
        self.title.setText(
            f"{self.symbol}    {money(q.last)}   {change(q)}"
            if q
            else self.symbol or "Select a symbol"
        )
        self.stats_title.setText(f"{self.symbol} statistics" if self.symbol else "Statistics")
        stats = q.stats if q and q.stats else {}
        for key, widget in self.stats.items():
            value = (
                self.data.get("averages", {}).get(self.symbol) if key == "average" else stats.get(key)
            )
            widget.setText(statistic_text(key, value))
        self.bid.setText(f"Bid   {money(q.bid)}  ×  {q.bid_size or '—'}" if q else "Bid —")
        self.ask.setText(f"Ask   {money(q.ask)}  ×  {q.ask_size or '—'}" if q else "Ask —")
        g = self.data.get("grid")
        lines = []
        if g and g.symbol == self.symbol:
            resting = {o.price: o.side.title() for o in self.live if o.grid_id}
            lines = [(p, resting.get(p, "")) for p in g.lines] + [(g.floor, "Floor")]
        self.chart.set_data(self.symbol, self.chart.bars, lines)

    def _update(self, data):
        old = self.live
        index = self.orders.currentRow()
        selected = old[index].id if 0 <= index < len(old) else None
        self.data = data
        self._problem(data["error"])
        self.dismiss.setVisible(bool(data["error"]))
        fill(self.log, [(t.strftime("%Y-%m-%d %H:%M:%S"), msg) for t, msg in data["logs"]])
        for i in range(self.log.rowCount()):
            self.log.item(i, 1).setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        offline = data["offline"]
        running = data["state"] == "Running"
        auto = data["auto"]
        self.toggle.setText("Turn off DeepSeek" if auto else "Let DeepSeek trade")
        self.toggle.setAccessibleName(self.toggle.text())
        self.toggle.setEnabled(auto or not offline)
        for field in (self.spend, self.loss, self.every):
            field.setEnabled(not auto)
        self.auto_status.setText(data["auto_status"])
        fill(self.decisions, data["decisions"])
        for name in ("Add", "Remove", "Start", "Preview", "Sell grid shares", "Cancel selected"):
            self.buttons[name].setEnabled(
                not offline and not (name == "Start" and (auto or data["state"] != "Stopped"))
            )
        self.add_symbol.setEnabled(not offline)
        if offline:
            self._invalidate()
        for key, _ in self.settings:
            self.inputs[key].setEnabled(not running and not auto)
        self.sell_floor.setEnabled(not running and not auto)
        self.cash.setText(f"USD cash   {money(data['cash'])}" if data["last"] else "USD cash —")
        self.market.setText(
            "US market " + {None: "unknown", True: "open", False: "closed"}[data["market"]]
        )
        status = "Disconnected" if data["failed"] else "Connected"
        last = data["last"]
        self.connection.setText(
            f"{status}  ·  {last:%H:%M:%S} UTC"
            if last
            else ("Disconnected · retrying" if offline else "Waiting for update")
        )
        if data.get("stopped"):
            self.thread.pending_stops -= data["stopped"]
            if not self.thread.pending_stops:
                self.thread.stop_flag.clear()
        state = "Stopping" if self.thread.stop_flag.is_set() else data["state"]
        if state == "Stopped":
            if self.live:
                state += ", orders still open"
            if sum(data["held"]):
                state += f", holds {sum(data['held'])} shares: Start to resume or Sell grid shares"
        self.state.setText("Grid  ·  " + state + (" (DeepSeek)" if auto else ""))
        watch = data["watch"]
        quotes = data["quotes"]
        fill(
            self.watch,
            [
                (s, money(quotes[s].last) if s in quotes else "—", change(quotes.get(s)))
                for s in watch
            ],
        )
        for i, s in enumerate(watch):
            if s in quotes and quotes[s].change is not None:
                self.watch.item(i, 2).setForeground(
                    QColor(COLORS["positive" if quotes[s].change >= 0 else "negative"])
                )
        g = data["grid"]
        if g and (g != self.loaded or (running and not self.locked)):
            self.loaded = g
            for (key, _), value in zip(
                self.settings, (g.lower, g.upper, g.n, g.shares, g.budget, g.floor), strict=True
            ):
                self.inputs[key].setText(str(value))
            self.sell_floor.setChecked(g.sell_floor)
            if g.symbol in watch:
                self.watch.selectRow(watch.index(g.symbol))
        self.locked = running
        if self.symbol not in watch:
            if watch:
                self.watch.selectRow(0)
            self._select()
        elif self.watch.currentRow() != watch.index(self.symbol):
            self.watch.selectRow(watch.index(self.symbol))
        if "chart" in data:
            key, bars = data["chart"]
            if key == (self.symbol, self.period):
                self.chart.set_data(self.symbol, bars, [])
        self._quote()
        self._plan()
        if "preview" in data:
            args, result = data["preview"]
            try:
                if self._args() == args:
                    self.estimate.setText(result)
                    self.previewed = args
                    self.place.setEnabled(True)
            except ValueError:
                self._invalidate()
        fill(
            self.positions,
            [
                (s, p.qty, money(p.cost), money(p.last), money(p.profit))
                for s, p in data["positions"].items()
                if p.qty
            ],
        )
        for t, orders in ((self.orders, self.live), (self.history, data["orders"])):
            fill(
                t,
                [
                    (
                        o.symbol,
                        o.side.title(),
                        o.qty,
                        money(o.price) if o.price else "Market",
                        o.filled,
                        money(o.average),
                        {"NEW": "Checking", "PARTIAL_FILLED": "Partial"}.get(
                            o.status, o.status.title()
                        ),
                        "Grid" if o.grid_id else "Manual",
                        o.created.strftime(
                            "%Y-%m-%d %H:%M:%S" if t is self.history else "%H:%M:%S"
                        ),
                    )
                    for o in orders
                ],
            )
        if selected:
            self.orders.setCurrentCell(
                next((i for i, o in enumerate(self.live) if o.id == selected), -1), 0
            )
        if data.get("confirm_sale") and not self.closing and not self.thread.stop_flag.is_set():
            self._sell()
        if self.closing:
            self.ack |= data.get("closing", False)
            if self.ack and not self.live:
                self._quit()

    def closeEvent(self, event):
        if self.quitting and not self.thread.isRunning():
            if self.lock:
                self.lock.unlock()
            event.accept()
            return
        event.ignore()
        if self.closing or self.quitting:
            return
        self.closing = True
        self.ack = False
        self.centralWidget().setEnabled(False)
        if not self.thread.isRunning():
            if self.live:
                self._timeout()
            else:
                self._quit()
            return
        self.thread.request("close")
        self.close_timer.start()

    def _timeout(self):
        self.close_timer.stop()
        orders = "\n".join(f"{o.symbol} {o.side} {o.remaining} · {o.id}" for o in self.live)
        if self._confirm(
            "Cancellation is still unconfirmed. Close anyway?\n"
            + (orders or "Waiting for the broker.")
        ):
            self._quit()
        else:
            self.closing = False
            self.centralWidget().setEnabled(True)

    def _quit(self):
        self.close_timer.stop()
        self.quitting = True
        self.thread.request("quit")
        if not self.thread.isRunning():
            QTimer.singleShot(0, self.close)

    def _finished(self):
        for widget in self.findChildren(QPushButton):
            widget.setEnabled(False)
        self.add_symbol.setEnabled(False)
        self.connection.setText("Disconnected")
        if not self.quitting:
            self._problem("Worker stopped. Orders may be open. Check in the Webull app.")
        if self.quitting:
            self.close()
        elif self.closing:
            self._timeout()
