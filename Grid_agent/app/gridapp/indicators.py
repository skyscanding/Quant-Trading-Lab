"""Chart indicators, with one output per input close."""


from datetime import date
from decimal import Decimal

from .models import Bar, Unclear
from .store import NY


def average_volume(bars: list[Bar], today: date) -> Decimal:
    volumes = [b.volume for b in bars if b.time.astimezone(NY).date() < today]
    if len(volumes) < 20:
        raise Unclear("Average volume needs 20 completed days.")
    return Decimal(sum(volumes[-20:])) / 20


def moving_average(closes, period=20):
    result = []
    total = 0.0
    for i, value in enumerate(closes):
        total += value
        if i >= period:
            total -= closes[i - period]
        result.append(total / min(i + 1, period))
    return result


def _ema(values, period):
    result = []
    for value in values:
        if result:
            value = result[-1] + (value - result[-1]) * 2 / (period + 1)
        result.append(value)
    return result


def macd(closes):
    fast, slow = _ema(closes, 12), _ema(closes, 26)
    line = [a - b for a, b in zip(fast, slow, strict=True)]
    signal = _ema(line, 9)
    return line, signal, [a - b for a, b in zip(line, signal, strict=True)]


def rsi(closes, period=14):
    result = [None] * len(closes)
    gain = loss = 0.0
    for i in range(1, len(closes)):
        delta = closes[i] - closes[i - 1]
        # Start with simple averages, then give each new change weight 1/period.
        gain += (max(delta, 0) - gain) / min(i, period)
        loss += (max(-delta, 0) - loss) / min(i, period)
        if i >= period:
            result[i] = 100 * (gain / (gain + loss)) if gain + loss else 50.0
    return result
