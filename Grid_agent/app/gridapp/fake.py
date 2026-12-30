from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from .grid import FINISHED
from .store import NY
from .models import Bar, Position, Quote, Refused, Report, Unclear


class FakeBroker:
    def __init__(self, clock):
        self.clock = clock
        self.balance = Decimal(100000)
        self.book = {}
        self.stock = {}
        self.prices = {}
        self.fail = None
        self.delay_cancel = False
        self.tick = 0
        self.days = {}
        self.delayed = {}

    def delay(self, *feeds):
        for name in feeds:
            self.delayed[name] = {
                "positions": self.stock,
                "cash": self.balance,
                "list": self.book,
                "detail": self.book,
            }[name]
            if name != "cash":
                self.delayed[name] = self.delayed[name].copy()

    def release(self, *feeds):
        for name in feeds:
            self.delayed.pop(name, None)

    def expire(self):
        now = self.clock().astimezone(NY)
        for key, o in self.book.items():
            if o.status in FINISHED:
                continue
            day = o.created.astimezone(NY).date()
            close = 13 if self.days.get(day) == "HALF_DAY" else 16
            if day < now.date() or now.hour >= close:
                self.book[key] = replace(o, status="CANCELED")

    def cash(self):
        return self.delayed.get("cash", self.balance)

    def positions(self):
        return self.delayed.get("positions", self.stock).copy()

    def calendar(self, day):
        return self.days.get(day, "FULL_DAY" if day.weekday() < 5 else None)

    def quotes(self, symbols):
        if self.tick:
            for symbol in symbols:
                if symbol not in self.prices:
                    self.set_price(symbol, self._base(symbol))
        return {s: self.prices[s] for s in symbols if s in self.prices}

    def preview(self, o):
        return f"Order value ${o.price * o.qty:,.2f}. No demo fees."

    def place(self, o):
        mode, self.fail = self.fail, None
        if mode == "refused" or o.id in self.book:
            raise Refused("Order refused by the demo broker.")
        if mode != "lost":
            self.book[o.id] = replace(o, status="SUBMITTED", created=o.created or self.clock())
        if mode in ("unclear", "lost"):
            raise Unclear("Send was not confirmed.")

    def detail(self, key):
        self.expire()
        o = self.delayed.get("detail", self.book).get(key)
        return Report(o.status, o.filled, o.average) if o else None

    def open_orders(self):
        self.expire()
        return {
            key: Report(o.status, o.filled, o.average)
            for key, o in self.delayed.get("list", self.book).items()
            if o.status not in FINISHED
        }

    def cancel(self, key):
        if not self.delay_cancel and key in self.book and self.book[key].status not in FINISHED:
            self.book[key] = replace(self.book[key], status="CANCELED")

    def fill(self, key, qty, price=None):
        o = self.book[key]
        if o.status in FINISHED or not 0 < qty <= o.remaining:
            raise ValueError("Invalid fill.")
        price = price or o.price or self.prices[o.symbol].last
        old = self.stock.get(o.symbol, Position(0))
        delta = qty if o.side == "BUY" else -qty
        count = old.qty + delta
        if count < 0:
            raise ValueError("Not enough shares.")
        cost = old.cost or price
        if delta > 0:
            cost = (cost * old.qty + price * qty) / count
        self.stock[o.symbol] = Position(count, cost, price, (price - cost) * count)
        self.balance -= delta * price
        avg = ((o.average or 0) * o.filled + price * qty) / (o.filled + qty)
        self.book[key] = replace(
            o,
            filled=o.filled + qty,
            average=avg,
            status="FILLED" if qty == o.remaining else "PARTIAL_FILLED",
        )

    def set_price(self, symbol, price):
        spread = Decimal("0.02")
        base = self._base(symbol)
        self.prices[symbol] = Quote(
            price, self.clock(), price / base - 1, price - spread, 120, price + spread, 85,
            stats={
                "open": base, "high": max(base + 4, price), "low": min(base - 4, price),
                "pre_close": base, "volume": Decimal(146210000 + self.tick * 1000),
                "turnover": Decimal("0.0097"), "fifty_two_wk_high": base * Decimal("1.18"),
                "fifty_two_wk_low": base * Decimal("0.72"), "market_value": price * 15_000_000_000,
                "pe_ratio": Decimal("28.46"), "yield": Decimal("0.003198"),
            },
        )
        self.expire()
        for key, o in self.book.items():
            if o.status in FINISHED:
                continue
            if o.symbol == symbol and (
                o.price is None or (price <= o.price if o.side == "BUY" else price >= o.price)
            ):
                self.fill(key, o.remaining, price)
        if symbol in self.stock:
            p = self.stock[symbol]
            self.stock[symbol] = replace(p, last=price, profit=(price - p.cost) * p.qty)

    def _base(self, symbol):
        return Decimal(
            {"SPY": 586, "KO": 65, "QQQ": 499, "MSFT": 418, "TSLA": 257}.get(symbol, 100)
        )

    def advance(self, symbols):
        self.tick += 1
        for i, s in enumerate(symbols):
            offset = (0, -1, -3, -4, -2, 0, 2, 4, 3, 1)[(self.tick - 1 + i) % 10]
            self.set_price(s, self._base(s) + offset)

    def bars(self, symbol, interval):
        step = timedelta(minutes={"M1": 1, "M5": 5, "M60": 60, "D": 1440}[interval])
        now = self.clock()
        base = self._base(symbol)
        start = base
        bars = []
        for i in range(200):
            t = i + self.tick
            close = base + Decimal(abs(t % 40 - 20) - 10) / 3 + Decimal(t * t % 23 - 11) / 12
            if i == 199 and symbol in self.prices:
                close = self.prices[symbol].last
            wick = Decimal(2 + t % 6) / 10
            bars.append(
                Bar(
                    now - step * (199 - i),
                    start,
                    max(start, close) + wick,
                    min(start, close) - wick,
                    close,
                    (2000 + t**3 % 8000) * (25000 if interval == "D" else 1),
                )
            )
            start = close
        return bars

    def capital_flow(self, symbol: str) -> list[dict]:
        return []

    def earnings(self, symbol: str) -> list[dict]:
        return []

    def depth(self, symbol: str) -> dict | None:
        return None
