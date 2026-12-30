import os
from collections import deque
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Condition, Event
from time import monotonic

from PySide6.QtCore import QThread, Signal

from ..engine import ConfirmSale, Engine
from ..fake import FakeBroker
from ..grid import InputError
from ..indicators import average_volume
from ..models import Refused, Unclear
from ..runtime import CYCLE_SECONDS
from ..store import NY, Store
from .questions import Questions

RETRY_SECONDS = 10
STOPS = ("stop", "stop_all", "close")


def demo_database(state):
    state.mkdir(exist_ok=True)
    while True:
        path = state / f"demo-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.db"
        try:
            path.touch(exist_ok=False)
            return path
        except FileExistsError:
            QThread.msleep(100)  # Same process reopened the demo within one second.


class Worker(QThread):
    updated = Signal(dict)
    problem = Signal(str)

    def __init__(self, demo, root):
        super().__init__()
        self.demo, self.root = demo, root
        self.ready = Condition()
        self.commands = deque()
        self.priority = deque()
        self.stop_flag = Event()
        self.pending_stops = 0
        self.questions = None
        self.chart_key = None
        self.average_symbol = None
        self.chart_due = float("inf")

    def request(self, name, *args):
        with self.ready:
            if name in STOPS:
                self.pending_stops += 1
                self.stop_flag.set()
                self.commands = deque(
                    c for c in self.commands if c[0] not in ("start", "manual", "sell", "enable", "answer")
                )
                self.priority.append((name, args))
            elif name == "quit":
                self.priority.append((name, args))
            elif name == "chart":
                self.chart_key = args
                self.chart_due = 0
            else:
                self.commands.append((name, args))
            self.ready.notify()

    def _next(self, due, offline):
        with self.ready:
            while True:
                if self.priority:
                    return self.priority.popleft()
                now = monotonic()
                if now >= due:
                    return "cycle", ()
                if self.commands:
                    return self.commands.popleft()
                if not offline and now >= self.chart_due:
                    symbol, interval = self.chart_key
                    self.chart_due = now + (15 if interval == "M1" else 60)
                    self.average_symbol = symbol if interval != "D" else None
                    return "chart", self.chart_key
                if not offline and self.average_symbol:
                    symbol, self.average_symbol = self.average_symbol, None
                    return "average", (symbol, "D")
                if not offline and self.questions and self.questions.due():
                    return "facts", ()
                self.ready.wait((due if offline else min(due, self.chart_due)) - now)

    def run(self):
        try:
            state = self.root / "state"
            with closing(Store(demo_database(state) if self.demo else state / "grid.db")) as db:
                self._work(db)
        except Exception:  # noqa: BLE001 - do not print private exception data from Qt
            self.problem.emit("Worker stopped. Orders may be open. Check in the Webull app.")

    def _work(self, db):
        start = monotonic()

        def clock():
            if self.demo:
                return datetime(2026, 12, 21, 15, tzinfo=UTC) + timedelta(
                    seconds=monotonic() - start
                )
            return datetime.now(UTC)

        e = Engine(FakeBroker(clock) if self.demo else None, db, clock, self.stop_flag)
        questions = self.questions = Questions(e, self.request)
        due = 0
        shown = ""
        average_day = None
        averages = {}
        retry_at = {}
        message_id = 0
        extra = {}
        while True:
            name, args = self._next(due, e.broker is None)
            if name == "quit":
                return
            today = clock().astimezone(NY).date()
            if average_day != today:
                averages = {}
                average_day = today
            try:
                if name == "cycle":
                    if e.broker is None:
                        from ..broker import Broker

                        e.broker = Broker(self.root / ".env", self.root / "state", self.stop_flag)
                    if self.demo:
                        symbols = db.watch
                        if e.grid and e.grid.symbol not in symbols:
                            symbols.append(e.grid.symbol)
                        e.broker.advance(symbols)
                    e.cycle()
                elif name in STOPS:
                    e.stop(all_orders=name != "stop")
                    extra["stopped"] = extra.get("stopped", 0) + 1
                    extra["closing"] = name == "close" or extra.get("closing", False)
                elif name == "dismiss":
                    if args == (message_id,):
                        e.dismiss()
                elif name == "error":
                    e.warn(*args)
                elif e.broker is None:
                    e.warn("Waiting for a sandbox connection.")
                elif name == "enable":
                    questions.enable(self.root / ".env", *args)
                elif name == "disable":
                    e.disable()
                elif name == "answer":
                    questions.answer(*args)
                elif name == "facts":
                    questions.step()
                    if questions.reads:
                        continue
                elif name == "add":
                    e.add(*args)
                elif name == "remove":
                    db.remove(*args)
                elif name in ("chart", "average"):
                    symbol, interval = args
                    now = monotonic()
                    if name == "average" and (symbol in averages or now < retry_at.get(symbol, 0)):
                        continue
                    # A daily chart already supplies the bars, even during a retry delay.
                    load_average = interval == "D" and symbol not in averages
                    if load_average:
                        retry_at[symbol] = now + 60
                    bars = e.broker.bars(*args)
                    if name == "chart":
                        extra["chart"] = (args, bars)
                    if load_average:
                        averages[symbol] = average_volume(bars, today)
                        del retry_at[symbol]
                elif name == "preview":
                    extra["preview"] = (args, e.preview(*args))
                elif name == "start":
                    e.start(*args)
                elif name == "manual":
                    e.manual(*args)
                elif name == "cancel":
                    e.cancel(*args)
                elif name == "sell":
                    e.sell(*args)
            except ConfirmSale as exc:
                e.warn(str(exc))
                extra["confirm_sale"] = True
            except (InputError, Refused, Unclear) as exc:
                lasting = isinstance(exc, Refused) and e.broker is not None
                e.warn(str(exc), lasting and name not in ("chart", "average"))
            except Exception as exc:  # noqa: BLE001 - keep the worker alive and redact error details
                if name == "cycle":
                    e.failed_cycle(exc)
                else:
                    if name in STOPS:
                        with self.ready:
                            self.priority.append((name, args))  # after a waiting quit, so it can close
                            self.ready.wait(1)
                    e.warn(f"Could not complete the request ({type(exc).__name__}).")
            if name == "cycle":
                due = monotonic() + (RETRY_SECONDS if e.broker is None else CYCLE_SECONDS)
            if e.error is not shown:
                shown = e.error
                message_id += 1
            try:
                questions.sync()
                self.updated.emit(
                    dict(
                        watch=db.watch,
                        orders=db.orders(history=True),
                        live=db.orders(live=True),
                        positions=e.positions,
                        quotes=e.quotes,
                        averages=averages.copy(),
                        grid=e.grid,
                        grid_id=e.gid,
                        held=e.held,
                        state=e.state,
                        auto=e.auto is not None,
                        auto_status=questions.status(),
                        decisions=questions.decisions(),
                        cash=e.cash,
                        market=e.market_open,
                        last=e.last_good,
                        failed=bool(e.failures),
                        offline=e.broker is None,
                        error=shown,
                        message_id=message_id,
                        logs=db.logs(),
                        **extra,
                    )
                )
                extra = {}
            except Exception as exc:  # noqa: BLE001 - a display failure must not interrupt order handling
                message = f"Could not refresh the window ({type(exc).__name__})."
                e.warn(message)
                self.problem.emit(message)
