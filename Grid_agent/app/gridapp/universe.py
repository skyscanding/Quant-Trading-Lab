"""Offline Task 06. Compare requested stocks using the existing Task 05 SPY windows."""

import argparse
import csv
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from decimal import Decimal as D, ROUND_HALF_UP
from statistics import mean, median

from . import history as h
from . import replay as rp

SYMBOLS = ("AMD GOOGL AMZN QCOM NVDA MU INTC AVGO CRML USAR PAAS HL B AEM NEM NET ARM "
           "SMCI CAT GEV ETN BRK-B JNJ ABBV ED PEP T VZ PFE MO").split()
DATA = h.DATA.parent / "universe"
OUT = h.OUT.parent / "06-results"
LONG = [("2018-Q4", "2018-10-01", "2018-12-31"),
        ("2020-crash", "2020-02-01", "2020-03-31"),
        ("2022-year", "2022-01-01", "2022-12-31"),
        ("2025-spring", "2025-02-01", "2025-04-30"),
        ("2026-carry", "2026-02-01", "2026-10-31")]


def read(path):
    with path.open(encoding="ascii", newline="") as f:
        return list(csv.DictReader(f))


def windows():
    for row in read(h.OUT / "market_months.csv"):
        if row["month"] >= "2016" and row["regime"] != "other":
            yield row["month"], row["regime"], rp.sessions(
                date.fromisoformat(row["first"]), date.fromisoformat(row["last"]))
    for label, first, last in LONG:
        yield label, "continuous", rp.sessions(date.fromisoformat(first), date.fromisoformat(last))


def coverage(days, previous, daily, bars):
    if len(previous) != 50 or any(d not in daily for d in previous):
        return "warmup"
    if any(d not in daily for d in days):
        return "daily_gap"
    scale = daily[previous[-1]][1]
    if any(daily[d][1] != scale for d in days):
        return "corporate_action"
    if any(t not in bars for d in days for t in rp.starts(d)):
        return "hourly_gap"
    anchor = (daily[previous[-1]][0] * scale).quantize(rp.CENT, rounding=ROUND_HALF_UP)
    grid = rp.fixed_grid(anchor)
    if grid.cost > grid.budget:
        return "grid_budget"
    if grid.lower < 1 or len(set(grid.lines)) != 11:
        return "price_limits"
    entry = bars[rp.starts(days[0])[1]]
    qty = int((D(10000) - D(".01")) // entry.open)
    if not qty or entry.volume < qty:
        return "entry_volume"
    return "ready"


def run(symbol):
    daily = {date.fromisoformat(r["date"]): (rp.raw(r["close"]), rp.raw(r["scale"]))
             for r in read(DATA / f"{symbol}_daily.csv")}
    quality = {date.fromisoformat(r["date"]): r for r in read(DATA / f"{symbol}_audit.csv")}
    bars = h.indexed(DATA / f"{symbol}.csv")
    _, spy = h.daily()
    calendar = list(spy)
    results, checks = [], []
    for label, kind, days in windows():
        i = calendar.index(days[0])
        prior = calendar[i-50:i]
        status = coverage(days, prior, daily, bars)
        checks.append(dict(symbol=symbol, window=label, regime=kind, status=status))
        if status != "ready":
            continue
        close = {d: daily[d][0] for d in prior + days}
        scale = daily[days[0]][1]
        meta = dict(symbol=symbol, regime=kind, zero=sum(int(quality[d]["zero"]) for d in days),
                    partial=sum(int(quality[d]["partial"]) for d in days),
                    archive=sum(int(quality[d]["archive"]) for d in days),
                    range_flags=sum(D(quality[d]["range_diff_pct"]) > 1 for d in days),
                    stock_pct=round((close[days[-1]]/close[prior[-1]] - 1)*100, 6))
        rows = h.simulate(label, days, bars, close, spy, symbol=symbol, scale=scale)
        results.extend(dict(**meta, **row) for row in rows)
    h.csv_out(OUT / "by_symbol" / f"{symbol}.csv", results)
    h.csv_out(OUT / "by_symbol" / f"{symbol}_coverage.csv", checks)
    return symbol, len(results)//4


def measures(group):
    returns = [D(r["return_pct"]) for r in group]
    return dict(samples=len(group), avg_pct=round(mean(returns), 5),
                median_pct=median(returns), worst_pct=min(returns),
                winners=sum(v > 0 for v in returns), losers=sum(v < 0 for v in returns),
                avg_dd_pct=round(mean(D(r["drawdown_pct"]) for r in group), 5),
                avg_use_pct=round(mean(D(r["mean_use_pct"]) for r in group), 5),
                stops=sum(bool(r["stop"]) for r in group),
                no_fills=sum(not int(r["fills"]) for r in group),
                realized_less_fees=sum(D(r["realized"])-D(r["fees"]) for r in group),
                unrealized=sum(D(r["unrealized"]) for r in group))


def summarize():
    directory = OUT / "by_symbol"
    checks = [r for s in SYMBOLS for r in read(directory / f"{s}_coverage.csv")]
    results = [r for s in SYMBOLS for r in read(directory / f"{s}.csv")]
    ready = {(r["symbol"], r["window"]) for r in checks if r["status"] == "ready"}
    keys = {(r["symbol"], r["window"], r["strategy"]) for r in results}
    if len(keys) != len(results) or keys != {(s, w, v) for s, w in ready for v in "ABCD"}:
        raise rp.ReplayError("Unpaired results.")
    counts = Counter(w for _, w in ready)
    per_symbol, overall = defaultdict(list), defaultdict(list)
    for r in results:
        v, s, w = r["strategy"], r["symbol"], r["window"]
        kind = w if r["regime"] == "continuous" else r["regime"]
        r["common"] = int(counts[w] == len(SYMBOLS))
        per_symbol[s, kind, v].append(r)
        overall["available", kind, v].append(r)
        if r["common"]:
            overall["common", kind, v].append(r)
        if not any(int(r[k]) for k in ("partial", "zero", "range_flags")):
            overall["clean_subset", kind, v].append(r)
    h.csv_out(OUT / "coverage.csv", checks)
    h.csv_out(OUT / "results.csv", results)
    h.csv_out(OUT / "stocks.csv", [
        dict(symbol=s, period=k, strategy=v, **measures(group))
        for (s, k, v), group in per_symbol.items()])
    h.csv_out(OUT / "summary.csv", [
        dict(sample=sample, period=k, strategy=v, **measures(group))
        for (sample, k, v), group in sorted(overall.items())])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--symbols", nargs="+", choices=SYMBOLS, default=SYMBOLS)
    parser.add_argument("--summarize-only", action="store_true")
    args = parser.parse_args()
    if args.summarize_only:
        return summarize()
    if args.workers < 1 or len(args.symbols) != len(set(args.symbols)):
        parser.error("Use positive workers and distinct symbols.")
    (OUT / "by_symbol").mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(run, s) for s in args.symbols]
        for f in futures:
            print(*f.result(), flush=True)
    if set(args.symbols) == set(SYMBOLS):
        summarize()


if __name__ == "__main__":
    main()
