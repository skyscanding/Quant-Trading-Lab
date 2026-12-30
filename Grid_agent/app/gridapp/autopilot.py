"""Untrusted decisions in, JSON-ready market facts out. No trading or I/O."""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite

from .grid import CENT, InputError, check_symbol
from .indicators import average_volume, macd, moving_average, rsi
from .models import Bar, Quote, Unclear


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    symbol: str | None = None
    lower: Decimal | None = None
    upper: Decimal | None = None
    levels: int | None = None
    shares: int | None = None
    floor: Decimal | None = None


def _unique(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def parse(text: str) -> Decision:
    try:
        obj = json.loads(text, parse_float=Decimal, object_pairs_hook=_unique)
        if not isinstance(obj, dict) or obj["action"] not in ("HOLD", "EXIT", "START"):
            raise ValueError
        if not isinstance(obj["reason"], str):
            raise ValueError
        obj["reason"] = "".join(c for c in obj["reason"] if c.isprintable()).strip()[:200]
        if not obj["reason"]:
            raise ValueError
        fields = {"action", "reason"}
        if obj["action"] == "START":
            fields.update(("symbol", "levels", "shares", "lower", "upper", "floor"))
            check_symbol(obj["symbol"])
            for name in ("levels", "shares"):
                if type(obj[name]) is not int or abs(obj[name]) >= 2**63:
                    raise ValueError
            for name in ("lower", "upper", "floor"):
                if type(obj[name]) not in (Decimal, int):
                    raise ValueError
                value = Decimal(obj[name])
                if not value.is_finite() or abs(value.adjusted()) > 25:
                    raise ValueError
                obj[name] = value.quantize(CENT, rounding=ROUND_HALF_UP)
        # Models add unused fields. Dropping them keeps a valid EXIT from being lost.
        return Decision(**{name: obj[name] for name in fields})
    except (ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
        pass
    raise InputError("DeepSeek gave an invalid decision.")


def rounded(value: Decimal | float | None, digits: int = 4) -> float | None:
    if value is None or not isfinite(value):
        return None
    return round(float(value), digits)


def _series(bars: list[Bar]) -> dict:
    closes = [float(b.close) for b in bars]
    values = macd(closes)
    ranges = [(b.high - b.low) * 100 / b.close for b in bars[-14:] if b.close > 0]
    return dict(
        average_20=rounded(moving_average(closes)[-1]) if len(bars) >= 20 else None,
        macd={
            name: dict(latest=rounded(series[-1]), previous=rounded(series[-2]) if len(bars) > 1 else None)
            for name, series in zip(("line", "signal", "histogram"), values, strict=True)
        },
        rsi_14=rounded(rsi(closes)[-1], 2),
        average_range_pct_14=rounded(sum(ranges) / 14) if len(ranges) == 14 else None,
        closes=[rounded(c) for c in closes[-20:]],
    )


def _distribution(bars: list[Bar], last: Decimal | None) -> dict | None:
    points = [((b.high + b.low + b.close) / 3, b.volume) for b in bars]
    total = sum(v for _, v in points)
    if not total:
        return None
    low, high = min(points)[0], max(points)[0]
    buckets = [0] * 10
    for price, volume in points:
        index = int((price - low) * 10 / (high - low)) if high > low else 0
        buckets[min(index, 9)] += volume
    return dict(
        average=rounded(sum(p*v for p, v in points) / total),
        below_last_pct=round(sum(v for p, v in points if p < last) * 100 / total, 2)
        if last is not None else None,
        low=rounded(low), high=rounded(high),
        volume_pct=[round(v * 100 / total, 2) for v in buckets],
    )


def _flow(rows: list | None) -> list | None:
    try:
        result = []
        for row in rows[-5:]:
            day = date.fromisoformat(row["date"])
            net = {
                size: rounded(Decimal(row[size + "_in"]) - Decimal(row[size + "_out"]), 2)
                for size in ("large", "medium", "small")
            }
            result.append(dict(date=day.isoformat(), **net))
        return result or None
    except (ValueError, TypeError, KeyError, ArithmeticError):
        return None


def _earnings(rows: list | None, today: date) -> str | None:
    dates = []
    for row in rows if isinstance(rows, list) else []:
        try:
            day = date.fromisoformat(row["expected_publish_date"])
            if day >= today:
                dates.append(day)
        except (KeyError, ValueError, TypeError):
            continue
    return min(dates).isoformat() if dates else None


def symbol_facts(quote: Quote, five: list[Bar], daily: list[Bar], today: date,
                 flow: list | None = None, earnings: list | None = None,
                 depth: dict | None = None) -> dict:
    days = _series(daily)
    try:
        volume = average_volume(daily, today)
    except Unclear:
        volume = None
    days.update(
        average_volume_20=rounded(volume, 2),
        high_20=rounded(max(b.high for b in daily[-20:])) if len(daily) >= 20 else None,
        low_20=rounded(min(b.low for b in daily[-20:])) if len(daily) >= 20 else None,
    )
    return dict(
        last=rounded(quote.last), change_ratio=rounded(quote.change, 6),
        bid=rounded(quote.bid), bid_size=quote.bid_size, ask=rounded(quote.ask), ask_size=quote.ask_size,
        stats={k: rounded(v, 6) for k, v in (quote.stats or {}).items()},
        five_minute=_series(five), daily=days,
        estimated_cost_distribution=_distribution(daily, quote.last),
        capital_flow=_flow(flow), next_earnings=_earnings(earnings, today), order_book=depth,
    )
