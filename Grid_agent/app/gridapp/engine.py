import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from .autopilot import Decision
from .grid import CENT, FINISHED, Grid, InputError, Order, check_symbol, crosses, wanted
from .models import InvalidSymbol, Position, Refused, Unclear
from .store import NY


@dataclass(frozen=True)
class Auto:
    budget: Decimal
    max_loss: Decimal
    since: datetime


@dataclass(frozen=True)
class Question:
    auto: Auto
    gid: int | None
    at: datetime
    symbols: tuple[str, ...]


class ConfirmSale(InputError):
    """The confirmed sale quantity no longer covers the grid."""


def worst(problems):
    """A refusal or program error must not hide behind a lost connection."""
    return next((p for p in problems if not isinstance(p, Unclear)), problems[0])


class Engine:
    def __init__(self, broker, db, clock, stop_flag, *, watchlist=True):
        self.broker, self.db, self.clock, self.stop_flag = broker, db, clock, stop_flag
        self.watchlist = watchlist
        self.auto: Auto | None = None
        self.gid, self.grid = db.grid()
        self.running = self.exiting = False
        self.cancelling = db.pending()
        self.stopping = "saved" if self.cancelling else None
        self.unsaved = set()
        self.exit_unread = False
        self.absent = {}
        self.seen = set()
        self.retry = set()
        self.last_look = set()
        self.confirming = {}
        self.failures = self.errors = self.shortfalls = 0
        self.notice = self.warning = ""
        self.warnings = set()
        self.previous = set()
        self.last_good = self.ticket = self.day = self.market_open = None
        # True only when this read's snapshot succeeded but its grid row was unusable.
        self.bad_quote = False
        self.cash = Decimal(0)
        self.positions = {}
        self.quotes = {}
        self.grid_hours = False

    @property
    def held(self):
        return self.db.held(self.gid, self.grid.n) if self.grid else []

    @property
    def state(self):
        if self.running:
            return "Running"
        if (
            self.exiting
            or self.stopping
            or any(o.id in self.cancelling for o in self._grid_live())
        ):
            return "Stopping"
        return "Stopped"

    @property
    def error(self):
        return self.notice or self.warning

    def dismiss(self):
        self.notice = self.warning = ""

    def log(self, message):
        self.db.log(self.clock(), message)

    def warn(self, message, lasting=False):
        if message not in self.previous and message not in self.warnings:
            if message != self.notice:
                try:
                    self.log(message)
                except sqlite3.Error:
                    message = f"{message} Could not save the log."
            if lasting:
                self.notice = message
        self.warnings.add(message)
        if not lasting:
            self.warning = message

    def _grid_live(self):
        return [o for o in self.db.orders(live=True) if o.grid_id is not None]

    def _flat(self) -> None:
        if self.state != "Stopped" or self._grid_live() or any(self.held):
            raise InputError("Stop the grid and finish selling its shares first.")
        if self.stop_flag.is_set():
            raise InputError("A stop was requested.")

    def enable(self, budget: Decimal, max_loss: Decimal) -> None:
        if self.auto:
            raise InputError("DeepSeek is already on.")
        self._flat()
        for value in (budget, max_loss):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise InputError("Enter positive amounts for both DeepSeek limits.")
        if not self.cash.is_finite() or budget > self.cash:
            raise InputError("Budget exceeds settled USD cash.")
        if max_loss > budget:
            raise InputError("Most to lose cannot exceed most to spend.")
        self.log(f"DeepSeek on. Budget ${budget:.2f}, loss limit ${max_loss:.2f}.")
        if "DeepSeek is off." in self.notice:
            self.notice = ""
        self.auto = Auto(budget, max_loss, self.clock())

    def disable(self, reason: str = "") -> None:
        if self.auto:
            self.auto = None
            message = (reason + " DeepSeek is off.").strip()
            if self.running:
                message += " The grid continues with its levels and floor."
            self.warn(message, True)
            self.notice = message

    def auto_result(self) -> Decimal | None:
        if not self.auto:
            return None
        result = Decimal(0)
        for o in self.db.grid_fills(self.auto.since):
            price = o.average if o.average is not None else o.price
            if price is None:
                return None
            result += price * o.filled * (1 if o.side == "SELL" else -1)
        held = sum(self.held)
        if held:
            try:
                result += held * self._price(self.grid.symbol)
            except InputError:
                return None
        return result

    def _check_question(self, q: Question) -> None:
        if self.auto is None or self.auto is not q.auto or self.stop_flag.is_set():
            raise InputError("DeepSeek stopped or restarted.")
        if self.gid != q.gid:
            raise InputError("The grid has changed.")
        if not 0 <= (self.clock() - q.at).total_seconds() <= 60:
            raise InputError("The market data is out of date.")
        if self.grid_hours:
            self._hours()
        if not self.grid_hours:
            raise InputError("Outside grid hours.")

    def apply(self, decision: Decision, q: Question) -> str:
        self._check_question(q)
        if decision.action == "HOLD":
            return "Held"
        if decision.action == "EXIT":
            if not self.running:
                raise InputError("There is no running grid to sell.")
            self.stop(exit_sale=True)
            return "Exit requested"
        if decision.action != "START" or decision.symbol not in q.symbols:
            raise InputError("Choose a symbol from this question.")
        self._flat()
        grid = Grid(decision.symbol, decision.lower, decision.upper, decision.levels,
                    decision.shares, self.auto.budget, decision.floor, True)
        self._start(grid, q)
        return "Started"

    def start(self, grid):
        if self.auto:
            raise InputError("Turn off DeepSeek before starting a grid yourself.")
        self._start(grid)

    def _start(self, grid: Grid, question: Question | None = None) -> None:
        if self.state != "Stopped" or self.stop_flag.is_set():
            raise InputError("Stop the current grid first.")
        self._read(grid.symbol)
        resume = bool(self._grid_live() or any(self.held))
        if resume and (grid != self.grid or any(o.price is None for o in self._grid_live())):
            raise InputError("Resume with the saved settings or finish selling the grid shares.")
        grid.validate(grid.budget if resume else self.cash)
        if question:
            self._flat()
            if not grid.lower < self._price(grid.symbol) < grid.upper:
                raise InputError("The last price must be inside the grid range.")
            result = self.auto_result()
            if result is None:
                raise InputError("The gain or loss is unknown.")
            loss = sum((price - grid.floor) * grid.shares for price in grid.lines[:-1])
            if loss > question.auto.max_loss + min(result, 0):
                raise InputError("Loss at the floor exceeds the remaining limit.")
            self._check_question(question)
        if not resume:
            self.gid = self.db.save_grid(grid)
            self.grid = grid
        self.failures = self.errors = self.shortfalls = 0
        self.dismiss()
        self.previous.clear()
        self.warnings.clear()
        self.log(f"Started grid for {grid.symbol}.")
        if question and self.stop_flag.is_set():
            raise InputError("A stop was requested.")
        self.running = True
        self._floor()

    def stop(self, all_orders=False, *, exit_sale=False, auto_reason=""):
        self.running = False
        if self.auto and (not exit_sale or auto_reason):
            self.disable(auto_reason or "Grid stopped.")
        if all_orders:
            self.stopping = "all"
        elif self.stopping != "all":
            # A plain stop keeps the exit's scope until the orders to cancel have been read once.
            self.exit_unread |= exit_sale
            self.stopping = "exit" if self.exit_unread else "grid"
        self.exiting = exit_sale and self.stopping != "all"
        orders = self._stop_orders()
        keys = {o.id for o in orders}
        message = "Stopping all orders." if self.stopping == "all" else "Stopping grid."
        try:
            self._save_stop(orders)
            self.log(message)
        finally:
            # Ask the broker even if saving failed: a full disk must not keep orders open.
            try:
                self._cancel_pending(keys)
            except Exception as exc:  # noqa: BLE001 - will be retried on the next cycle
                self.warn(f"Cancel failed ({type(exc).__name__}). Will check again.")

    def _stop_orders(self):
        live = self.db.orders(live=True)
        self.exit_unread = False
        return [
            o
            for o in live
            if self.stopping == "all"
            or o.grid_id
            or (self.stopping == "exit" and o.symbol == self.grid.symbol and o.side == "BUY")
        ]

    def _save_stop(self, orders):
        if not orders:
            self.stopping = None
        return self._request_cancel(orders)

    def sell(self, grid_id, maximum):
        if grid_id != self.gid:
            raise InputError("The grid changed. Review it before selling.")
        if not self.grid or self.stopping in ("all", "saved") or self.exiting or self.stop_flag.is_set():
            raise InputError("No grid is ready to sell.")
        possible = sum(self.held) + sum(o.remaining for o in self._grid_live() if o.side == "BUY")
        if type(maximum) is not int or possible > maximum:
            raise ConfirmSale("More shares could be sold. Review and confirm again.")
        self.stop(exit_sale=True, auto_reason="Sale requested.")
        self.log(f"Requested sale of {self.grid.symbol} grid shares.")

    def cancel(self, key):
        for o in self.db.orders(live=True):
            if o.id == key:
                if o.grid_id and self.running:
                    raise InputError("Stop the grid to cancel its orders.")
                self._cancel_pending(self._request_cancel([o]))
                return
        raise InputError("Select an open order made here.")

    def _request_cancel(self, orders, repeat=False):
        keys = {o.id for o in orders}
        new = keys - self.cancelling
        # Remember first: cancels are sent each cycle even while they cannot be saved.
        self.cancelling |= new
        self.unsaved |= new
        if self.unsaved:
            self.db.request_cancel(self.unsaved, self.clock())
            self.unsaved.clear()
        return keys if repeat else new

    def _cancel_pending(self, keys):
        if self.broker is None:
            return
        self.retry.difference_update(keys)
        confirmed = True
        failure = None
        for key in sorted(keys):
            try:
                self.broker.cancel(key)
            except (Unclear, Refused):
                confirmed = False
                self.warn("Cancellation not confirmed. Will check again.")
            except Exception as exc:  # noqa: BLE001 - finish the other stop requests before raising
                failure = exc
        if failure:
            raise failure
        return confirmed

    def _lookup(self, o, opened):
        listed = opened.get(o.id) if opened is not None else None
        if listed and o.id not in self.cancelling:
            report = listed
        else:
            try:
                report = self.broker.detail(o.id) or listed
            except Exception:
                if listed and o.status == "NEW":
                    self._update_order(o, listed, False)
                raise
            if listed and (listed.filled or 0) > (report.filled or 0):
                # A late report must not hide a known fill, nor the list a final status.
                if report.status in ("CANCELED", "CANCELLED"):
                    report = listed
                elif report.status != "FILLED" or report.filled is not None:
                    report = replace(report, filled=listed.filled, average=listed.average)
        if o.status == "NEW" and report:
            self.seen.add(o.id)
        if report is None and o.status == "NEW" and opened is not None and o.id not in self.seen:
            if o.id not in self.last_look:
                since = self.absent.setdefault(o.id, self.clock())
                if (self.clock() - since).total_seconds() < 300:
                    return None
                if not self._cancel_pending(self._request_cancel([o], repeat=True)):
                    return None
                self.last_look.add(o.id)
                return None  # the next update reads the list and the order once more
            message = f"{o.symbol} order {o.id} never arrived."
            self.db.record(
                replace(o, status="FAILED", reason="never arrived"), self.clock(), message
            )
            self.notice = message
            self.cancelling.discard(o.id)
        if opened is not None:
            self.last_look.discard(o.id)
        self.absent.pop(o.id, None)
        return report

    def _update_order(self, o, report, cycle):
        status = "CANCELED" if report.status == "CANCELLED" else report.status
        filled = max(o.filled, report.filled or 0)
        if status == "FILLED" and report.filled is None:
            filled = o.qty
        if filled > o.qty:
            self.confirming.pop(o.id, None)
            raise Unclear()
        if status == "CANCELED":
            if report.filled is None or report.filled < o.filled:
                self.confirming.pop(o.id, None)
                self.warn(f"Waiting for final filled quantity for {o.symbol}.", True)
                status = "UNKNOWN"
            elif not cycle or self.confirming.get(o.id) != filled:
                if cycle:
                    self.confirming[o.id] = filled
                elif self.confirming.get(o.id) != filled:
                    self.confirming.pop(o.id, None)
                status = "CANCELING"
        elif status == "FILLED" and filled < o.qty:
            self.confirming.pop(o.id, None)
            self.warn(f"Waiting for final filled quantity for {o.symbol}.", True)
            status = "UNKNOWN"
        else:
            self.confirming.pop(o.id, None)
            if status not in FINISHED | {"PENDING", "SUBMITTED", "PARTIAL_FILLED"}:
                self.warn(f"Unknown order status for {o.symbol} {o.id}. Still checking.", True)
                status = "UNKNOWN"
        reason = f"Broker refused the {o.symbol} order." if status == "FAILED" else ""
        average = report.average
        if filled == o.filled and (report.filled != filled or average is None):
            average = o.average
        updated = replace(
            o,
            status=status,
            filled=filled,
            average=average,
            reason=reason,
        )
        if updated != o:
            delta = filled - o.filled
            message = f"{o.symbol} {o.id} {status}. {reason}".strip()
            if delta:
                message = f"Filled {delta} shares on {o.side} {message}"
            if reason:
                self.notice = reason
            self._record_result(updated, message, delta)
        self.seen.discard(o.id)
        if status in FINISHED:
            self.confirming.pop(o.id, None)
            self.cancelling.discard(o.id)
        if reason and o.grid_id:
            return reason

    def _record_result(self, order, message, delta=0):
        try:
            self.db.record(order, self.clock(), message, delta)
        finally:
            if order.status == "FAILED" and order.grid_id:
                self.stop(auto_reason=self.notice)

    def _refresh(self, cycle):
        if self.stopping and self.stopping != "saved":
            orders = self._stop_orders()
            if self.stopping == "exit" and not self.exiting:
                self.stopping = "grid"
            self._cancel_pending(self._save_stop(orders))
        elif self.unsaved:
            self._request_cancel([])
        live = self.db.orders(live=True)
        problems = []
        opened = None
        if live:
            try:
                opened = self.broker.open_orders()
                self.seen.update(o.id for o in live if o.status == "NEW" and o.id in opened)
            except (Unclear, Refused) as exc:
                problems.append(exc)
        refusal = None
        for o in live:
            try:
                report = self._lookup(o, opened)
            except Exception as exc:
                self.confirming.pop(o.id, None)
                self.absent.pop(o.id, None)
                if not isinstance(exc, (Unclear, Refused)):
                    raise
                problems.append(exc)
                continue
            if report is None:
                self.confirming.pop(o.id, None)
                if o.status != "NEW" or o.id in self.absent or o.id in self.seen:
                    self.warn(f"Waiting for confirmation of {o.symbol} order {o.id}.", True)
                continue
            try:
                refusal = self._update_order(o, report, cycle) or refusal
            except Unclear as exc:
                problems.append(exc)
        if not self.cancelling or (self.stopping in ("grid", "exit") and not self._stop_orders()):
            self.stopping = None
        if refusal:
            raise InputError(refusal)
        if problems:
            raise type(worst(problems))("Could not refresh every order.")

    def add(self, symbol):
        check_symbol(symbol)
        try:
            prices = self.broker.quotes([symbol])
        except InvalidSymbol:
            prices = {}
        if not prices.get(symbol):
            raise InputError(f"Could not find the symbol {symbol}.")
        self.quotes = {**self.quotes, symbol: prices[symbol]}
        if self.grid and symbol == self.grid.symbol:
            self._floor()
        self.db.add(symbol)

    def _quotes(self, symbols):
        self.quotes = {}
        if not symbols:
            return
        grid = self.grid.symbol if self.grid else None
        problems = []

        def accept(prices):
            for symbol, price in prices.items():
                if price is None:
                    self.warn(f"Could not read the price for {symbol or 'an unknown symbol'}.")
                    if grid and symbol == grid:
                        self.bad_quote = True
                        problems.append(Unclear())
                    continue
                self.quotes[symbol] = price
                if symbol == grid:
                    self._floor()

        try:
            prices = self.broker.quotes(symbols)
        except InvalidSymbol:
            for symbol in symbols:
                try:
                    prices = self.broker.quotes([symbol])
                except InvalidSymbol:
                    self.warn(f"Price unavailable for {symbol}. Check the symbol.")
                except (Unclear, Refused) as exc:
                    problems.append(exc)
                else:
                    accept(prices)
        else:
            accept(prices)
        if problems:
            raise type(worst(problems))("Some prices could not be read.")

    def _read(self, extra=None, *, cycle=False):
        self.market_open = None
        self.grid_hours = False
        self.bad_quote = False
        self._refresh(cycle)
        self.cash_at = self.clock()
        self.cash = self.broker.cash()
        self.position_at = self.clock()
        self.positions = self.broker.positions()
        if self.grid:
            self._check_holdings(cycle)
        symbols = [self.grid.symbol] if self.grid and (self.watchlist or not extra) else []
        if extra and extra not in symbols:
            symbols.append(extra)
        if self.watchlist:
            symbols.extend(s for s in self.db.watch if s not in symbols)
        problems = []
        for step in (self._calendar, lambda: self._quotes(symbols)):
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - the floor needs its price even without a calendar
                problems.append(exc)
        if problems:
            raise worst(problems)
        self.last_good = self.clock()

    def _calendar(self):
        now = self.clock().astimezone(NY)
        if self.day != now.date():
            kind = self.broker.calendar(now.date())
            if kind not in ("FULL_DAY", "HALF_DAY", None):
                raise Unclear("Unknown calendar value.")
            self.day = now.date()
            self.end = {"FULL_DAY": 960, "HALF_DAY": 780, None: 0}[kind]
        self._hours()

    def _hours(self):
        now = self.clock().astimezone(NY)
        end = self.end if now.date() == self.day else 0
        minutes = now.hour * 60 + now.minute
        self.market_open = 570 <= minutes < end
        self.grid_hours = 571 <= minutes < end - 5

    def _price(self, symbol):
        q = self.quotes.get(symbol)
        if (
            not q
            or not q.time
            or not q.last
            or not q.last.is_finite()
            or q.last <= 0
            or abs((self.clock() - q.time).total_seconds()) > 120
        ):
            raise InputError(
                f"{symbol} price is missing, invalid or stale. Waiting for a fresh price."
            )
        return q.last

    def _position(self, symbol):
        return self.positions.get(symbol, Position(0)).qty

    def _check(self, o):
        if self.exiting and not o.grid_id and o.symbol == self.grid.symbol:
            raise InputError("Wait for the grid exit to finish.")
        self._hours()
        if not self.market_open or (o.grid_id and o.price is not None and not self.grid_hours):
            raise InputError("Outside regular order hours.")
        self._price(o.symbol)
        live = [x for x in self.db.orders(live=True) if x.symbol == o.symbol]
        if crosses(o.symbol, o.side, o.price, live):
            raise InputError("Order would trade against another open order here.")
        read_at = self.position_at if o.side == "SELL" else self.cash_at
        sold, spent = self.db.recent(read_at, o.symbol)
        if o.side == "SELL":
            own = sum(self.held) if self.grid and self.grid.symbol == o.symbol else 0
            available = self._position(o.symbol) - sold
            reserved = sum(x.remaining for x in live if x.side == "SELL")
            if available < own or o.qty > available - reserved:
                raise InputError(
                    "Waiting up to 60 seconds for the account to confirm a recent sale. "
                    "Selling resumes by itself."
                    if available + sold >= own and o.qty <= available + sold - reserved
                    else "Not enough free shares in the account."
                )
            manual = sum(x.remaining for x in live if x.side == "SELL" and not x.grid_id)
            buying = sum(x.remaining for x in live if x.side == "BUY" and x.grid_id)
            if not o.grid_id and o.qty > available - own - manual - buying:
                raise InputError("Leave the grid's shares available.")
        else:
            reserved = sum(
                x.remaining * x.price for x in self.db.orders(live=True) if x.side == "BUY"
            )
            if reserved + o.qty * o.price > self.cash - spent:
                raise InputError("Not enough settled USD cash after open buys.")
        limit = 45 if o.grid_id else 48
        if o.price is not None and self.db.count(self.clock()) >= limit:
            raise InputError(f"Daily order limit of {limit} reached.")
        if self.stopping in ("all", "saved") or self.stop_flag.is_set() or self.errors >= 5:
            raise InputError("Orders stopped. Check the connection and try again.")

    def preview(self, symbol, side, qty, price):
        self.ticket = None
        check_symbol(symbol)
        if side not in ("BUY", "SELL") or type(qty) is not int or qty < 1:
            raise InputError("Choose Buy or Sell and enter positive whole shares.")
        if (
            not isinstance(price, Decimal)
            or not price.is_finite()
            or price <= 0
            or price != price.quantize(CENT)
        ):
            raise InputError("Enter a positive limit price in dollars and cents.")
        self._read(symbol)
        o = Order(uuid4().hex, symbol, side, qty, price)
        self._check(o)
        result = self.broker.preview(o)
        self.ticket = o
        return result

    def manual(self, symbol, side, qty, price):
        o, self.ticket = self.ticket, None
        if not o or (o.symbol, o.side, o.qty, o.price) != (symbol, side, qty, price):
            raise InputError("Preview this order first.")
        self._read(symbol)
        self._send(o)

    def _send(self, o):
        self._check(o)
        o = replace(o, created=self.clock())
        label = f"{o.side} {o.qty} {o.symbol} at {o.price or 'market'} ({o.id})"
        self.db.record(o, o.created, label)
        if self.stop_flag.is_set():
            self.db.record(
                replace(o, status="FAILED", reason="Stopped before sending"),
                self.clock(),
                f"Stopped before sending {label}.",
            )
            return
        try:
            self.broker.place(o)
        except Refused as exc:
            self.notice = f"{label} refused. {exc}"
            self._record_result(replace(o, status="FAILED", reason=str(exc)), self.notice)
        except Unclear:
            self.warn(f"Waiting for confirmation of {o.symbol} order {o.id}.", True)
            return False
        else:
            self.db.record(replace(o, status="SUBMITTED"), self.clock(), f"Submitted {label}.")

    def _floor(self):
        if not self.running:
            return
        try:
            last = self._price(self.grid.symbol)
        except InputError as exc:
            if self.market_open is not False:
                self.warn(str(exc))
            return
        if last <= self.grid.floor:
            self.warn(f"{self.grid.symbol} reached the floor. Grid stopped.", True)
            self.stop(exit_sale=self.grid.sell_floor)

    def _check_holdings(self, cycle):
        short = self._position(self.grid.symbol) < sum(self.held)
        if cycle:
            self.shortfalls = self.shortfalls + 1 if short else 0
        if short:
            sales = [o for o in self._grid_live() if o.side == "SELL"]
            if sum(o.remaining for o in sales) > self._position(self.grid.symbol):
                self._cancel_pending(self._request_cancel(sales))
            self.warn("Account has fewer shares than the grid. Sales paused.")
            if self.shortfalls >= 3 and (self.running or self.exiting):
                message = "Grid stopped. Account has fewer shares than the grid."
                was_auto = self.auto
                self.stop(auto_reason=message)
                if not was_auto:
                    self.warn(message, True)

    def _trade(self):
        g = self.grid
        held = self.held
        live = self._grid_live()
        short = self._position(g.symbol) < sum(held)
        if self.exiting:
            if live or any(
                o.symbol == g.symbol and o.side == "BUY" for o in self.db.orders(live=True)
            ):
                return
            if not sum(held):
                self.exiting = False
            elif self.market_open and not short:
                self._send(Order(uuid4().hex, g.symbol, "SELL", sum(held), None, self.gid))
            return
        if not self.running or not self.grid_hours:
            return
        last = self._price(g.symbol)
        for k, side, qty, price in wanted(g, last, held, live):
            if not self.running or self.stop_flag.is_set():
                break
            if short and side == "SELL":
                continue
            if crosses(g.symbol, side, price, self.db.orders(live=True)):
                continue
            if self._send(Order(uuid4().hex, g.symbol, side, qty, price, self.gid, k)) is False:
                break  # the price may have moved meanwhile: update before the next order

    def failed_cycle(self, exc):
        self.failures += 1
        message = "Could not update broker data. Orders paused."
        if isinstance(exc, Unclear):
            message += " Will resume when the connection is back."
        elif not isinstance(exc, Refused):
            message = f"Update failed ({type(exc).__name__}). Orders paused."
        if self.warning:
            message = f"{self.warning} {message}"
        self.warn(message)
        if isinstance(exc, Unclear):
            return
        self.errors += 1
        if self.errors == 5:
            message = "5 updates failed. Grid stopped. Press Start after recovery."
            if self.auto:
                self.auto = None
                message += " DeepSeek is off."
            if self.running or self.exiting:
                try:
                    self.stop()
                except sqlite3.Error:
                    self.warn("Could not save cancellations. Will try again.")
            self.warn(message, True)

    def cycle(self):
        self.warning = ""
        self.previous, self.warnings = self.warnings, set()
        self.retry = self.cancelling.copy()
        try:
            try:
                self._read(cycle=True)
            finally:
                self._cancel_pending(self.retry & self.cancelling)
            if (self.running or self.exiting) and not self.stop_flag.is_set():
                if self.running and self.auto:
                    result = self.auto_result()
                    if result is not None and result <= -self.auto.max_loss:
                        self.stop(exit_sale=True, auto_reason="The loss limit was reached. Selling grid shares.")
                self._trade()
        except InputError as exc:
            self.warn(str(exc))
        except Exception as exc:  # noqa: BLE001 - a failed cycle must not end the worker
            self.failed_cycle(exc)
            return
        failed, self.failures, self.errors = self.failures, 0, 0
        if failed:
            self.log("Broker data is back.")
