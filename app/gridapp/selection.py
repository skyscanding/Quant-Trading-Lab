"""Offline DTR selection and a five-position cash ledger on the Task 08 universe."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal as D
from math import prod
from statistics import mean

from . import history as h, replay as rp, trend as t, universe as u

OUT = t.OUT.parent / "09-results"
RULES = ("breakout", "dtr", "strength", "both", "risk")
THRESHOLD = D("1.5")


@dataclass(frozen=True)
class Reading:
    price: D
    scale: D
    tr: D
    atr: D
    dtr: D | None
    distance: D
    strength: D
    breakout: bool
    exit: bool


def measure(history, spy_return):
    if len(history) < 64:
        raise rp.InputError("Need 63 previous closes.")
    now = history[-1]
    ranges = [max(bar.high, prev.close) - min(bar.low, prev.close)
              for prev, bar in zip(history[-16:-1], history[-15:], strict=True)]
    atr = sum(ranges[:-1]) / 14
    upper = max(r.high for r in history[-21:-1])
    return Reading(now.close * now.scale, now.scale, ranges[-1] * now.scale, atr * now.scale,
                   ranges[-1] / atr if atr else None, now.close / upper - 1,
                   now.close / history[-64].close - 1 - spy_return, now.close > upper,
                   not t.signal(history, "breakout", True))


def candidates(pool, rule, threshold=THRESHOLD):
    if rule not in RULES:
        raise ValueError(rule)
    relative = rule in ("strength", "both", "risk")
    expanded = rule in ("dtr", "both", "risk")
    eligible = [s for s, r in pool.items() if r.breakout
                and (not expanded or (r.dtr is not None and r.dtr >= threshold))
                and (not relative or r.strength > 0)]
    return sorted(eligible, key=lambda s: (-(pool[s].strength if relative else pool[s].distance), s))


def plan(pool, held, cash, rule, threshold=THRESHOLD):
    equity = cash + sum(qty * pool[s].price for s, qty in held.items())
    orders = {s: -qty for s, qty in held.items() if pool[s].exit}
    slots = 5 - len(held) + len(orders)
    for s in candidates(pool, rule, threshold):
        if not slots:
            break
        if s in held:
            continue
        r = pool[s]
        qty = int(min(cash, equity * D(".19")) // r.price)
        if rule == "risk":
            qty = min(qty, int(equity * D(".005") // r.atr))
        if qty:
            orders[s] = qty
            cash -= qty * r.price
            slots -= 1
    return orders


def execute(prior, today, held, cash, orders, slip):
    """Convert quantities for splits. Deny purchases requiring same-close sale proceeds."""
    def adjusted(s, qty):
        factor = prior[s].scale / today[s].scale
        if factor < 1 or factor != int(factor):
            raise rp.InputError("Unsupported share conversion.")
        return qty * int(factor)

    positions = {s: adjusted(s, q) for s, q in held.items()}
    available = cash
    trades = []
    for s, size in orders.items():
        qty = adjusted(s, size)
        side = "BUY" if qty > 0 else "SELL"
        price = today[s].price * (1 + slip if qty > 0 else 1 - slip)
        fee = t.COSTS.fee(side, abs(qty), price)
        debit = qty * price + fee
        if qty > 0 and debit > available:
            continue
        if qty > 0:
            available -= debit
            positions[s] = qty
        elif positions.pop(s) != -qty:
            raise rp.ReplayError("Mismatched exit size.")
        cash -= debit
        trades.append(dict(symbol=s, side=side, qty=abs(qty), price=price, fee=fee,
                           dtr=prior[s].dtr, cash_after=cash))
    if cash < 0 or len(positions) > 5:
        raise rp.ReplayError("Cash or position limit exceeded.")
    return positions, cash, trades


def inputs():
    spy = {d: p for d, p in h.daily()[1].items() if d < date(2026, 12, 1)}
    calendar = list(spy)
    pools = defaultdict(dict)
    for s in u.SYMBOLS:
        days, prices, start = t.daily_inputs(s, calendar)
        for i in range(start - 1, len(days)):
            pools[days[i]][s] = measure(prices[i-63:i+1], spy[days[i]] / spy[days[i-63]] - 1)
    return {d: pools[d] for d in calendar if d in pools}, spy


def simulate(pools, spy, rule, bps, threshold=THRESHOLD, *, settlements=None):
    cash = equity = t.CASH
    held, rows, ledger = {}, [], []
    dates = list(pools)
    for before, d in zip(dates[:-1], dates[1:], strict=True):
        prior = pools[before]
        use = (equity - cash) / equity
        orders = plan(prior, held, cash, rule, threshold)
        credit, settled, requested = D(0), [], len(orders)
        # Non-trade corporate actions settle after the execution budget is fixed.
        for symbol, value in (settlements or {}).get(d, {}).items():
            orders.pop(symbol, None)
            if symbol in held:
                if not value.is_finite() or value < 0:
                    raise rp.InputError("Invalid corporate action value.")
                credit += held.pop(symbol) * value
                settled.append(symbol)
        held, cash, trades = execute(prior, pools[d], held, cash, orders, D(bps) / 10000)
        cash += credit
        new = cash + sum(qty * pools[d][s].price for s, qty in held.items())
        traded = sum((r["qty"] * r["price"] for r in trades), D(0))
        rows.append(dict(day=d, ret=new / equity - 1, use=use, turnover=traded/equity,
                         matched=use * (spy[d] / spy[before] - 1), equity=new, cash=cash,
                         fills=len(trades), rejected=requested-len(trades), names=len(held),
                         settled=settled))
        ledger.extend(dict(signal=before, execution=d, rule=rule, **r) for r in trades)
        equity = new
    return rows, ledger


def summarize(rows, tags, meta):
    for period in ("all", "early", "later", "2022"):
        sample = [r for r in rows if period == "all" or
                  (period == "early" and r["day"].year < 2024) or
                  (period == "later" and r["day"].year >= 2024) or
                  (period == "2022" and r["day"].year == 2022)]
        by_month = defaultdict(list)
        for r in sample:
            by_month[str(r["day"])[:7]].append(1+r["ret"])
        regimes = defaultdict(list)
        for m, factors in by_month.items():
            regimes[tags[m]].append(100*(prod(factors)-1))
        yield dict(**meta, period=period, **t.performance(r["ret"] for r in sample),
                   spy_matched_ann=t.performance(r["matched"] for r in sample)["ann_pct"],
                   mean_use_pct=round(100*mean(r["use"] for r in sample), 5),
                   turnover=round(252*mean(r["turnover"] for r in sample), 4),
                   fills=sum(r["fills"] for r in sample), rejected=sum(r["rejected"] for r in sample),
                   **{k+"_avg_pct": round(mean(regimes[k]), 5) if regimes[k] else ""
                      for k in ("down", "choppy", "up", "other")})


def main():
    OUT.mkdir(exist_ok=True)
    pools, spy = inputs()
    tags = {r["month"]: "up" if D(r["spy_pct"]) >= 4 else r["regime"]
            for r in u.read(h.OUT / "market_months.csv")}
    summary, curves, trades, screens = [], [], [], []
    last = max(spy)
    for d, pool in pools.items():
        if d.year < 2016:
            continue
        both = candidates(pool, "both")
        for s, r in sorted(pool.items(), key=lambda p: -(p[1].dtr or 0)):
            if d == last or r.breakout:
                screens.append(dict(day=d, symbol=s, close=round(r.price, 4), tr=round(r.tr, 4),
                                    atr14=round(r.atr, 4), dtr=round(r.dtr, 5) if r.dtr is not None else "",
                                    breakout=int(r.breakout), expanded=int((r.dtr or 0) >= THRESHOLD),
                                    distance_pct=round(r.distance*100, 5), excess63_pct=round(r.strength*100, 5),
                                    both_rank=both.index(s)+1 if s in both else ""))
    h.csv_out(OUT / "breakouts.csv", [r for r in screens if r["breakout"]])
    h.csv_out(OUT / "latest.csv", [r for r in screens if r["day"] == last])
    reduced = {d: {s: x for s, x in p.items() if s not in ("AMD", "NVDA", "MU")}
               for d, p in pools.items()}
    for name, universe, bps in (("full", pools, 5), ("full", pools, 20), ("ex_three", reduced, 5)):
        for rule in RULES:
            meta = dict(universe=name, rule=rule, bps=bps)
            rows, ledger = simulate(universe, spy, rule, bps)
            summary.extend(summarize(rows, tags, meta))
            if name == "full" and bps == 5:
                trades.extend(ledger)
                curves.extend(dict(rule=rule, **{k: r[k] for k in
                                   ("day", "equity", "cash", "names", "fills", "rejected")}) for r in rows)
    for file, results in (("summary", summary), ("equity", curves), ("trades", trades)):
        h.csv_out(OUT / f"{file}.csv", results)
    sensitivity = []
    for threshold in (D("1.25"), THRESHOLD, D("1.75")):
        for rule in ("dtr", "both", "risk"):
            rows, _ = simulate(pools, spy, rule, 5, threshold)
            sensitivity.extend(summarize(rows, tags, dict(rule=rule, threshold=threshold)))
    h.csv_out(OUT / "thresholds.csv", sensitivity)


if __name__ == "__main__":
    main()
