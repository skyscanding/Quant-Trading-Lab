"""Event-ordered forward-grading replay (W3-G1, [FABLE]).

Grades stored ``Opportunity`` records against daily bars, generalized from
``Trading_agent/backtest/replay.py`` to long+short and FX.

Entry model: an opportunity created on day D enters at the NEXT trading
day's open (no look-ahead) and keeps the alerted absolute stop/target.

Intrabar rules — explicit and conservative:
  1. adverse gap: a bar opening through the stop exits at that open
  2. favorable gap: a bar opening through the target exits at that open
  3. within a bar, STOP is checked before TARGET when both are in range
  4. neither hit within ``time_stop_days`` bars -> exit at the last close

``r_multiple`` is signed reward measured in units of initial risk
(|entry - stop|); a full stop-out is exactly -1 unless a gap made it worse.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime

from ..contracts.schemas import BacktestReport, Opportunity

log = logging.getLogger("news_agent.backtest.replay")

TIME_STOP_DAYS = 10         # bars held before a time exit
RISK_FRACTION = 0.01        # equity risked per idea on the max-dd curve


@dataclass(frozen=True)
class TradeOutcome:
    opportunity_id: str
    symbol: str
    direction: str
    preset: str
    entry: float | None
    exit_price: float | None
    exit_reason: str            # stop | target | time | open | no_data
    r_multiple: float | None
    ret_pct: float | None
    entry_date: str
    exit_date: str | None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _walk_exit(df, entry_idx: int, entry: float, stop: float, target: float,
               direction: str, time_stop: int) -> tuple[int, float, str]:
    """Walk bars from the entry bar until an exit. Returns
    (exit_idx, exit_price, reason); reason "open" if data ran out first."""
    sign = 1.0 if direction == "long" else -1.0
    last_allowed = entry_idx + time_stop - 1
    end = min(last_allowed, len(df) - 1)
    for j in range(entry_idx, end + 1):
        o = float(df.iloc[j]["open"])
        hi = float(df.iloc[j]["high"])
        lo = float(df.iloc[j]["low"])
        if sign * (o - stop) <= 0:          # adverse gap through the stop
            return j, o, "stop"
        if sign * (o - target) >= 0:        # favorable gap through the target
            return j, o, "target"
        adverse = lo if direction == "long" else hi
        favorable = hi if direction == "long" else lo
        if sign * (adverse - stop) <= 0:    # stop before target: conservative
            return j, stop, "stop"
        if sign * (favorable - target) >= 0:
            return j, target, "target"
    if end < last_allowed:                  # data ended before the time stop
        return end, float(df.iloc[end]["close"]), "open"
    return end, float(df.iloc[end]["close"]), "time"


def grade_levels(*, opportunity_id: str, symbol: str, direction: str,
                 preset: str, stop: float, target: float, bars,
                 created_at: str,
                 time_stop_days: int = TIME_STOP_DAYS) -> TradeOutcome:
    """Grade one (stop, target) pair for a symbol against its daily bars.

    Shared by :func:`grade_opportunity` and the parameter sweep (which
    re-derives levels and must not construct contract objects)."""
    def dead(reason: str) -> TradeOutcome:
        return TradeOutcome(opportunity_id, symbol, direction, preset,
                            None, None, reason, None, None, "", None)

    if bars is None or len(bars) == 0:
        return dead("no_data")
    # bar dates are exchange (ET) trading days — convert the creation stamp
    # to ET first, or a US-evening idea (00:00-05:00 UTC) enters a day late
    from ..monitor.sessions import ET
    created_dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    if created_dt.tzinfo is None:
        from datetime import timezone
        created_dt = created_dt.replace(tzinfo=timezone.utc)
    created_date = created_dt.astimezone(ET).date()
    after = bars[bars.index.date > created_date]
    if after.empty:
        return dead("no_data")

    entry_idx = len(bars) - len(after)
    entry = float(bars.iloc[entry_idx]["open"])
    risk = abs(entry - stop)
    if entry <= 0 or risk <= 0 or not math.isfinite(risk):
        return dead("no_data")

    exit_idx, exit_price, reason = _walk_exit(
        bars, entry_idx, entry, stop, target, direction, time_stop_days)
    sign = 1.0 if direction == "long" else -1.0
    r = sign * (exit_price - entry) / risk
    ret_pct = sign * (exit_price - entry) / entry * 100.0
    return TradeOutcome(
        opportunity_id=opportunity_id, symbol=symbol, direction=direction,
        preset=preset, entry=entry, exit_price=exit_price,
        exit_reason=reason, r_multiple=r, ret_pct=ret_pct,
        entry_date=str(bars.index[entry_idx].date()),
        exit_date=str(bars.index[exit_idx].date()))


def grade_opportunity(opp: Opportunity, bars, *, created_at: str,
                      time_stop_days: int = TIME_STOP_DAYS) -> TradeOutcome:
    """Grade one stored opportunity as alerted (its own stop/target)."""
    return grade_levels(
        opportunity_id=opp.id, symbol=opp.symbol, direction=opp.direction,
        preset=opp.preset, stop=opp.stop, target=opp.target, bars=bars,
        created_at=created_at, time_stop_days=time_stop_days)


def build_report(outcomes: list[TradeOutcome], *, period: str) -> BacktestReport:
    """Aggregate CLOSED outcomes into the frozen contract.

    Still-live ideas (``open``) and data drops (``no_data``) are counted but
    excluded from the stats — unresolved marks and feed failures must never
    influence the aggressiveness decisions these reports gate.
    """
    n_open = sum(1 for o in outcomes if o.exit_reason == "open")
    n_no_data = sum(1 for o in outcomes if o.exit_reason == "no_data")
    graded = [o for o in outcomes
              if o.r_multiple is not None and o.exit_reason != "open"]
    if not graded:
        return BacktestReport(period=period, n_ideas=0, hit_rate=0.0,
                              avg_rr=0.0, max_dd=0.0, per_preset={},
                              n_open=n_open, n_no_data=n_no_data)

    def stats(subset: list[TradeOutcome]) -> dict:
        rs = [o.r_multiple for o in subset]
        equity = peak = 1.0
        max_dd = 0.0
        for o in sorted(subset, key=lambda o: o.exit_date or ""):
            equity *= 1.0 + RISK_FRACTION * o.r_multiple
            peak = max(peak, equity)
            max_dd = max(max_dd, 1.0 - equity / peak)
        return {"n": len(subset),
                "hit_rate": sum(1 for r in rs if r > 0) / len(rs),
                "avg_rr": sum(rs) / len(rs),
                "max_dd": max_dd}

    top = stats(graded)
    per_preset = {p: stats([o for o in graded if o.preset == p])
                  for p in sorted({o.preset for o in graded})}
    return BacktestReport(period=period, n_ideas=top["n"],
                          hit_rate=top["hit_rate"], avg_rr=top["avg_rr"],
                          max_dd=top["max_dd"], per_preset=per_preset,
                          n_open=n_open, n_no_data=n_no_data)


def run_backtest(store, *, bars_fn=None, days: int = 30,
                 time_stop_days: int = TIME_STOP_DAYS,
                 period: str | None = None) -> BacktestReport:
    """Grade every opportunity stored in the last ``days`` and build a report.

    ``bars_fn(symbol, lookback_days)`` defaults to the real daily adapter;
    FX symbols are routed via Yahoo's ``<PAIR>=X`` convention.
    """
    from ..data.fx import is_fx_pair
    if bars_fn is None:
        from ..data.daily import get_daily_bars

        def bars_fn(symbol: str, lookback_days: int):
            return get_daily_bars(symbol, lookback_days=lookback_days)

    records = store.opportunities_since_days(days)
    frames: dict[str, object] = {}
    outcomes: list[TradeOutcome] = []
    for opp, created_at in records:
        sym = f"{opp.symbol}=X" if is_fx_pair(opp.symbol) else opp.symbol
        if sym not in frames:
            frames[sym] = bars_fn(sym, days + time_stop_days + 10)
        outcomes.append(grade_opportunity(opp, frames[sym],
                                          created_at=created_at,
                                          time_stop_days=time_stop_days))
    report = build_report(outcomes, period=period or f"last-{days}d")
    dead_symbols = sorted(s for s, f in frames.items() if f is None)
    if report.n_no_data:
        log.warning("backtest %s: %d idea(s) dropped for missing bars "
                    "(symbols with no data: %s)", report.period,
                    report.n_no_data, ", ".join(dead_symbols) or "-")
    log.info("backtest %s: %d closed idea(s) (+%d open, %d no-data), "
             "hit %.0f%%, avg RR %.2f", report.period, report.n_ideas,
             report.n_open, report.n_no_data, report.hit_rate * 100,
             report.avg_rr)
    return report
