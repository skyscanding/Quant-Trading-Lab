"""Price-context feed (W2-D2): snapshots + move detection for the monitor.

Polls last prices for the watch universe (equities via ``data.quotes``, FX —
the overnight workhorse — via ``data.fx``) and flags moves against a baseline.
Pure functions with injectable lookups; all data failures skip the symbol.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from ..data.fx import is_fx_pair
from ..models import utcnow

log = logging.getLogger("news_agent.monitor.feed")

EQUITY_MOVE_PCT = 2.0       # intraday move that co-triggers vs news
FX_MOVE_PCT = 0.5           # FX moves count much sooner

# 24/5 overnight coverage universe (plan D2): FX majors as market proxies
OVERNIGHT_FX = ("EURUSD", "USDJPY", "GBPUSD")


@dataclass(frozen=True)
class PriceSnapshot:
    symbol: str
    price: float
    asset: str                  # "equity" | "fx"
    at: str                     # ISO8601 UTC


@dataclass(frozen=True)
class Move:
    symbol: str
    asset: str
    from_price: float
    to_price: float
    pct_change: float


def snapshot_prices(symbols: list[str], *,
                    quote_fn: Callable[[str], float | None] | None = None,
                    fx_fn: Callable[[str], float | None] | None = None,
                    ) -> dict[str, PriceSnapshot]:
    """Current prices for ``symbols``; failed lookups are skipped (logged)."""
    if quote_fn is None or fx_fn is None:
        from ..data.fx import get_fx_rate
        from ..data.quotes import get_quote
        quote_fn = quote_fn or get_quote
        fx_fn = fx_fn or get_fx_rate
    now = utcnow().isoformat()
    out: dict[str, PriceSnapshot] = {}
    for raw in symbols:
        sym = (raw or "").strip().upper()
        if not sym or sym in out:
            continue
        if is_fx_pair(sym):
            price, asset = fx_fn(sym), "fx"
        else:
            price, asset = quote_fn(sym), "equity"
        if price is None or price <= 0:
            log.debug("no price for %s", sym)
            continue
        out[sym] = PriceSnapshot(symbol=sym, price=float(price), asset=asset,
                                 at=now)
    return out


def detect_moves(baseline: dict[str, float],
                 snaps: dict[str, PriceSnapshot], *,
                 equity_threshold_pct: float = EQUITY_MOVE_PCT,
                 fx_threshold_pct: float = FX_MOVE_PCT) -> list[Move]:
    """Symbols whose price moved beyond the per-asset threshold vs baseline."""
    moves: list[Move] = []
    for sym, snap in snaps.items():
        base = baseline.get(sym)
        if not base or base <= 0:
            continue
        pct = (snap.price - base) / base * 100.0
        threshold = (fx_threshold_pct if snap.asset == "fx"
                     else equity_threshold_pct)
        if abs(pct) >= threshold:
            moves.append(Move(symbol=sym, asset=snap.asset, from_price=base,
                              to_price=snap.price, pct_change=pct))
    return moves
