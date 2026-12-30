"""Cross-check stock records, return compounding, market labels and aggregates."""
import csv
from collections import Counter
from math import prod
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "08-results"


def load(path):
    with path.open(encoding="ascii", newline="") as f:
        return list(csv.DictReader(f))


coverage = load(OUT / "coverage.csv")
assert len(coverage) == len({r["symbol"] for r in coverage}) == 30
for r in coverage:
    assert int(r["daily"]) == sum(int(r[k]) for k in ("hourly", "short", "gap", "warmup", "action"))

months = load(OUT / "months.csv")
stocks = load(OUT / "stocks.csv")
summary = load(OUT / "summary.csv")
regimes = load(OUT / "regimes.csv")
labels = {r["month"]: ("up" if float(r["spy_pct"]) >= 4 else r["regime"])
          for r in load(ROOT / "05-results/market_months.csv") if r["month"] >= "2016"}
assert len(labels) == 131 and len(summary) == 44
assert all(labels[r["month"]] == r["regime"] for r in months)
for row in summary:
    def matches(x, expected=row):
        return (x["rule"], x["bps"]) == (expected["rule"], expected["bps"])

    subset = [r for r in months if matches(r) and row["first"][:7] <= r["month"] <= row["last"][:7]]
    assert len({r["month"] for r in subset}) == len(subset)
    assert sum(int(r["days"]) for r in subset) == int(row["days"])
    growth = prod(1 + float(r["net_pct"])/100 for r in subset)
    assert abs(growth - 1 - float(row["net_pct"])/100) < .0001
    assert abs(growth ** (252 / int(row["days"])) - 1 - float(row["ann_pct"])/100) < .00001
    if row["period"] == "all":
        records = [s for s in stocks if matches(s)]
        assert len({s["symbol"] for s in records}) == len(records) == 30
        assert len(subset) == 131
        for k in ("fills", "rejected"):
            assert sum(int(s[k]) for s in records) == int(row[k])
    for g in (x for x in regimes if matches(x) and x["period"] == row["period"]):
        returns = [float(r["net_pct"]) for r in subset if r["regime"] == g["regime"]]
        assert len(returns) == int(g["months"])
        assert abs(mean(returns) - float(g["mean_pct"])) <= .0000051
        assert sum(v > 0 for v in returns) == int(g["wins"])
print(len(stocks), "accounts,", len(months), "monthly records,", len(summary), "summary rows checked")
print(Counter(labels.values()))
