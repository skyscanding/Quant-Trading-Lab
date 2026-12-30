"""Replay a fixed grid on hourly bars with the real Engine. Offline, standard library only.

Bars are stamped with their start time. A bar's high, low and close are known only when it ends,
so the engine acts at bar ends and its orders can fill only in later bars. See docs/replay.md.
"""

import argparse
import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal
from itertools import groupby
from pathlib import Path
from threading import Event

from .engine import Engine
from .fake import FakeBroker
from .grid import CENT, FINISHED, Grid, InputError
from .models import Bar, Position, Quote, Refused
from .store import NY, Store

HOUR = timedelta(hours=1)
# Live cycles run every 3 seconds. Cancellations need two matching reads and a sale blocks
# selling for 60 seconds, so each bar end gets the cycles the live service would run meanwhile.
BURST = tuple(timedelta(seconds=s) for s in (0, 3, 6, 61, 64, 67))
FIELDS = ["start", "open", "high", "low", "close", "volume"]

# NYSE schedule for the cached years. Holidays close the market; half days close at 13:00.
HOLIDAYS = {
    date.fromisoformat(d)
    for d in (
        "2016-01-01 2016-01-18 2016-02-15 2016-03-25 2016-05-30 2016-07-04 2016-09-05 2016-11-24 "
        "2016-12-26 2017-01-02 2017-01-16 2017-02-20 2017-04-14 2017-05-29 2017-07-04 2017-09-04 "
        "2017-11-23 2017-12-25 2018-01-01 2018-01-15 2018-02-19 2018-03-30 2018-05-28 2018-07-04 "
        "2018-09-03 2018-11-22 2018-12-05 2018-12-25 2019-01-01 2019-01-21 2019-02-18 2019-04-19 "
        "2019-05-27 2019-07-04 2019-09-02 2019-11-28 2019-12-25 2020-01-01 2020-01-20 2020-02-17 "
        "2020-04-10 2020-05-25 2020-07-03 2020-09-07 2020-11-26 2020-12-25 2021-01-01 2021-01-18 "
        "2021-02-15 2021-04-02 2021-05-31 2021-07-05 2021-09-06 2021-11-25 2021-12-24 2022-01-17 "
        "2022-02-21 2022-04-15 2022-05-30 2022-06-20 2022-07-04 2022-09-05 2022-11-24 2022-12-26 "
        "2023-01-02 2023-01-16 2023-02-20 2023-04-07 2023-05-29 2023-06-19 2023-07-04 2023-09-04 "
        "2023-11-23 2023-12-25 "
        "2024-01-01 2024-01-15 2024-02-19 2024-03-29 2024-05-27 2024-06-19 2024-07-04 "
        "2024-09-02 2024-11-28 2024-12-25 2025-01-01 2025-01-09 2025-01-20 2025-02-17 "
        "2025-04-18 2025-05-26 2025-06-19 2025-07-04 2025-09-01 2025-11-27 2025-12-25 "
        "2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 "
        "2026-09-07 2026-11-26 2026-12-25"
    ).split()
}
HALF_DAYS = {
    date.fromisoformat(d)
    for d in (
        "2016-11-25 2017-07-03 2017-11-24 2018-07-03 2018-11-23 2018-12-24 2019-07-03 2019-11-29 "
        "2019-12-24 2020-11-27 2020-12-24 2021-11-26 2022-11-25 2023-07-03 2023-11-24 "
        "2024-07-03 2024-11-29 2024-12-24 2025-07-03 2025-11-28 2025-12-24 2026-11-27 2026-12-24"
    ).split()
}
YEARS = range(2016, 2027)


class ReplayError(RuntimeError):
    """The replay found the engine, broker or ledger out of agreement."""


def session(day: date) -> str | None:
    if day.year not in YEARS:
        raise InputError(f"No market calendar for {day.year}.")
    if day.weekday() >= 5 or day in HOLIDAYS:
        return None
    return "HALF_DAY" if day in HALF_DAYS else "FULL_DAY"


def close_at(day: date) -> datetime:
    return datetime.combine(day, time(13 if session(day) == "HALF_DAY" else 16), NY)


def starts(day: date) -> list[datetime]:
    """Expected hourly bar starts: 09:30, 10:30, ... until the close."""
    if not session(day):
        return []
    first = datetime.combine(day, time(9, 30), NY)
    return [first + HOUR * k for k in range(7) if first + HOUR * k < close_at(day)]


def sessions(first: date, last: date) -> list[date]:
    days = (first + timedelta(days=k) for k in range((last - first).days + 1))
    return [d for d in days if session(d)]


def next_start(t: datetime) -> datetime | None:
    """The first scheduled bar start at or after t: the earliest bar an order sent at t may use."""
    t = t.astimezone(NY)
    day = t.date()
    for _ in range(10):
        try:
            later = [s for s in starts(day) if s >= t]
        except InputError:  # beyond the listed calendar
            return None
        if later:
            return later[0]
        day += timedelta(days=1)
    return None


def raw(text: str) -> Decimal:
    value = Decimal(text)
    if not value.is_finite() or value <= 0:
        raise InputError(f"Invalid price {text}.")
    return value


def cents(text: str) -> Decimal:
    value = raw(text).quantize(CENT, rounding=ROUND_HALF_UP)
    if value <= 0:
        raise InputError(f"Invalid price {text}: rounds to zero cents.")
    return value


@dataclass(frozen=True)
class Observed(Bar):
    """A bar in cents with the original observations for execution and floor checks."""

    raw_high: Decimal | None = None
    raw_low: Decimal | None = None
    raw_open: Decimal | None = None
    raw_close: Decimal | None = None


def extremes(bar: Bar) -> tuple[Decimal, Decimal]:
    high, low = getattr(bar, "raw_high", None), getattr(bar, "raw_low", None)
    return (bar.high if high is None else high), (bar.low if low is None else low)


def load(path: Path) -> tuple[list[Bar], list[datetime]]:
    """Read and check the CSV. Returns priced bars and the starts of rows without prices."""
    bars, empty, last = [], [], None
    with path.open(newline="", encoding="ascii") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != FIELDS:
            raise InputError(f"Expected columns {','.join(FIELDS)}.")
        for line in reader:
            start = datetime.fromisoformat(line["start"])
            if start.tzinfo is None:
                raise InputError(f"{line['start']} has no time zone.")
            start = start.astimezone(NY)
            if last and start <= last:
                raise InputError(f"Rows out of order or duplicated at {start.isoformat()}.")
            last = start
            if start not in starts(start.date()):
                raise InputError(f"{start.isoformat()} is not a bar start in a market session.")
            values = [line[k] for k in FIELDS[1:]]
            if all(v == "" for v in values):
                empty.append(start)
                continue
            if "" in values:
                raise InputError(f"Partly empty row at {start.isoformat()}.")
            o, h, low, c = (cents(v) for v in values[:4])
            volume = Decimal(values[4])
            if not volume.is_finite() or volume < 0 or volume != int(volume):
                raise InputError(f"Invalid volume at {start.isoformat()}.")
            ro, rh, rl, rc = map(raw, values[:4])
            if rl > min(ro, rc) or rh < max(ro, rc):
                raise InputError(f"High or low outside open and close at {start.isoformat()}.")
            bars.append(Observed(start, o, h, low, c, int(volume), rh, rl, ro, rc))
    if not bars:
        raise InputError("No priced bars.")
    return bars, empty


def fixed_grid(close: Decimal, symbol: str = "AAPL") -> Grid:
    def r(x):
        return x.quantize(CENT, rounding=ROUND_HALF_UP)

    # Task 02 baseline: never tuned, never recentred.
    return Grid(symbol, r(close * Decimal("0.90")), r(close * Decimal("1.10")), 10, 1,
                Decimal(10000), r(close * Decimal("0.85")), False)


@dataclass(frozen=True)
class Costs:
    order: Decimal = Decimal("0.01")  # per order, charged with its first fill
    share: Decimal = Decimal(0)  # commission per share
    sec: Decimal = Decimal("0.0000206")  # SEC fee rate on sale proceeds
    taf: Decimal = Decimal("0.000195")  # FINRA trading activity fee per share sold
    slippage: Decimal = Decimal(0)  # per share against market orders, inside the fill price

    def fee(self, side: str, qty: int, price: Decimal, first: bool = True) -> Decimal:
        return self.total(side, qty, qty * price, first)

    def total(self, side: str, qty: int, value: Decimal, first: bool = True) -> Decimal:
        """Fees for `qty` shares worth `value`, each part rounded up to the cent once."""
        parts = [qty * self.share] + [self.order] * first
        if side == "SELL":
            parts += [value * self.sec, qty * self.taf]
        return sum((p.quantize(CENT, rounding=ROUND_UP) for p in parts), Decimal(0))


@dataclass(frozen=True)
class Fill:
    bar: datetime  # interval label: the fill happened at an unknown moment in the bar starting here
    order: int  # placement sequence number, stable across runs
    level: int | None
    side: str
    qty: int
    price: Decimal
    fee: Decimal
    cash: Decimal
    position: int
    status: str
    submitted: datetime  # exact time the order reached the broker
    eligible: datetime | None  # earliest bar start the order could use


@dataclass(frozen=True)
class Skip:
    reason: str
    bar: datetime
    order: int
    side: str
    price: Decimal | None


class ReplayBroker(FakeBroker):
    """FakeBroker with fees, the replay calendar and limit matching against bar ranges."""

    def __init__(self, clock, cash, costs, through, floor=None):
        super().__init__(clock)
        self.balance, self.costs, self.through, self.floor = cash, costs, through, floor
        self.seq = {}
        self.fills = []
        self.skipped = []  # matches the bar's range allowed but the rules below refused
        self.outside = []  # (bar, order) limit fills booked beyond the bar's range, no improvement
        self.charged = defaultdict(Decimal)  # order id -> fees charged so far
        self.value = defaultdict(Decimal)  # order id -> value filled so far
        self.cancel_asked = set()
        self.interval = None  # start of the bar being matched

    def calendar(self, day):
        return session(day)

    def expire(self):
        # DAY orders end at the scheduled close (13:00 on half days), with or without a closing bar.
        now = self.clock()
        for key, o in self.book.items():
            if o.status not in FINISHED and now >= close_at(o.created.astimezone(NY).date()):
                self.book[key] = replace(o, status="CANCELED")

    def quotes(self, symbols):
        return {s: self.prices[s] for s in symbols if s in self.prices}

    def cancel(self, key):
        self.cancel_asked.add(key)
        super().cancel(key)

    def place(self, o):
        if o.side == "BUY":
            if o.price is None:
                raise Refused("Market buys are not replayed.")
            # Reserve the price and every fee still to come, so no fill can borrow.
            live = [x for x in self.book.values() if x.side == "BUY" and x.status not in FINISHED]
            need = sum(x.remaining * x.price + self.costs.fee("BUY", x.qty, x.price)
                       - self.charged[x.id] for x in live)
            need += o.qty * o.price + self.costs.fee("BUY", o.qty, o.price)
            if need > self.balance:
                raise Refused("Not enough cash for the order and its fees.")
        super().place(o)
        self.seq[o.id] = len(self.seq) + 1

    def fill(self, key, qty, price=None):
        o = self.book[key]
        price = price or o.price or self.prices[o.symbol].last
        if self.interval is None or self.interval < o.created:
            raise ReplayError(f"Order {self.seq[key]} would fill in a bar that began before it.")
        value = self.value[key] + qty * price
        # Charge the rounded cumulative fee less what was charged, so split fills cost no more.
        fee = self.costs.total(o.side, o.filled + qty, value) - self.charged[key]
        flow = -qty * price if o.side == "BUY" else qty * price
        if self.balance + flow - fee < 0:
            raise ReplayError(f"Order {self.seq[key]} would overdraw cash.")
        super().fill(key, qty, price)
        self.balance -= fee
        self.charged[key] += fee
        self.value[key] = value
        self.fills.append(
            Fill(self.interval, self.seq[key], o.level, o.side, qty, price, fee, self.balance,
                 self.stock[o.symbol].qty, self.book[key].status, o.created,
                 next_start(o.created))
        )

    def match(self, bar: Bar) -> None:
        """Fill resting orders the bar traded through. See docs/replay.md for each refusal."""
        self.interval = bar.time
        high, low = extremes(bar)
        floor_bar = self.floor is not None and low <= self.floor
        for key, o in list(self.book.items()):
            if o.status in FINISHED:
                continue
            if o.price is None:
                slip = self.costs.slippage
                price = bar.open + slip if o.side == "BUY" else max(bar.open - slip, CENT)
            elif o.side == "BUY" and low <= o.price - self.through:
                price = o.price  # a limit never fills better than its price here
            elif o.side == "SELL" and high >= o.price + self.through:
                price = o.price
            else:
                rounded = bar.low <= o.price - self.through if o.side == "BUY" else (
                    bar.high >= o.price + self.through)
                if rounded:
                    self._skip("sub-cent trade-through", bar, key)
                continue
            if bar.time < o.created:
                self._skip("submitted after bar start", bar, key)
            elif bar.volume == 0:
                self._skip("zero volume", bar, key)
            elif o.side == "SELL" and o.price is not None and key in self.cancel_asked:
                self._skip("cancel requested", bar, key)
            elif (o.side == "SELL" and o.price is not None and floor_bar
                  and (getattr(bar, "raw_open", None) or bar.open) < o.price + self.through):
                # Only a sale at the open certainly came before the fall to the floor.
                self._skip("floor bar, sale order unknown", bar, key)
            else:
                if o.price is not None and (o.price > high if o.side == "BUY" else o.price < low):
                    self.outside.append((bar.time, self.seq[key]))
                self.fill(key, o.remaining, price)

    def _skip(self, reason, bar, key):
        o = self.book[key]
        self.skipped.append(Skip(reason, bar.time, self.seq[key], o.side, o.price))


class Replay:
    engine_type = Engine

    def __init__(self, grid: Grid, *, cash=Decimal(10000), costs=Costs(), through=CENT):
        self.grid, self.start_cash = grid, cash
        self.now = None
        self.broker = ReplayBroker(lambda: self.now, cash, costs, through, grid.floor)
        self.db = Store()
        self.engine = self.engine_type(self.broker, self.db, lambda: self.now, Event(), watchlist=False)
        self.started = False
        self.cycles = []  # one snapshot per engine cycle, for comparing runs
        self.equity = []  # (time, cash, shares, mark, equity, utilization)
        self.active = set()
        self.stopped_at = None
        self.warnings = Counter()

    def step(self, bar: Bar) -> None:
        """Close any session the bars stopped short of, match the bar, then run the engine at its
        end. The clock never runs backwards: the bar's start is only the matching interval's label."""
        start = bar.time.astimezone(UTC)
        self._close(before=start)
        self.now = start if self.now is None else max(self.now, start)
        self.broker.expire()
        self.broker.match(bar)
        end = min(bar.time + HOUR, close_at(bar.time.date())).astimezone(UTC)
        # The floor would have been seen inside the bar; the bar end shows its low instead.
        low = extremes(bar)[1]
        last = low if low <= self.grid.floor else bar.close
        if low > self.grid.floor and last <= self.grid.floor:
            last = getattr(bar, "raw_close", None) or last
        self.broker.prices[self.grid.symbol] = Quote(last, end)
        self._burst(end)
        self._mark(end, bar.close)

    def finish(self) -> None:
        """Run the last session's close, then settle the last cancellations. No new prices."""
        self._close()
        self._burst(self.now)

    def _close(self, before=None):
        """Cycle at a scheduled close that no bar end reached, so DAY orders expire that day."""
        if not self.started:
            return
        close = close_at(self.now.astimezone(NY).date()).astimezone(UTC)
        if self.now < close and (before is None or close <= before):
            self._burst(close)

    def _burst(self, base):
        for offset in BURST:
            self.now = base + offset
            if not self.started:
                self.engine.start(self.grid)
                self.started = True
            self.engine.cycle()
            self._verify()

    def _verify(self):
        e, g, b = self.engine, self.grid, self.broker
        if e.failures:
            raise ReplayError(f"Engine update failed: {e.error}")
        if e.warning:
            self.warnings[e.warning] += 1
        held = e.held
        position = b.stock.get(g.symbol, Position(0)).qty
        if position != sum(held) or not all(0 <= q <= g.shares for q in held):
            raise ReplayError(f"Broker has {position} shares, grid ledger {held}.")
        live = [o for o in self.db.orders(live=True) if o.grid_id is not None]
        for o in live:
            if o.level is None:  # a market exit sells whatever the grid holds
                wrong = o.price is not None or o.side != "SELL" or o.remaining > sum(held)
            else:
                wrong = o.price != g.lines[o.level + (o.side == "SELL")] or o.remaining > (
                    g.shares - held[o.level] if o.side == "BUY" else held[o.level]
                )
            if wrong:
                raise ReplayError(f"Order {o.id} does not match grid level {o.level}.")
        if len({o.level for o in live}) < len(live) or any(
            sum(o.side == side for o in live) > 5 for side in ("BUY", "SELL")
        ):
            raise ReplayError("Grid orders overlap or exceed five per side.")
        if e.running and (live or any(held)):
            self.active.add(self.now.astimezone(NY).date())
        if not e.running and self.stopped_at is None:
            self.stopped_at = (self.now, e.error)
        self.cycles.append((
            self.now, e.state, tuple(held), position, b.balance,
            tuple((b.seq[o.id], o.level, o.side, o.qty, o.price, o.status, o.filled)
                  for o in live),
        ))

    def _mark(self, at, price):
        shares = self.broker.stock.get(self.grid.symbol, Position(0)).qty
        value = shares * price
        equity = self.broker.balance + value
        self.equity.append((at, self.broker.balance, shares, price, equity, value / equity))


def accounts(start: Decimal, fills: list[Fill], mark: Decimal) -> dict:
    """Pair each sale with the purchase at its own level; an unlevelled sale takes the lowest."""
    lots = defaultdict(list)
    realized = fees = Decimal(0)
    cash = start
    for f in fills:
        fees += f.fee
        if f.side == "BUY":
            lots[f.level].extend([f.price] * f.qty)
            cash -= f.qty * f.price + f.fee
            continue
        cash += f.qty * f.price - f.fee
        for _ in range(f.qty):
            level = f.level if f.level is not None else min(k for k in lots if lots[k])
            realized += f.price - lots[level].pop(0)
    held = [p for prices in lots.values() for p in prices]
    unrealized = sum((mark - p for p in held), Decimal(0))
    return dict(cash=cash, shares=len(held), cost=sum(held, Decimal(0)), realized=realized,
                unrealized=unrealized, fees=fees, net=realized + unrealized - fees)


def drawdown(values: list[Decimal]) -> Decimal:
    peak, worst = values[0], Decimal(0)
    for v in values:
        peak = max(peak, v)
        worst = max(worst, (peak - v) / peak)
    return worst


def window(bars: list[Bar], warmup: int = 50):
    """Warm-up: the first `warmup` complete sessions. Evaluation: every later session."""
    by_day = defaultdict(list)
    for bar in bars:
        by_day[bar.time.date()].append(bar)
    days = sessions(bars[0].time.date(), bars[-1].time.date())
    complete = [d for d in days if [b.time for b in by_day[d]] == starts(d)]
    if len(complete) <= warmup:
        raise InputError(f"Need more than {warmup} complete sessions.")
    last_warm = complete[warmup - 1]
    return by_day, days, complete, last_warm


def baseline(path: Path, costs=Costs(), through=CENT) -> tuple[Replay, dict]:
    bars, empty = load(path)
    by_day, days, complete, last_warm = window(bars)
    close = by_day[last_warm][-1].close
    grid = fixed_grid(close)
    replay = Replay(grid, costs=costs, through=through)
    evaluation = [d for d in days if d > last_warm]
    for d in evaluation:
        for bar in by_day[d]:
            replay.step(bar)
    replay.finish()
    if any(o.grid_id is not None for o in replay.db.orders(live=True)):
        raise ReplayError("Grid orders still open after the last bar.")
    last = bars[-1]
    book = accounts(replay.start_cash, replay.broker.fills, last.close)
    equity = replay.broker.balance + book["shares"] * last.close
    if book["cash"] != replay.broker.balance or replay.start_cash + book["net"] != equity:
        raise ReplayError("Cash, inventory and profit do not reconcile.")

    full = set(complete)
    closes = Counter()
    for d in evaluation:
        if by_day[d]:
            c = by_day[d][-1].close
            side = "above" if c > grid.upper else "below" if c < grid.lower else "inside"
            closes[("verified " if d in full else "last bar ") + side] += 1
    orders = [o for o in replay.db.orders() if o.grid_id is not None]
    fills = replay.broker.fills
    moves = [abs(b.close / a.close - 1) for a, b in zip(bars, bars[1:], strict=False)]
    curve = [replay.start_cash] + [p[4] for p in replay.equity]
    held_ends = sum(p[2] > 0 for p in replay.equity)
    summary = {
        "data": {
            "file": path.name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest().upper(),
            "rows": len(bars) + len(empty),
            "priced bars": len(bars),
            "rows without prices": len(empty),
            "first bar": bars[0].time.isoformat(),
            "last bar": last.time.isoformat(),
            "sessions in calendar": len(days),
            "complete sessions": len(complete),
            "incomplete sessions": {
                d.isoformat(): [b.time.strftime("%H:%M") for b in by_day[d]]
                for d in days if d not in full and by_day[d]
            },
            "sessions without data": [d.isoformat() for d in days if not by_day[d]],
            "zero-volume bars": sum(b.volume == 0 for b in bars),
            "largest bar-to-bar close change": f"{max(moves):.2%}",
            "bar-to-bar changes over 5%": sum(m > Decimal("0.05") for m in moves),
        },
        "parameters": {
            "warm-up": f"{days[0]} to {last_warm} ({len([d for d in complete if d <= last_warm])}"
            " complete sessions)",
            "P (verified close)": f"{close} on {last_warm}",
            "evaluation": f"{evaluation[0]} to {evaluation[-1]} ({len(evaluation)} sessions)",
            "lower / upper / floor": f"{grid.lower} / {grid.upper} / {grid.floor}",
            "levels x shares": f"{grid.n} x {grid.shares}",
            "buy levels": [str(x) for x in grid.lines[:-1]],
            "cash / budget": f"{replay.start_cash} / {grid.budget}",
            "capital committed": f"{grid.cost} ({grid.cost / replay.start_cash:.2%})"
            " to fill every buy level at once; actual use is the utilization below",
            "costs": {k: str(v) for k, v in vars(costs).items()},
            "limit must trade through by": str(through),
        },
        "results": {
            "ending equity": str(equity),
            "net return": f"{equity / replay.start_cash - 1:.4%}",
            "realized P&L (gross)": str(book["realized"]),
            "unrealized P&L": str(book["unrealized"]),
            "fees": str(book["fees"]),
            "net P&L": str(book["net"]),
            "max drawdown": f"{drawdown(curve):.4%}",
            "mean capital utilization": f"{sum(p[5] for p in replay.equity) / len(replay.equity):.4%}",
            "max capital utilization": f"{max(p[5] for p in replay.equity):.4%}",
            "orders submitted": len(orders),
            "orders filled": sum(o.filled == o.qty for o in orders),
            "orders partly filled": sum(0 < o.filled < o.qty for o in orders),
            "orders unfilled": sum(o.filled == 0 for o in orders),
            "buy fills / sell fills": f"{sum(f.side == 'BUY' for f in fills)} /"
            f" {sum(f.side == 'SELL' for f in fills)}",
            "completed round trips": sum(f.qty for f in fills if f.side == "SELL"),
            "orders sent after their bar start": sum(next_start(o.created) != o.created
                                                     for o in orders),
            "matches refused": dict(Counter(s.reason for s in replay.broker.skipped)),
            "matches refused by bar": [
                f"{s.bar.isoformat()} order {s.order} {s.side} {s.price} ({s.reason})"
                for s in replay.broker.skipped
            ],
            "limit fills booked beyond the bar's range": [
                f"{t.isoformat()} order {k}" for t, k in replay.broker.outside],
            "time in market (bar ends holding shares)": f"{held_ends} of {len(replay.equity)}",
            "sessions with fills": len({f.bar.date() for f in fills}),
            "ending inventory": f"{book['shares']} shares, cost {book['cost']},"
            f" marked at {last.close} on {last.time.date()}",
            "active grid days": len(replay.active),
            "evaluation session closes vs range": dict(sorted(closes.items())),
            "grid stopped": (
                f"{replay.stopped_at[0].astimezone(NY).isoformat()} {replay.stopped_at[1]}"
                if replay.stopped_at else "never"
            ),
            "engine cycles": len(replay.cycles),
            "engine notices": dict(replay.warnings.most_common()),
        },
    }
    return replay, summary


def write_curve(fills, equity, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with (out / "fills.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["bar_start", "order", "level", "side", "qty", "price", "fee", "cash",
                    "position", "status", "submitted", "eligible_from"])
        for x in fills:
            w.writerow([x.bar.astimezone(NY).isoformat(), x.order, x.level, x.side, x.qty,
                        x.price, x.fee, x.cash, x.position, x.status,
                        x.submitted.astimezone(NY).isoformat(),
                        x.eligible.isoformat() if x.eligible else ""])
    with (out / "equity.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time", "cash", "shares", "mark", "equity", "utilization"])
        for at, *rest in equity:
            w.writerow([at.astimezone(NY).isoformat(), *rest])


def write(replay: Replay, summary: dict, out: Path) -> None:
    write_curve(replay.broker.fills, replay.equity, out)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    # Orders and engine events, numbered by database order so runs compare without random IDs.
    orders = replay.db.orders()
    number = {o.id: n for n, o in enumerate(orders, 1)}
    with (out / "orders.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["n", "level", "side", "qty", "price", "submitted", "status", "filled",
                    "average", "reason"])
        for o in orders:
            w.writerow([number[o.id], o.level, o.side, o.qty, o.price,
                        o.created.astimezone(NY).isoformat(), o.status, o.filled, o.average,
                        o.reason])
    with (out / "events.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time", "message"])
        rows = replay.db.db.execute("SELECT time, message FROM log ORDER BY rowid")
        prefix = "Cancel requested for "
        for (at, cancel), batch in groupby(rows, lambda row: (row[0], row[1].startswith(prefix))):
            # Simultaneous cancellation requests originate from an unordered set of UUIDs.
            if cancel:
                batch = sorted(batch, key=lambda row: number.get(row[1][len(prefix):-1], 0))
            for _, message in batch:
                message = re.sub(r"\b[0-9a-f]{32}\b",
                                 lambda m: f"#{number.get(m.group(), '?')}", message)
                w.writerow([datetime.fromisoformat(at).astimezone(NY).isoformat(), message])


def money(text):
    value = Decimal(text)
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError("Enter a non-negative number.")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("csv", type=Path, help="hourly bars from research/export_aapl.py")
    parser.add_argument("--out", type=Path, help="folder for summary.json, fills.csv, equity.csv")
    d = Costs()
    parser.add_argument("--order-fee", type=money, default=d.order)
    parser.add_argument("--share-fee", type=money, default=d.share)
    parser.add_argument("--sec-rate", type=money, default=d.sec)
    parser.add_argument("--taf", type=money, default=d.taf)
    parser.add_argument("--slippage", type=money, default=d.slippage)
    parser.add_argument("--through", type=money, default=CENT)
    args = parser.parse_args(argv)
    costs = Costs(args.order_fee, args.share_fee, args.sec_rate, args.taf, args.slippage)
    try:
        replay, summary = baseline(args.csv, costs, args.through)
    except InputError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    if args.out:
        write(replay, summary, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
