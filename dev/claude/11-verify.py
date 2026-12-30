"""Cross-check the exported summaries without access to external price files."""
import csv
from math import prod
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "11-results"


def read(path):
    with path.open(encoding="ascii", newline="") as f:
        return list(csv.DictReader(f))


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def key(row):
    return row["pool"], row["bps"]


tags = {r["month"]: r["regime"] for r in read(ROOT / "05-results/market_months.csv")}
baseline = {r["bps"]: r for r in read(ROOT / "09-results/summary.csv")
            if r["period"] == "all" and r["universe"] == "full" and r["rule"] == "risk"}
results = read(OUT / "summary.csv")
months = read(OUT / "monthly.csv")
groups = read(OUT / "regimes.csv")
check(len({key(r) for r in results}) == len(results) == 18, "Unexpected replay count")
for result in results:
    k = key(result)
    sample = [r for r in months if key(r) == k]
    expected = sorted(m for m in tags if result["first"][:7] <= m <= result["last"][:7])
    check([r["month"] for r in sample] == expected, k)
    check(all(r["regime"] == tags[r["month"]] for r in sample), k)
    for field in ("net_pct", "matched_pct"):
        total = 100*(prod(1+float(r[field])/100 for r in sample)-1)
        check(abs(total-float(result[field])) < .003, (k, field))
    if k[0] == "original":
        for field in ("net_pct", "ann_pct", "dd_pct"):
            check(result[field] == baseline[k[1]][field], (k, field))
    for regime in ("choppy", "down"):
        stats, = [r for r in groups if key(r) == k and r["regime"] == regime]
        values = [float(r["net_pct"]) for r in sample if r["regime"] == regime]
        check(len(values) == int(stats["months"]), k)
        check(sum(x > 0 for x in values) == int(stats["positive"]), k)
        for field, calc in (("avg_pct", mean), ("median_pct", median), ("worst_pct", min)):
            check(abs(float(stats[field])-calc(values)) < .00001, (k, regime, field))
print(len(results), "accounts,", len(months), "months and", len(groups), "regime summaries verified")
