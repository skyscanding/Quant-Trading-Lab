import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from functools import cached_property

CENT = Decimal("0.01")
FINISHED = {"FILLED", "CANCELED", "FAILED"}


class InputError(ValueError):
    """A validation message safe to show in the window."""


def check_symbol(symbol):
    if not re.fullmatch(r"[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z])?", symbol):
        raise InputError("Enter a US stock or ETF symbol.")


@dataclass(frozen=True)
class Grid:
    symbol: str
    lower: Decimal
    upper: Decimal
    n: int
    shares: int
    budget: Decimal
    floor: Decimal
    sell_floor: bool

    @cached_property
    def lines(self):
        return tuple(
            (self.lower * (self.upper / self.lower) ** (Decimal(i) / self.n)).quantize(
                CENT, rounding=ROUND_HALF_UP
            )
            for i in range(self.n + 1)
        )

    @property
    def cost(self):
        return sum(self.lines[:-1]) * self.shares

    @property
    def step(self):
        return ((self.upper / self.lower) ** (Decimal(1) / self.n) - 1) * 100

    @property
    def profits(self):
        return tuple(
            (b - a) * self.shares for a, b in zip(self.lines[:-1], self.lines[1:], strict=True)
        )

    def validate(self, cash):
        check_symbol(self.symbol)
        for value in (self.lower, self.upper, self.floor, self.budget, cash):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise InputError("Enter a valid number for each price and amount.")
        if self.lower < 1:
            raise InputError("Lower price must be at least $1.")
        if self.upper <= self.lower:
            raise InputError("Upper price must exceed the lower price.")
        if type(self.n) is not int or not 2 <= self.n <= 50:
            raise InputError("Choose 2 to 50 levels.")
        if type(self.shares) is not int or self.shares < 1:
            raise InputError("Enter whole shares, at least one per level.")
        if len(set(self.lines)) != self.n + 1:
            raise InputError("Widen the range so levels differ by at least one cent.")
        if not 0 < self.floor < self.lower:
            raise InputError("Floor must be above zero and below the lower price.")
        if self.cost > self.budget:
            raise InputError(f"Budget must cover ${self.cost:,.2f}.")
        if self.budget > cash:
            raise InputError("Budget exceeds settled USD cash.")


@dataclass(frozen=True)
class Order:
    id: str
    symbol: str
    side: str
    qty: int
    price: Decimal | None
    grid_id: int | None = None
    level: int | None = None
    status: str = "NEW"
    filled: int = 0
    average: Decimal | None = None
    created: datetime | None = None
    reason: str = ""

    @property
    def remaining(self):
        return self.qty - self.filled


def crosses(symbol, side, price, live):
    for other in live:
        if other.symbol != symbol or other.side == side:
            continue
        if price is None or other.price is None:
            return True
        if price >= other.price if side == "BUY" else price <= other.price:
            return True
    return False


def wanted(grid, last, held, live):
    busy = {o.level for o in live}
    for side in ("SELL", "BUY"):
        slots = 5 - sum(o.side == side for o in live)
        choices = []
        for k, qty in enumerate(held):
            if k in busy or bool(qty) != (side == "SELL"):
                continue
            price = grid.lines[k + bool(qty)]
            if qty or price < last:
                choices.append((k, side, qty or grid.shares, price))
        yield from sorted(choices, key=lambda item: abs(item[3] - last))[: max(0, slots)]
