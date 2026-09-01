"""ATR/structure-based stop-loss & take-profit (W1-C2).

Replaces fixed-percent SL/TP: stop/target distances are multiples of Wilder's
ATR(14) (see :func:`news_agent.data.daily.compute_atr`), scaled by the
aggressiveness preset. When no ATR is available the module falls back to a
preset percentage of entry, keeping the same target/stop ratio so risk-reward
is preset-invariant across both paths.

FX is generalized via pip denomination: distances are still absolute prices,
but :func:`to_pips` converts them for display/alerting (JPY-quoted pairs use
pip=0.01, everything else 0.0001).

Data problems (bad entry, level crossing zero) return ``None`` — fail-open,
the engine skips the candidate. Vocabulary errors (unknown preset/direction)
raise ``ValueError`` — those are programmer errors, not data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from ..contracts.schemas import DIRECTIONS, PRESETS

# preset -> (stop_mult, target_mult) applied to ATR
ATR_MULTS: dict[str, tuple[float, float]] = {
    "conservative": (1.0, 1.5),
    "normal": (1.5, 2.5),
    "aggressive": (2.0, 4.0),
}

# preset -> fallback stop distance as fraction of entry (no ATR available)
FALLBACK_STOP_PCT: dict[str, float] = {
    "conservative": 0.02, "normal": 0.03, "aggressive": 0.04}
FALLBACK_STOP_PCT_FX: dict[str, float] = {
    "conservative": 0.003, "normal": 0.005, "aggressive": 0.008}


@dataclass(frozen=True)
class Levels:
    stop: float
    target: float
    stop_distance: float
    target_distance: float
    source: str                     # "atr" | "fallback_pct"


def pip_size(pair: str) -> float:
    """Pip denomination for a 6-letter FX pair: 0.01 if quoted in JPY."""
    quote = (pair or "").strip().upper().replace("/", "")[3:6]
    return 0.01 if quote == "JPY" else 0.0001


def to_pips(distance: float, pair: str) -> float:
    """Express an absolute price distance in pips for ``pair``."""
    return distance / pip_size(pair)


def compute_levels(entry: float, direction: str, preset: str, *,
                   atr: float | None, asset: str) -> Levels | None:
    """Stop/target for one candidate. ``None`` when levels can't be sane."""
    if direction not in DIRECTIONS:
        raise ValueError(f"direction must be one of {DIRECTIONS}, got {direction!r}")
    if preset not in PRESETS:
        raise ValueError(f"preset must be one of {PRESETS}, got {preset!r}")
    if not isinstance(entry, (int, float)) or not math.isfinite(entry) or entry <= 0:
        return None

    stop_mult, target_mult = ATR_MULTS[preset]
    if atr is not None and math.isfinite(atr) and atr > 0:
        stop_distance = atr * stop_mult
        target_distance = atr * target_mult
        source = "atr"
    else:
        pct_table = FALLBACK_STOP_PCT_FX if asset == "fx" else FALLBACK_STOP_PCT
        stop_distance = entry * pct_table[preset]
        target_distance = stop_distance * (target_mult / stop_mult)
        source = "fallback_pct"

    if direction == "long":
        stop, target = entry - stop_distance, entry + target_distance
    else:
        stop, target = entry + stop_distance, entry - target_distance
    if stop <= 0 or target <= 0:
        return None
    return Levels(stop=stop, target=target, stop_distance=stop_distance,
                  target_distance=target_distance, source=source)
