"""Offline entry filters and start-date checks for the Task 09 cash ledger."""
import csv
from collections import defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from hashlib import sha256

from . import history as h, selection as s, trend as t, universe as u

OUT = s.OUT.parent / "10-results"
SNAPSHOT = h.DATA.parents[1] / "state" / "task10-intervals.csv"
DIGEST = "d07aeb03c410cf039c2e08ed640a467bbb39488a0cc916a31b9865d3aa6f6aff"


def intervals():
    if sha256(SNAPSHOT.read_bytes()).hexdigest() != DIGEST:
        raise ValueError("Expected the Task 10 membership snapshot. See 10-result.md.")
    result = defaultdict(list)
    with SNAPSHOT.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            end = date.fromisoformat(row["end_date"]) if row["end_date"] else date.max
            result[row["ticker"].replace(".", "-")].append((date.fromisoformat(row["start_date"]), end))
    return result


def market_days(spy):
    days = list(spy)
    prices = list(spy.values())
    return {days[i] for i in range(199, len(days))
            if 200 * prices[i] > sum(prices[i-199:i+1])}


def screened(pools, *, market=None, membership=None):
    # Suppress only breakout flags. Holdings still need marks, splits and exits.
    result = {}
    for day, pool in pools.items():
        result[day] = pool.copy()
        for symbol, reading in pool.items():
            if not reading.breakout:
                continue
            if ((market is not None and day not in market)
                    or (membership is not None and not any(
                        start <= day < end for start, end in membership.get(symbol, ())))):
                result[day][symbol] = replace(reading, breakout=False)
    return result


def restarts(pools, spy, rule):
    dates = list(pools)
    for year in range(2016, 2024):
        i = next(i for i, d in enumerate(dates) if d.year == year)
        if not i:
            raise ValueError("Missing signal before the first execution.")
        window = {d: pools[d] for d in dates[i-1:] if d.year <= year+2}
        rows, _ = s.simulate(window, spy, rule, 5)
        yield dict(first=rows[0]["day"], last=rows[-1]["day"],
                   **t.performance(r["ret"] for r in rows))


def main():
    pools, spy = s.inputs()
    market, membership = market_days(spy), intervals()
    tags = {r["month"]: "up" if D(r["spy_pct"]) >= 4 else r["regime"]
            for r in u.read(h.OUT / "market_months.csv")}
    summary, windows, stress = [], [], []
    for universe, exclude in (("full", set()), ("ex_three", {"AMD", "NVDA", "MU"})):
        base = {d: {k: v for k, v in p.items() if k not in exclude} for d, p in pools.items()}
        for gate, panel in (("base", base), ("spy200", screened(base, market=market)),
                            ("member", screened(base, membership=membership)),
                            ("joint", screened(base, market=market, membership=membership))):
            for rule in ("both", "risk"):
                meta = dict(universe=universe, rule=rule, gate=gate)
                for bps in (5, 20):
                    rows, _ = s.simulate(panel, spy, rule, bps)
                    summary.extend(s.summarize(rows, tags, dict(**meta, bps=bps)))
                    if bps == 5 and universe == "full":
                        windows.extend(dict(**meta, **w) for w in restarts(panel, spy, rule))
                        for label, first, last in u.LONG:
                            sample = [r["ret"] for r in rows if first <= str(r["day"]) <= last]
                            stats = t.performance(sample)
                            stress.append(dict(**meta, window=label, net_pct=stats["net_pct"],
                                               dd_pct=stats["dd_pct"]))
    OUT.mkdir(exist_ok=True)
    for name, data in (("summary", summary), ("restarts", windows), ("stress", stress)):
        h.csv_out(OUT / f"{name}.csv", data)


if __name__ == "__main__":
    main()
