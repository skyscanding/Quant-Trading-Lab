"""Hard decision firewall (W1-C3) — the only factory for ``Opportunity``.

Ported in spirit from ``Trading_agent/risk/firewall.py`` / ai_qt_stock's
hard_decision_firewall, adapted to the alerts-only news agent:

- Input is a :class:`Candidate` from the signal engine, never an LLM payload.
- Output feeds an ALERT, never an order.
- **Non-bypassable**: this module is the only place in the package allowed to
  construct :class:`~news_agent.contracts.schemas.Opportunity` (enforced by a
  grep-level test). Every candidate either becomes an Opportunity — possibly
  with clamped levels — or is vetoed with recorded reason codes.
- **Pure-deterministic**: no I/O, no clock, no randomness; same candidate in,
  same decision out. The bounds below are class constants on purpose — no
  config path can widen them (W3's guard.py formalizes this further).
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from ..contracts.schemas import ASSET_CLASSES, DIRECTIONS, PRESETS, Opportunity


@dataclass(frozen=True)
class Candidate:
    """The signal engine's proposal — pre-firewall, deliberately NOT a contract."""
    symbol: str
    asset: str                      # equity | etf | fx | option
    direction: str                  # long | short
    entry_ref: float
    stop: float
    target: float
    atr: float | None
    score: float                    # 0..1
    thesis: str
    news_ids: tuple[str, ...]
    preset: str                     # conservative | normal | aggressive
    option_hint: dict | None = None
    levels_source: str = "atr"      # "atr" | "fallback_pct"
    # entry-price provenance, threaded from the engine's Quote (P2-4)
    entry_as_of: str | None = None
    entry_level: str = "unknown"
    entry_source: str = ""

    def __post_init__(self) -> None:
        if self.direction not in DIRECTIONS:
            raise ValueError(f"direction must be one of {DIRECTIONS}")
        if self.asset not in ASSET_CLASSES:
            raise ValueError(f"asset must be one of {ASSET_CLASSES}")
        if self.preset not in PRESETS:
            raise ValueError(f"preset must be one of {PRESETS}")


@dataclass(frozen=True)
class Decision:
    """vet() outcome: an Opportunity (pass/clamped) or a recorded veto."""
    opportunity: Opportunity | None
    verdict: str                    # "pass" | "clamped:<codes>" | "veto:<codes>"
    codes: tuple[str, ...]
    symbol: str
    detail: str = ""

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "verdict": self.verdict,
                "codes": list(self.codes), "detail": self.detail}


class Firewall:
    """Every candidate passes through :meth:`vet`; every veto carries codes."""

    # Hard bounds — deliberately not constructor-configurable.
    STOP_PCT_BOUNDS: dict[str, tuple[float, float]] = {
        "equity": (0.005, 0.10),
        "etf": (0.005, 0.10),
        "option": (0.005, 0.10),    # bounds apply to the underlying reference
        "fx": (0.001, 0.03),
    }
    RR_BOUNDS: tuple[float, float] = (1.0, 5.0)     # target_distance / stop_distance
    MIN_SCORE_LONG: float = 0.35
    MIN_SCORE_SHORT: float = 0.45   # shorts earn a higher conviction floor

    def vet(self, cand: Candidate) -> Decision:
        veto: list[str] = []
        details: list[str] = []

        symbol = (cand.symbol or "").strip().upper()
        if not symbol:
            veto.append("BAD_SYMBOL")
            details.append("blank symbol")

        entry = cand.entry_ref
        entry_ok = isinstance(entry, (int, float)) and math.isfinite(entry) and entry > 0
        if not entry_ok:
            veto.append("BAD_PRICE")
            details.append(f"entry_ref={entry!r}")

        levels_ok = (math.isfinite(cand.stop) and math.isfinite(cand.target)
                     and cand.stop > 0 and cand.target > 0)
        if entry_ok and levels_ok:
            if cand.direction == "long":
                levels_ok = cand.stop < entry < cand.target
            else:
                levels_ok = cand.target < entry < cand.stop
        if not levels_ok:
            veto.append("BAD_LEVELS")
            details.append(f"stop={cand.stop!r} target={cand.target!r}")

        floor = (self.MIN_SCORE_SHORT if cand.direction == "short"
                 else self.MIN_SCORE_LONG)
        score_ok = (isinstance(cand.score, (int, float))
                    and math.isfinite(cand.score) and 0.0 <= cand.score <= 1.0)
        if not score_ok:
            veto.append("BAD_SCORE")
            details.append(f"score={cand.score!r} outside [0, 1]")
        elif cand.score < floor:
            veto.append("LOW_SCORE")
            details.append(f"score={cand.score!r} < {floor}")

        if not cand.news_ids:
            veto.append("NO_EVIDENCE")
            details.append("no news_ids")

        if veto:
            return Decision(opportunity=None, verdict="veto:" + "+".join(veto),
                            codes=tuple(veto), symbol=symbol or cand.symbol,
                            detail="; ".join(details))

        # ---- clamps (stop distance first, then risk-reward) ----
        codes: list[str] = []
        sign = 1.0 if cand.direction == "long" else -1.0
        stop_distance = abs(entry - cand.stop)
        target_distance = abs(cand.target - entry)

        min_pct, max_pct = self.STOP_PCT_BOUNDS[cand.asset]
        lo, hi = entry * min_pct, entry * max_pct
        if not (lo <= stop_distance <= hi):
            clamped = min(hi, max(lo, stop_distance))
            details.append(f"stop distance {stop_distance:.6g} -> {clamped:.6g}")
            stop_distance = clamped
            codes.append("STOP_CLAMPED")

        if stop_distance <= 0:      # defense-in-depth: float underflow on a
            return Decision(         # denormal entry can zero the clamp bounds
                opportunity=None, verdict="veto:BAD_LEVELS",
                codes=("BAD_LEVELS",), symbol=symbol,
                detail="stop distance collapsed to zero")

        rr = target_distance / stop_distance
        rr_lo, rr_hi = self.RR_BOUNDS
        if not (rr_lo <= rr <= rr_hi):
            clamped_rr = min(rr_hi, max(rr_lo, rr))
            details.append(f"RR {rr:.3g} -> {clamped_rr:.3g}")
            target_distance = stop_distance * clamped_rr
            codes.append("RR_CLAMPED")

        stop = entry - sign * stop_distance
        target = entry + sign * target_distance
        verdict = "pass" if not codes else "clamped:" + "+".join(codes)

        # atr is advisory metadata: a non-finite value from an injected atr_fn
        # must not reach the contract (json.dumps would emit invalid NaN).
        atr = (cand.atr if cand.atr is not None
               and isinstance(cand.atr, (int, float))
               and math.isfinite(cand.atr) else None)

        opp = Opportunity(
            id=self._make_id(symbol, cand.direction, cand.news_ids),
            asset=cand.asset, symbol=symbol, direction=cand.direction,
            entry_ref=entry, stop=stop, target=target, atr=atr,
            score=cand.score, thesis=cand.thesis, news_ids=tuple(cand.news_ids),
            firewall=verdict, preset=cand.preset, option_hint=cand.option_hint,
            entry_as_of=cand.entry_as_of, entry_level=cand.entry_level,
            entry_source=cand.entry_source, levels_source=cand.levels_source,
            firewall_codes=tuple(codes))
        return Decision(opportunity=opp, verdict=verdict, codes=tuple(codes),
                        symbol=symbol, detail="; ".join(details))

    @staticmethod
    def _make_id(symbol: str, direction: str, news_ids: tuple[str, ...]) -> str:
        digest = hashlib.sha1(
            f"{symbol}|{direction}|{','.join(sorted(news_ids))}".encode()
        ).hexdigest()[:12]
        return f"{symbol.lower()}-{direction}-{digest}"
