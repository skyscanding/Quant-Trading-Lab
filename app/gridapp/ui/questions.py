"""Worker-owned schedule and broker reads. Only the HTTP request leaves the worker."""

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Thread

from .. import deepseek
from ..autopilot import parse, rounded, symbol_facts
from ..engine import Engine, Question
from ..grid import InputError
from ..models import Refused, Unclear
from ..settings import settings
from ..store import NY

SLOW = {"D": timedelta(minutes=15), "capital_flow": timedelta(minutes=15), "earnings": timedelta(hours=12)}


def context(e: Engine, symbols: dict) -> dict:
    now = e.clock().astimezone(NY)
    result = e.auto_result()
    grid = None
    if e.grid and (e.running or e.exiting or any(e.held)):
        g = e.grid
        held = e.held
        prices = [None] * g.n
        for o in e.db.grid_fills(e.auto.since):
            if o.grid_id == e.gid and o.side == "BUY" and o.filled and held[o.level]:
                prices[o.level] = rounded(o.average if o.average is not None else o.price)
        grid = dict(symbol=g.symbol, lower=rounded(g.lower), upper=rounded(g.upper),
                    levels=g.n, shares=g.shares, floor=rounded(g.floor),
                    held_by_level=held, average_buy_by_level=prices)
    return dict(
        new_york_time=now.isoformat(timespec="seconds"),
        minutes_to_close=e.end - now.hour * 60 - now.minute,
        state=e.state, grid=grid, symbols=symbols,
        live_orders=[dict(symbol=o.symbol, side=o.side, remaining=o.remaining,
                          level=o.level, price=rounded(o.price)) for o in e._grid_live()],
        result=rounded(result), budget=rounded(e.auto.budget),
        loss_remaining=rounded(max(0, e.auto.max_loss + min(result, 0))) if result is not None else None,
        grid_orders_left_today=max(0, 45 - e.db.count(now)),
    )


class Questions:
    def __init__(self, engine: Engine, request: Callable) -> None:
        self.e = engine
        self.request = request
        self.thread: Thread | None = None
        self.pending: Question | None = None
        self.reads: Iterator | None = None
        self.saved = {}
        self.key = ""
        self.history = None

    def enable(self, path: Path, budget: Decimal, loss: Decimal, minutes: int) -> None:
        try:
            key = settings(path, "DEEPSEEK_API_KEY").get("DEEPSEEK_API_KEY", "").strip()
        except (OSError, UnicodeError):
            key = ""
        if not key:
            raise InputError("Add DEEPSEEK_API_KEY to the .env file in Grid_agent.")
        if minutes not in (1, 5, 15):
            raise InputError("Choose 1, 5 or 15 minutes.")
        self.e.enable(budget, loss)
        self.key = key
        self.interval = timedelta(minutes=minutes)
        self.next_at = self.e.clock()

    def sync(self) -> None:
        if not self.e.auto:
            self.key = ""
            self.reads = None
            if self.pending:
                self.finish("", "", "", "Ignored because DeepSeek is off.")
        elif not self.e.grid_hours or self.e.failures:
            self.reads = None

    def due(self) -> bool:
        e = self.e
        return bool(e.auto and e.grid_hours and e.state != "Stopping" and not e.failures and not e.stop_flag.is_set()
                    and not self.pending and not (self.thread and self.thread.is_alive())
                    and e.clock() >= self.next_at)

    def status(self) -> str:
        e = self.e
        if not e.auto:
            return "Off"
        if self.pending:
            status = "Thinking"
        elif not e.grid_hours:
            status = "Waiting for market hours"
        elif e.state == "Stopping":
            status = "Waiting for the sale to finish"
        elif self.next_at <= e.clock():
            status = "Reading data"
        else:
            status = f"Next question at {self.next_at.astimezone(NY):%H:%M} New York"
        result = e.auto_result()
        performance = "Gain or loss unknown"
        if result is not None:
            performance = f"{'Loss' if result < 0 else 'Gain'} ${abs(result):,.2f}"
        return f"{status}   ·   {performance} since switched on"

    def decisions(self) -> list:
        if self.history is None:
            self.history = []
            for stamp, action, symbol, outcome, answer in self.e.db.decisions():
                reason = parse(answer).reason if action else ""
                self.history.append((stamp[:19].replace("T", " "), action, symbol, outcome, reason))
        return self.history

    def step(self) -> None:
        e = self.e
        e._hours()
        if not self.due():
            return
        if self.reads is None:
            self.reads = self._gather()
        reads, self.reads = self.reads, None
        try:
            next(reads)
            self.reads = reads
        except StopIteration:
            pass
        finally:
            if self.reads is None:
                self.next_at = e.clock() + self.interval

    def _gather(self) -> Iterator[None]:
        e = self.e
        gid, running = e.gid, e.running
        names = [e.grid.symbol] if running else e.db.watch[:10]
        names = [symbol for symbol in names if symbol in e.quotes]
        data = {}
        # Live reads take over a second each, so the slow facts are kept and the fresh ones read last.
        for reads in (tuple(SLOW), ("M5", "depth")):
            at = e.clock()
            for symbol in names:
                for name in reads:
                    key = symbol, name
                    saved = self.saved.get(key)
                    if saved and e.clock() - saved[0] < SLOW[name]:
                        data[key] = saved[1]
                        continue
                    try:
                        if name in ("M5", "D"):
                            data[key] = e.broker.bars(symbol, name)
                        else:
                            data[key] = getattr(e.broker, name)(symbol)
                        if name in SLOW and (name != "D" or data[key]):
                            self.saved[key] = e.clock(), data[key]
                    except Exception:  # noqa: BLE001 - optional feeds never fail a trading cycle
                        data[key] = None
                    yield  # Return to _next after every read, even a failed one.
                    if running != e.running or gid != e.gid:
                        return
                    if name in ("M5", "D") and not data[key]:
                        break
            names = [symbol for symbol in names if data[symbol, reads[0]]]
        today = at.astimezone(NY).date()
        symbols = {
            symbol: symbol_facts(e.quotes[symbol], *(data[symbol, name] for name in ("M5", "D")), today,
                                 *(data[symbol, name] for name in ("capital_flow", "earnings", "depth")))
            for symbol in names if e.quotes.get(symbol)
        }
        if not symbols:
            e.warn("No price bars available. Skipped this DeepSeek question.")
            return
        question = Question(e.auto, gid, at, tuple(symbols))
        facts = context(e, symbols)
        e._check_question(question)
        self.symbol = e.grid.symbol if running else ""
        self.row = e.db.question(e.clock(), self.symbol, facts)
        self.history = None
        self.pending = question
        close = at.astimezone(NY).replace(hour=e.end // 60, minute=0, second=0, microsecond=0)
        self.thread = Thread(target=self._ask, daemon=True,
                             args=(self.key, facts, question, close - timedelta(minutes=5)))
        self.thread.start()

    def _ask(self, key: str, facts: dict, q: Question, cutoff: datetime) -> None:
        answer = permanent = ""
        try:
            if self.e.auto is q.auto and not self.e.stop_flag.is_set() and self.e.clock() < cutoff:
                answer = deepseek.ask(key, facts)
        except deepseek.PermanentError as exc:
            permanent = exc.message
        except Exception:  # noqa: BLE001 - never pass a transport error to the worker
            answer = ""
        self.request("answer", q, answer, permanent)

    def finish(self, symbol: str, action: str, answer: str, outcome: str) -> None:
        self.pending = None
        self.history = None
        self.e.db.answer(self.row, symbol or self.symbol, action, answer, outcome)

    def answer(self, q: Question, text: str, permanent: str) -> None:
        e = self.e
        if q is not self.pending or e.auto is not q.auto or e.stop_flag.is_set():
            return
        if not text:
            message = "DeepSeek did not answer."
            if permanent:
                e.disable(permanent)
            else:
                e.warn(message)
            self.finish("", "", "", message)
            return
        decision = None
        outcome = "Refused: Could not carry out the decision."
        try:
            decision = parse(text)
            outcome = e.apply(decision, q)
        except (InputError, Refused, Unclear) as exc:
            outcome = f"Refused: {exc}"
            e.warn(outcome)
        finally:
            self.finish(decision.symbol if decision else "", decision.action if decision else "",
                        text, outcome)
