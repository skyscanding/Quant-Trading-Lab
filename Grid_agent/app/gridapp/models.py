from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


class Refused(Exception):
    """A definite rejection with a safe reason."""


class InvalidSymbol(Refused):
    """The snapshot request contains an unknown symbol."""


class Unclear(Exception):
    """The broker could not confirm the result."""


@dataclass(frozen=True)
class Quote:
    last: Decimal | None
    time: datetime | None
    change: Decimal | None = None
    bid: Decimal | None = None
    bid_size: int | None = None
    ask: Decimal | None = None
    ask_size: int | None = None
    stats: dict[str, Decimal | None] | None = None


@dataclass(frozen=True)
class Position:
    qty: int
    cost: Decimal | None = None
    last: Decimal | None = None
    profit: Decimal | None = None


@dataclass(frozen=True)
class Report:
    status: str
    filled: int | None = None
    average: Decimal | None = None


@dataclass(frozen=True)
class Bar:
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
