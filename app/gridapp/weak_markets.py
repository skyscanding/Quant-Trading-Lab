"""Offline calendar and stress diagnostics for the shared DTR cash ledger."""
from collections import defaultdict
from decimal import Decimal as D
from math import prod
from statistics import mean, median

from . import history as h, selection as s, trend as t, universe as u

OUT = s.OUT.parent / "11-results"
STRESS = [("2008", "2008-01-01", "2008-12-31"), *u.LONG[:4]]


def episode(rows, first, last):
    """Drawdown within the window, recovery to that peak using later daily marks."""
    peak = t.CASH if first == 0 else rows[first-1]["equity"]
    peak_index = first - 1
    worst, trough, high = D(0), first, peak_index
    for i in range(first, last+1):
        equity = rows[i]["equity"]
        if equity >= peak:
            peak, peak_index = equity, i
        loss = (peak - equity) / peak
        if loss > worst:
            worst, trough, high = loss, i, peak_index
    target = t.CASH if high < 0 else rows[high]["equity"]
    recovery = next((i for i in range(trough+1, len(rows)) if rows[i]["equity"] >= target), None)
    return dict(dd_pct=round(100*worst, 5), trough=rows[trough]["day"] if worst else "",
                recovery_sessions=(recovery-trough if recovery is not None else "open") if worst else 0)


def period(rows, first, last):
    sample = rows[first:last+1]
    return dict(net_pct=round(100*(prod(1+r["ret"] for r in sample)-1), 5),
                matched_pct=round(100*(prod(1+r["matched"] for r in sample)-1), 5),
                exposure_pct=round(100*mean(r["use"] for r in sample), 5),
                **episode(rows, first, last))


def evaluate(panel, spy, tags, meta, settlements):
    rows, trades = s.simulate(panel, spy, "risk", meta["bps"], settlements=settlements)
    months = defaultdict(list)
    for i, r in enumerate(rows):
        months[str(r["day"])[:7]].append(i)
    monthly = [dict(**meta, month=m, regime=tags[m]["regime"], spy_pct=tags[m]["spy_pct"],
                    **period(rows, indices[0], indices[-1])) for m, indices in months.items()]
    regimes = []
    for tag in ("down", "choppy"):
        sample = [r for r in monthly if r["regime"] == tag]
        worst = min(sample, key=lambda r: r["net_pct"])
        net = [r["net_pct"] for r in sample]
        regimes.append(dict(**meta, regime=tag, months=len(net), positive=sum(x > 0 for x in net),
                            avg_pct=round(mean(net), 5), median_pct=round(median(net), 5),
                            matched_avg_pct=round(mean(r["matched_pct"] for r in sample), 5),
                            beat_matched=sum(r["net_pct"] > r["matched_pct"] for r in sample),
                            worst=worst["month"], worst_pct=worst["net_pct"],
                            avg_dd_pct=round(mean(r["dd_pct"] for r in sample), 5)))
    stress = []
    for label, start, end in STRESS:
        indices = [i for i, r in enumerate(rows) if start <= str(r["day"]) <= end]
        if indices:
            stress.append(dict(**meta, window=label, **period(rows, indices[0], indices[-1])))
    buys = [r for r in trades if r["side"] == "BUY"]
    summary = dict(**meta, first=rows[0]["day"], last=rows[-1]["day"],
                   **period(rows, 0, len(rows)-1),
                   ann_pct=t.performance(r["ret"] for r in rows)["ann_pct"],
                   buys=len(buys), purchased_names=len({r["symbol"] for r in buys}),
                   rejected=sum(r["rejected"] for r in rows),
                   actions=" ".join(f"{r['day']}/{k}" for r in rows for k in r["settled"]))
    return summary, regimes, stress, monthly


def report(panels, spy):
    tags = {r["month"]: r for r in h.monthly(h.daily()[1])}
    totals, regimes, stress, monthly = [], [], [], []
    for name, panel, settlements in panels:
        for bps in (5, 20):
            result, groups, periods, detail = evaluate(panel, spy, tags, dict(pool=name, bps=bps), settlements)
            totals.append(result)
            regimes.extend(groups)
            stress.extend(periods)
            monthly.extend(detail)
    OUT.mkdir(exist_ok=True)
    for name, data in (("summary", totals), ("regimes", regimes), ("stress", stress), ("monthly", monthly)):
        h.csv_out(OUT / f"{name}.csv", data)
