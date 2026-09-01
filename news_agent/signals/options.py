"""Options mapping v1 (W1-C4): thesis-on-underlying -> advisory contract CLASS.

No live chain data (full chains need a paid OPRA feed — deferred), so this
maps direction + preset + conviction onto a deterministic *class* suggestion:
call/put, an expiry bucket, and a moneyness bucket. It is an advisory field on
``Opportunity`` (``option_hint``), never a tradable contract.
"""
from __future__ import annotations

from ..contracts.schemas import PRESETS

MIN_SCORE_FOR_HINT = 0.5            # only high-conviction ideas get a hint

# preset -> (expiry bucket, moneyness bucket): conservative buys time + delta,
# aggressive buys leverage.
_PRESET_BUCKETS: dict[str, tuple[str, str]] = {
    "conservative": ("1-3m", "ITM"),
    "normal": ("2-6w", "ATM"),
    "aggressive": ("1-2w", "OTM"),
}


def option_hint(direction: str, preset: str, asset: str,
                score: float) -> dict | None:
    """Advisory option-class hint, or ``None`` when not applicable.

    Only equity/ETF underlyings map to listed options here; FX ideas and
    below-threshold scores yield no hint.
    """
    if asset not in ("equity", "etf") or preset not in PRESETS:
        return None
    if not isinstance(score, (int, float)) or score < MIN_SCORE_FOR_HINT:
        return None
    expiry, moneyness = _PRESET_BUCKETS[preset]
    return {"class": "call" if direction == "long" else "put",
            "expiry_bucket": expiry, "moneyness": moneyness,
            "note": "advisory class only; no live chain data"}
