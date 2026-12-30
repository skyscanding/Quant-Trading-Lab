"""Independent ledger, date and filter checks. Run without -O."""
import csv
from collections import defaultdict
from decimal import Decimal as D, ROUND_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "09-results"
DATA = ROOT.parents[1] / "research"


def read(path):
    with path.open(encoding="ascii", newline="") as f:
        return list(csv.DictReader(f))


spy = {r["day"]: D(r["spy_adjusted"]) for r in read(DATA / "history/daily.csv")
       if r["day"] <= "2026-11-30"}
calendar = list(spy)
prior = dict(zip(calendar[1:], calendar[:-1], strict=True))
data = {}
for last in read(OUT / "latest.csv"):
    s = last["symbol"]
    data[s] = {r["date"]: {k: D(r[k]) for k in ("close", "high", "low", "scale")}
               for r in read(DATA / "universe" / f"{s}_daily.csv")}
assert len(data) == 30


def price(s, d):
    bar = data[s][d]
    return bar["scale"] * bar["close"]


def cents(amount):
    return amount.quantize(D(".01"), rounding=ROUND_UP)


def check_entry(s, d, rule, recorded):
    i = calendar.index(d)
    history = [data[s][x] for x in calendar[i-63:i+1]]
    ranges = []
    for prev, curr in zip(history[:-1], history[1:], strict=True):
        ranges.append(max(curr["high"] - curr["low"], abs(curr["low"] - prev["close"]),
                          abs(curr["high"] - prev["close"])))
    assert history[-1]["close"] > max(x["high"] for x in history[-21:-1])
    average = sum(ranges[-15:-1]) / 14
    if average:
        assert D(recorded) == ranges[-1] / average
    if rule in ("dtr", "both", "risk"):
        assert average and ranges[-1] >= D("1.5") * average
    if rule in ("strength", "both", "risk"):
        assert history[-1]["close"] / history[0]["close"] > spy[d] / spy[calendar[i-63]]


fills = defaultdict(list)
trades = read(OUT / "trades.csv")
for f in trades:
    assert prior[f["execution"]] == f["signal"]
    fills[f["rule"], f["execution"]].append(f)
marks = read(OUT / "equity.csv")
base = [r for r in read(OUT / "summary.csv") if
        (r["universe"], r["bps"], r["period"]) == ("full", "5", "all")]
assert len(base) == 5
for case in base:
    rule = case["rule"]
    cash = peak = D(10000)
    positions = {}
    drawdown = D(0)
    days = [row for row in marks if row["rule"] == rule]
    assert [r["day"] for r in days] == [d for d in calendar if d >= "2016"]
    for row in days:
        d = row["day"]
        prev = prior[d]
        available = cash
        for s in positions:
            ratio = data[s][prev]["scale"] / data[s][d]["scale"]
            assert ratio == int(ratio)
            positions[s] *= int(ratio)
        orders = fills.pop((rule, d), [])
        assert len(orders) == int(row["fills"])
        for f in orders:
            s = f["symbol"]
            qty = int(f["qty"])
            buy = f["side"] == "BUY"
            px = price(s, d) * (D("1.0005") if buy else D(".9995"))
            assert D(f["price"]) == px
            fee = D(".01")
            if buy:
                check_entry(s, prev, rule, f["dtr"])
                assert qty > 0 and s not in positions
                positions[s] = qty
                available -= px * qty + fee
                assert available >= 0
                cash -= px * qty + fee
            else:
                i = calendar.index(prev)
                assert data[s][prev]["close"] < min(data[s][dt]["low"] for dt in calendar[i-10:i])
                assert qty == positions.pop(s)
                fee += cents(qty * px * D(".0000206")) + cents(qty * D(".000195"))
                cash += qty * px - fee
            assert fee == D(f["fee"]) and abs(cash - D(f["cash_after"])) < D("1e-15")
        assert len(positions) == int(row["names"]) <= 5
        assert cash >= 0 and abs(cash - D(row["cash"])) < D("1e-15")
        equity = cash + sum(price(s, d)*q for s, q in positions.items())
        assert abs(equity - D(row["equity"])) < D("1e-15")
        peak = max(peak, equity)
        drawdown = max(drawdown, 1-equity/peak)
    assert round(100*drawdown, 5) == D(case["dd_pct"])
    assert round(equity/100 - 100, 5) == D(case["net_pct"])
    print(rule, round(equity, 2), sorted(positions))
assert not fills
print(len(trades), "fills and", len(marks), "daily marks verified.")
