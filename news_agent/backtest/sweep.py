"""ATR-multiplier parameter sweep (W3-G2).

Re-derives stop/target for every stored opportunity that carries an ATR,
across a grid of (stop_mult, target_mult) combos, and forward-grades each
variant with the same replay rules. Pure deterministic Python — same input,
same report — feeding the autonomy controller's preset decisions.

(vectorbt was planned for this role; it drags in numba, so the research-scale
sweep stays optional. This module covers the nightly decision-grade sweep.)
"""
from __future__ import annotations

import logging

from ..signals.sltp import ATR_MULTS
from .replay import TIME_STOP_DAYS, TradeOutcome, grade_levels

log = logging.getLogger("news_agent.backtest.sweep")

# preset ladders first, then off-grid probes
DEFAULT_COMBOS: tuple[tuple[float, float], ...] = (
    ATR_MULTS["conservative"], ATR_MULTS["normal"], ATR_MULTS["aggressive"],
    (1.0, 2.0), (1.5, 3.0), (2.0, 3.0),
)


MIN_N_FOR_BEST = 5          # a combo needs a real sample to win "best"


def _stats(outcomes: list[TradeOutcome], skipped: int) -> dict:
    graded = [o.r_multiple for o in outcomes
              if o.r_multiple is not None and o.exit_reason != "open"]
    if not graded:
        return {"n": 0, "hit_rate": 0.0, "avg_rr": 0.0, "skipped": skipped}
    return {"n": len(graded),
            "hit_rate": sum(1 for r in graded if r > 0) / len(graded),
            "avg_rr": sum(graded) / len(graded),
            "skipped": skipped}


def sweep_atr_multipliers(records: list, bars_by_symbol: dict, *,
                          combos: tuple[tuple[float, float], ...] = DEFAULT_COMBOS,
                          time_stop_days: int = TIME_STOP_DAYS,
                          min_n_for_best: int = MIN_N_FOR_BEST) -> dict:
    """Grade every (opportunity, created_at) pair under each multiplier combo.

    Only opportunities with a finite ATR participate (levels are re-derived
    from ``entry_ref`` and ``atr``); the rest are counted as skipped.
    Returns ``{"combos": {label: stats}, "best": label, "skipped": n}``.
    """
    usable, skipped = [], 0
    for opp, created_at in records:
        if opp.atr is None or opp.atr <= 0:
            skipped += 1
            continue
        usable.append((opp, created_at))

    results: dict[str, dict] = {}
    for stop_mult, target_mult in combos:
        label = f"{stop_mult:g}x{target_mult:g}"
        outcomes = []
        combo_skipped = 0
        for opp, created_at in usable:
            sign = 1.0 if opp.direction == "long" else -1.0
            stop = opp.entry_ref - sign * opp.atr * stop_mult
            target = opp.entry_ref + sign * opp.atr * target_mult
            if stop <= 0 or target <= 0:
                combo_skipped += 1              # visible: combos may compare
                continue                        # on different sample sizes
            outcomes.append(grade_levels(
                opportunity_id=opp.id, symbol=opp.symbol,
                direction=opp.direction, preset=opp.preset, stop=stop,
                target=target, bars=bars_by_symbol.get(opp.symbol),
                created_at=created_at, time_stop_days=time_stop_days))
        results[label] = _stats(outcomes, combo_skipped)

    eligible = [k for k, v in results.items() if v["n"] >= min_n_for_best]
    best = (max(eligible, key=lambda k: results[k]["avg_rr"])
            if eligible else None)
    log.info("sweep over %d combo(s), %d usable idea(s), best=%s",
             len(combos), len(usable), best)
    return {"combos": results, "best": best, "skipped": skipped}
