"""Task 07. Offline downside band on exactly the Task 06 stock windows."""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from decimal import Decimal as D, ROUND_HALF_UP

from . import comparison as cmp
from . import history as h
from . import replay as rp
from . import universe as u

OUT = u.OUT.parent / "07-results"


def bounds(opening, prior_close, moves):
    if len(moves) != 14 or None in moves:
        return None
    width = sum(moves) / 14
    return min(opening, prior_close) * (1 - width), max(opening, prior_close) * (1 + width)


def gate(bars, prior, t, previous_close):
    """Use full hours only. The final half hour cannot open another DAY order."""
    opening = bars[t.replace(hour=9, minute=30)]
    if not bars[t].volume or not opening.volume:
        return "missing"
    moves = []
    for d in prior:
        at = t.replace(year=d.year, month=d.month, day=d.day)
        first = bars.get(at.replace(hour=9, minute=30))
        end = bars.get(at)
        if not first or not first.volume or not end or not end.volume or at + rp.HOUR > rp.close_at(d):
            return "missing"
        moves.append(abs((end.raw_close or end.close) / (first.raw_open or first.open) - 1))
    limits = bounds(opening.raw_open or opening.open, previous_close, moves)
    if limits is None:
        return "missing"
    return "below" if (bars[t].raw_close or bars[t].close) < limits[0] else "allow"


def run(symbol):
    base = u.read(u.OUT / "by_symbol" / f"{symbol}.csv")
    daily = {date.fromisoformat(r["date"]): (rp.raw(r["close"]), rp.raw(r["scale"]))
             for r in u.read(u.DATA / f"{symbol}_daily.csv")}
    bars = h.indexed(u.DATA / f"{symbol}.csv")
    calendar = list(h.daily()[1])
    results = []
    for row in base:
        if row["strategy"] != "A":
            continue
        days = rp.sessions(date.fromisoformat(row["first"]), date.fromisoformat(row["last"]))
        start = calendar.index(days[0])
        scale = daily[days[0]][1]
        anchor = (daily[calendar[start - 1]][0] * scale).quantize(rp.CENT, rounding=ROUND_HALF_UP)
        if anchor != D(row["anchor"]):
            raise rp.ReplayError("Baseline anchor changed.")
        study = cmp.Study(rp.fixed_grid(anchor, symbol))
        counts = Counter()
        for i, d in enumerate(days, start):
            prior = calendar[i-14:i]
            previous = daily[prior[-1]][0] * scale
            for t in rp.starts(d):
                if t + rp.HOUR < rp.close_at(d):
                    reason = gate(bars, prior, t, previous)
                    counts[reason] += 1
                    # Study.step matches resting orders before the engine sees this flag.
                    study.engine.blocked = reason != "allow"
                study.step(bars[t])
        study.finish()
        if (study.db.orders(live=True) or study.engine.cancelling
                or any(not m.startswith("Waiting up to 60 seconds") for m in study.warnings)
                or (study.stopped_at and "reached the floor" not in study.stopped_at[1])):
            raise rp.ReplayError(f"Unexpected stop or warning for {symbol} {row['window']}.")
        fills = study.broker.fills
        cash = study.start_cash
        book = rp.accounts(cash, fills, bars[t].close)
        end = study.equity[-1]
        if (book["cash"], book["shares"], book["net"] + cash) != (end[1], end[2], end[4]):
            raise rp.ReplayError("Band account mismatch.")
        stats = cmp.periods(days, study.equity, fills, cash, study)["full"]
        results.append(dict(symbol=symbol, window=row["window"], regime=row["regime"],
                            strategy="E", stop=bool(study.stopped_at), below=counts["below"],
                            missing=counts["missing"], allow=counts["allow"],
                            realized=book["realized"], unrealized=book["unrealized"],
                            **{k: round(stats[k], 7) if isinstance(stats[k], D) else stats[k]
                               for k in ("net", "return_pct", "drawdown_pct", "fees", "mean_use_pct",
                                         "orders", "fills", "turnover", "end_shares")}))
        study.db.db.close()
    return results


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    with ProcessPoolExecutor(max_workers=8) as pool:
        rows = []
        for batch in pool.map(run, u.SYMBOLS):
            rows.extend(batch)
            print(batch[0]["symbol"], len(rows), flush=True)
    h.csv_out(OUT / "band.csv", rows)
