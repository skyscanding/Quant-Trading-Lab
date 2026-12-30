"""Audit the frozen research data and replay AAPL by SPY market regime, offline."""

import csv
from collections import defaultdict
from datetime import date
from decimal import Decimal as D, ROUND_HALF_UP
from pathlib import Path
from statistics import mean, median

from . import comparison as cmp
from . import replay as rp

DATA = Path(__file__).resolve().parents[2] / "research" / "history"
ORIGINAL = DATA.parent / "aapl_1h.csv"
OUT = DATA.parents[1] / "dev" / "claude" / "05-results"
SPLIT = date(2020, 8, 31)


def csv_out(path, rows):
    with path.open("w", newline="", encoding="ascii") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def daily():
    close, spy = {}, {}
    with (DATA / "daily.csv").open(encoding="ascii") as f:
        for row in csv.DictReader(f):
            d = date.fromisoformat(row["day"])
            if d in close or (close and d <= next(reversed(close))):
                raise rp.InputError("Daily data out of order.")
            close[d] = rp.raw(row["aapl_split_close"])
            spy[d] = rp.raw(row["spy_adjusted"])
            if d >= date(2024, 1, 2) and rp.cents(row["nasdaq_aapl"]) != rp.cents(row["aapl_split_close"]):
                raise rp.InputError(f"Conflicting AAPL daily close on {d}.")
    if [d for d in close if d.year >= 2016] != rp.sessions(date(2016, 1, 1), max(close)):
        raise rp.InputError("Daily observations do not match the calendar.")
    return close, spy


def price(close, as_of):
    # Minute data carries the original share price. Yahoo daily closes reflect the 4:1 split.
    return (close * (4 if as_of < SPLIT else 1)).quantize(rp.CENT, rounding=ROUND_HALF_UP)


def choose(current, patch, aggregate):
    for source, b in (("original", current), ("yahoo", patch), ("minutes", aggregate)):
        if b is not None and b.volume > 0:
            return b, source
    return None, "missing"


def indexed(path):
    return {b.time: b for b in rp.load(path)[0]}


def repair(out):
    out.mkdir(exist_ok=True, parents=True)
    raw, empty = rp.load(ORIGINAL)
    old = {b.time: b for b in raw}
    patch = indexed(DATA / "yahoo_patch.csv")
    minute = indexed(DATA / "aapl_aggregated.csv")
    rows, changes = [], []
    for day in rp.sessions(raw[0].time.date(), raw[-1].time.date()):
        for t in rp.starts(day):
            prior = old.get(t)
            b, source = choose(prior, patch.get(t), minute.get(t))
            if b is None:
                raise rp.InputError(f"No observed trade data at {t}.")
            if source != "original":
                issue = "zero_volume" if prior else "empty" if t in empty else "absent"
                if prior and abs((prior.raw_close - b.raw_close)) > rp.CENT:
                    raise rp.InputError(f"Unresolved zero-volume revision at {t}.")
                changes.append(dict(start=t.isoformat(), issue=issue, source=source,
                                    old_close=prior.raw_close if prior else "",
                                    new_close=b.raw_close, volume=b.volume))
            rows.append(dict(start=t.isoformat(), open=b.raw_open, high=b.raw_high,
                             low=b.raw_low, close=b.raw_close, volume=b.volume))
    path = out / "aapl_repaired.csv"
    csv_out(path, rows)
    csv_out(out / "changes.csv", changes)
    return path


def range_check(path):
    """Prefer a whole session of minute aggregates when available, independent of its return."""
    old = indexed(path)
    minute = indexed(DATA / "aapl_aggregated.csv")
    with (DATA / "nasdaq_range.csv").open(encoding="ascii") as f:
        official = {date.fromisoformat(r["day"]): (rp.raw(r["high"]), rp.raw(r["low"]))
                    for r in csv.DictReader(f)}
    checks, rows = [], []
    for day in sorted({t.date() for t in old}):
        times = rp.starts(day)
        high, low = official[day]
        observed = [old[t] for t in times]
        available = all(t in minute for t in times)
        chosen = [minute[t] for t in times] if available else observed
        check = dict(day=day, nasdaq_high=high, nasdaq_low=low,
                     preferred_source="minutes" if available else "repaired")
        for key, group in (("repaired", observed), ("preferred", chosen)):
            hi, lo = max(b.raw_high for b in group), min(b.raw_low for b in group)
            check[key + "_high"] = hi
            check[key + "_low"] = lo
            check[key + "_shortfall"] = max(high - hi, lo - low, D(0))
            check[key + "_excess"] = max(hi - high, low - lo, D(0))
        checks.append(check)
        for b in chosen:
            rows.append(dict(start=b.time.isoformat(), open=b.raw_open, high=b.raw_high,
                             low=b.raw_low, close=b.raw_close, volume=b.volume))
    csv_out(path.parent / "range_audit.csv", checks)
    alt = path.parent / "aapl_minute_first.csv"
    csv_out(alt, rows)
    return alt


def regime(ret, movement):
    if ret <= -4:
        return "down"
    return "choppy" if abs(ret) <= 2 and movement >= 10 else "other"


def continuous(out):
    path = repair(out)
    closes, _ = daily()
    verified = {day: price(value, day) for day, value in closes.items() if day.year >= 2024}
    bars, _ = rp.load(path)
    by_day, days, _, warm = rp.window(bars)
    hourly = {day: by_day[day][-1].close for day in days}
    prior, _ = rp.load(ORIGINAL)
    original = {b.time.date(): b.close for b in prior if b.time == rp.starts(b.time.date())[-1]}
    rows = []
    for i, day in enumerate(days):
        if day > warm:
            rows.append(dict(day=day, original=cmp.signal(days[:i], original),
                             repaired=cmp.signal(days[:i], hourly),
                             daily=cmp.signal(days[:i], verified)))
    csv_out(out / "signal_audit.csv", rows)
    cmp.compare(path, out / "continuous", closes=verified)
    cmp.compare(range_check(path), out / "minute_first", closes=verified)


def monthly(spy):
    groups = defaultdict(list)
    for day in spy:
        groups[day.strftime("%Y-%m")].append(day)
    previous = None
    for month, days in groups.items():
        if previous and month < max(spy).strftime("%Y-%m"):
            prices = [spy[previous]] + [spy[d] for d in days]
            ret = (prices[-1] / prices[0] - 1) * 100
            movement = sum(abs(p / q - 1) for p, q in zip(prices[1:], prices[:-1], strict=True)) * 100
            yield dict(month=month, first=days[0], last=days[-1], sessions=len(days),
                       spy_pct=round(ret, 5), movement_pct=round(movement, 5),
                       regime=regime(ret, movement))
        previous = days[-1]


def simulate(label, days, bars, close, spy, *, symbol="AAPL", scale=None):
    calendar = list(close)
    start = calendar.index(days[0])
    history = calendar[start-50:start]
    if len(history) != 50 or (scale is None and days[0] < SPLIT <= days[-1]):
        raise rp.InputError("Require 50 prior sessions and no in-window share split.")
    # All prior closes use a common share basis as known on the first trading date.
    if scale is None:
        prices = {d: price(close[d], days[0]) for d in history + days}
    else:
        prices = {d: (close[d] * scale).quantize(rp.CENT, rounding=ROUND_HALF_UP)
                  for d in history + days}
    grid = rp.fixed_grid(prices[history[-1]], symbol)
    signals = {d: cmp.signal((history + days)[:50+i], prices) for i, d in enumerate(days)}
    selected = [bars[t] for d in days for t in rp.starts(d)]
    scores = []
    for name in "ABCD":
        r = None
        cash = D(10000)
        if name == "C":
            curve, fills = cmp.hold(selected, cash, rp.Costs())
        else:
            r = cmp.Study(grid, cash=cash)
            r.engine.moving = name == "D"
            for d in days:
                r.session([bars[t] for t in rp.starts(d)], blocked=name == "B" and signals[d] != "allow")
            r.finish()
            if (r.engine.pending or r.db.orders(live=True) or r.engine.cancelling
                    or any(not msg.startswith("Waiting up to 60 seconds") for msg in r.warnings)
                    or (r.stopped_at and "reached the floor" not in r.stopped_at[1])):
                raise rp.ReplayError(f"{label} {name} unexpected state {r.warnings} {r.stopped_at}")
            curve, fills = r.equity, r.broker.fills
        book = rp.accounts(cash, fills, selected[-1].close)
        if (book["cash"] != curve[-1][1] or book["shares"] != curve[-1][2]
                or book["net"] + cash != curve[-1][4] or len(curve) != len(selected)):
            raise rp.ReplayError(f"{label} {name} failed reconciliation.")
        stats = cmp.periods(days, curve, fills, cash, r, signals if name == "B" else None)["full"]
        stop = r.stopped_at[0].astimezone(rp.NY).isoformat() if r and r.stopped_at else ""
        scores.append(dict(window=label, strategy=name, first=days[0], last=days[-1],
                           spy_pct=round((spy[days[-1]] / spy[history[-1]] - 1) * 100, 5),
                           anchor=prices[history[-1]], stop=stop, realized=book["realized"],
                           unrealized=book["unrealized"],
                           **{k: round(v, 7) if isinstance(v, D) else v for k, v in stats.items()}))
        if scale is not None:
            scores[-1]["skipped_resets"] = r.engine.skipped_resets if r else 0
        if r:
            r.db.db.close()
    return scores


def catalog(close, spy, bars):
    months = list(monthly(spy))
    for item, stock in zip(months, monthly(close), strict=True):
        if item["month"] != stock["month"]:
            raise rp.InputError("Calendar mismatch.")
        item.update(aapl_pct=stock["spy_pct"], aapl_movement_pct=stock["movement_pct"],
                    aapl_regime=stock["regime"])
        first, last = item["first"], item["last"]
        if first.year < 2016:
            item["coverage"] = "daily_only"
            continue
        expected = [t for d in rp.sessions(first, last) for t in rp.starts(d)]
        gap = sum(t not in bars or not bars[t].volume for t in expected)
        item["coverage"] = f"missing_{gap}" if gap else "split" if first <= SPLIT <= last else "ready"
    return months


def summarize(scores):
    groups = defaultdict(list)
    for row in scores:
        if row["regime"] != "continuous":
            groups[row["regime"], row["strategy"]].append(row)
    for (kind, name), rows in sorted(groups.items()):
        returns = [r["return_pct"] for r in rows]
        yield dict(regime=kind, strategy=name, months=len(rows),
                   mean_pct=round(mean(returns), 5), median_pct=median(returns),
                   worst_pct=min(returns), losing_months=sum(v < 0 for v in returns),
                   mean_drawdown_pct=round(mean(r["drawdown_pct"] for r in rows), 5),
                   mean_use_pct=round(mean(r["mean_use_pct"] for r in rows), 5),
                   no_fill_months=sum(not r["fills"] for r in rows),
                   floor_stops=sum(bool(r["stop"]) for r in rows))


def stress(out):
    close, spy = daily()
    bars = indexed(DATA / "aapl_aggregated.csv")
    recent = indexed(out / "aapl_repaired.csv")
    bars.update({t: b for t, b in recent.items() if t.date() >= date(2026, 7, 1)})
    months = catalog(close, spy, bars)
    csv_out(out / "market_months.csv", months)
    runs = [m for m in months if m["coverage"] == "ready" and m["regime"] != "other"]
    windows = [("2018-Q4", "2018-10-01", "2018-12-31"),
               ("2020-crash", "2020-02-01", "2020-03-31"),
               ("2022-year", "2022-01-01", "2022-12-31"),
               ("2025-spring", "2025-02-01", "2025-04-30")]
    for label, first, last in windows:
        runs.append(dict(month=label, first=date.fromisoformat(first),
                         last=date.fromisoformat(last), regime="continuous"))
    scores = []
    for item in runs:
        days = rp.sessions(item["first"], item["last"])
        rows = simulate(item["month"], days, bars, close, spy)
        scores.extend(dict(regime=item["regime"], **row) for row in rows)
    csv_out(out / "stress.csv", scores)
    csv_out(out / "overview.csv", list(summarize(scores)))


if __name__ == "__main__":
    continuous(OUT)
    stress(OUT)
