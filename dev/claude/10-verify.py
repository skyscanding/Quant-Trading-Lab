"""Check effective dates, baseline parity and 2022 P&L."""
import sys
from bisect import bisect_right
from collections import defaultdict
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
from gridapp import history as h, selection as s, universe as u, validation as v  # noqa: E402


def baseline(path):
    return {(r["universe"], r["rule"], r["bps"], r["period"]):
            {k: a for k, a in r.items() if k != "gate"}
            for r in u.read(path / "summary.csv")
            if r["rule"] in ("both", "risk") and r.get("gate", "base") == "base"}


def attribution(panel, spy, market, gate):
    rows, trades = s.simulate(panel, spy, "risk", 5)
    start, end = [next(r for r in reversed(rows) if r["day"].year == year)
                  for year in (2021, 2022)]
    flows, buys, blocked = defaultdict(D), defaultdict(int), defaultdict(int)
    held = {}
    pending = iter(trades)
    trade = next(pending, None)
    for boundary, sign in ((start, -1), (end, 1)):
        while trade and trade["execution"] <= boundary["day"]:
            name = trade["symbol"]
            buy = trade["side"] == "BUY"
            if buy:
                held[name] = trade["qty"] * panel[trade["execution"]][name].scale
            else:
                del held[name]
            if sign == 1:
                flows[name] += trade["qty"] * trade["price"] * (-1 if buy else 1) - trade["fee"]
                if buy:
                    buys[name] += 1
                    blocked[name] += trade["signal"] not in market
            trade = next(pending, None)
        for name, size in held.items():
            mark = panel[boundary["day"]][name]
            flows[name] += sign * size * mark.price / mark.scale
    if abs(sum(flows.values()) - (end["equity"] - start["equity"])) >= D(".00001"):
        raise ValueError(f"Unreconciled P&L for {gate}")
    if gate != "base" and sum(blocked.values()):
        raise ValueError("Purchase made from a closed market signal")
    for name in sorted(flows):
        yield dict(gate=gate, symbol=name, buys=buys[name], buys_below_or_at_sma=blocked[name],
                   contribution_pp=round(100 * flows[name] / start["equity"], 5))


old, new = baseline(s.OUT), baseline(v.OUT)
if len(old) != 24 or not old.items() <= new.items():
    raise ValueError("Task 09 baseline mismatch")
pools, spy = s.inputs()
members, market = v.intervals(), v.market_days(spy)
calendar = list(spy)
snapshots = {date.fromisoformat(r["date"]): set(r["tickers"].split(","))
             for r in u.read(v.SNAPSHOT.with_name("task10-components.csv"))}
dates = sorted(snapshots)
for day in pools:
    i = calendar.index(day)
    if i < 199 or (day in market) != (spy[day] > mean(spy[d] for d in calendar[i-199:i+1])):
        raise ValueError(f"SPY filter mismatch on {day}")
    j = bisect_right(dates, day)
    if not j:
        raise ValueError(f"Missing snapshot on {day}")
    for name in u.SYMBOLS:
        listed = name.replace("-", ".") in snapshots[dates[j-1]]
        if listed != any(a <= day < b for a, b in members[name]):
            raise ValueError(f"Membership mismatch for {name} on {day}")

report = list(attribution(pools, spy, market, "base"))
report.extend(attribution(v.screened(pools, market=market), spy, market, "spy200"))
h.csv_out(v.OUT / "attribution_2022.csv", report)
print(len(old), "baseline rows,", len(pools) * len(u.SYMBOLS), "membership checks and two ledgers verified.")
