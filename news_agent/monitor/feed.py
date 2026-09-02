"""Price-context feed (W2-D2): snapshots + move detection for the monitor.

Polls last prices for the watch universe (equities via ``data.quotes``, FX —
the overnight workhorse — via ``data.fx``) and flags moves against a baseline.
Pure functions with injectable lookups; all data failures skip the symbol.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from ..data.fx import is_fx_pair
from ..models import utcnow

log = logging.getLogger("news_agent.monitor.feed")

EQUITY_MOVE_PCT = 2.0       # intraday move that co-triggers vs news
FX_MOVE_PCT = 0.5           # FX moves count much sooner

# 24/5 overnight coverage universe (plan D2): FX majors as market proxies
OVERNIGHT_FX = ("EURUSD", "USDJPY", "GBPUSD")


@dataclass(frozen=True)
class SnapshotBudget:
    """Bounds one snapshot pass (D16) — exhaustion is fail-open to a PARTIAL
    dict with a warning, matching the per-symbol skip behaviour below."""
    max_symbols: int | None = None          # fetch attempts, not successes
    stage_deadline_s: float | None = None   # wall budget for the whole pass


@dataclass(frozen=True)
class PriceSnapshot:
    symbol: str
    price: float
    asset: str                  # "equity" | "fx"
    at: str                     # ISO8601 UTC — stamped per successful fetch
    # additive provenance (P2 §5.4) — defaulted so positional construction in
    # existing tests keeps working (H8); populated when producers thread Quote
    as_of: str | None = None            # venue/bar time, when reported
    level: str = "unknown"              # DATA_LEVELS — kind of observation
    delay_minutes: int | None = None    # provider-declared delay
    source: str = ""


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
                    budget: SnapshotBudget | None = None,
                    now_fn: Callable[[], datetime] | None = None,
                    ) -> dict[str, PriceSnapshot]:
    """Current prices for ``symbols``; failed lookups are skipped (logged).

    ``at`` is stamped per successful fetch (D28), so a staleness guard can
    tell a fresh snapshot from one taken early in a long pass. An exhausted
    ``budget`` returns the PARTIAL dict fetched so far, with a warning.
    """
    if quote_fn is None or fx_fn is None:
        from ..data.fx import get_fx_rate
        from ..data.quotes import get_quote
        quote_fn = quote_fn or get_quote
        fx_fn = fx_fn or get_fx_rate
    now_fn = now_fn or utcnow
    started = now_fn()
    out: dict[str, PriceSnapshot] = {}
    attempts = 0
    for i, raw in enumerate(symbols):
        sym = (raw or "").strip().upper()
        if not sym or sym in out:
            continue
        if budget is not None:
            remaining = len(symbols) - i
            if (budget.max_symbols is not None
                    and attempts >= budget.max_symbols):
                log.warning("snapshot budget exhausted (max_symbols=%d): "
                            "%d symbols skipped", budget.max_symbols, remaining)
                break
            if (budget.stage_deadline_s is not None
                    and (now_fn() - started).total_seconds()
                    > budget.stage_deadline_s):
                log.warning("snapshot budget exhausted (deadline %.0fs): "
                            "%d symbols skipped",
                            budget.stage_deadline_s, remaining)
                break
        attempts += 1
        if is_fx_pair(sym):
            price, asset = fx_fn(sym), "fx"
        else:
            price, asset = quote_fn(sym), "equity"
        if price is None or price <= 0:
            log.debug("no price for %s", sym)
            continue
        out[sym] = PriceSnapshot(symbol=sym, price=float(price), asset=asset,
                                 at=now_fn().isoformat())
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
