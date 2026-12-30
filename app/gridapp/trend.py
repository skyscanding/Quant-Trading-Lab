"""Offline long-only trend experiments on the frozen 30-stock history."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal as D
from statistics import mean
from typing import NamedTuple

from . import band, history as h, replay as rp, universe as u

OUT = u.OUT.parent / "08-results"
CASH = D(10000)
COSTS = rp.Costs()


class Day(NamedTuple):
    close: D
    high: D
    low: D
    scale: D


class Step(NamedTuple):
    equity: D
    shares: int
    orders: int
    rejected: int
    ret: D
    turnover: D
    fees: D
    exposure: tuple
    market: tuple


def check_days(calendar, days):
    if not days or days != [d for d in calendar if d >= days[0]]:
        raise rp.InputError("Missing, duplicate or unordered daily observations.")


def signal(history, rule, held):
    if rule == "hold":
        return True
    close = history[-1].close
    if rule == "average":
        return 4 * sum(r.close for r in history[-50:]) > sum(r.close for r in history[-200:])
    if rule != "breakout":
        raise ValueError(rule)
    if held:
        return close >= min(r.low for r in history[-11:-1])
    return close > max(r.high for r in history[-21:-1])


@dataclass
class Account:
    cash: D = CASH
    shares: int = 0

    def value(self, price):
        return self.cash + self.shares * price

    def trade(self, long, reference, price, slip, volume=None):
        if long == bool(self.shares):
            return 0, 0, D(0), D(0)
        qty = int(self.cash * D(".95") // reference) if long else self.shares
        # None is the cost-free diagnostic. A zero slippage rate still pays fees.
        fill = price if slip is None else price * (1 + slip if long else 1 - slip)
        fee = D(0) if slip is None else COSTS.fee("BUY" if long else "SELL", qty, fill)
        value = fill * qty
        if not qty or (long and value + fee > self.cash) or (volume is not None and qty > volume):
            if not long:
                raise rp.ReplayError("Insufficient exit volume.")
            return 0, 1, D(0), D(0)
        self.cash += (-value if long else value) - fee
        self.shares = qty if long else 0
        return 1, 0, value, fee


def daily(data, start, rule, slip):
    account = Account()
    equity = CASH
    for i in range(start, len(data)):
        prev, today = data[i-1:i+1]
        ratio = prev.scale / today.scale
        if ratio != int(ratio):
            raise rp.InputError("Unexpected non-split action.")
        account.shares *= int(ratio)
        ref = prev.close * today.scale
        price = today.close * today.scale
        target = signal(data[i-200:i], rule, bool(account.shares))
        use = account.shares * ref / equity
        n, rejected, value, fee = account.trade(target, ref, price, slip)
        new = account.value(price)
        yield Step(new, account.shares, n, rejected, new / equity - 1, value / equity,
                   fee, (use,), (price / ref - 1,))
        equity = new


def decisions(bars, prior, previous):
    """Four decisions at 10:30 through 13:30. No current-day observation enters history."""
    opening = bars[0].raw_open
    value = volume = 0
    targets = []
    for i, b in enumerate(bars[:4]):
        value += (b.raw_high + b.raw_low + b.raw_close) / 3 * b.volume
        volume += b.volume
        limits = band.bounds(opening, previous, [moves[i] for moves in prior])
        if limits is None:
            raise rp.InputError("Incomplete intraday history.")
        targets.append(b.raw_close > max(limits[1], value / volume))
    return targets


def intraday(bars, targets, slip, equity):
    account = Account(equity)
    exposure, market = [], []
    trades = rejects = 0
    turnover = fees = D(0)
    for i, long in enumerate([*targets, False], 2):
        b = bars[i]
        # Size on the signal close. Skip the next hour before using a later open.
        n, rejected, value, fee = account.trade(long, bars[i-2].raw_close, b.raw_open,
                                                slip, b.volume)
        trades += n
        rejects += rejected
        turnover += value
        fees += fee
        if i < 6:
            exposure.append(account.shares * b.raw_open / equity)
            market.append(bars[i+1].raw_open / b.raw_open - 1)
    if account.shares:
        raise rp.ReplayError("Intraday inventory left over.")
    return Step(account.cash, 0, trades, rejects, account.cash / equity - 1,
                turnover / equity, fees, tuple(exposure), tuple(market))


def hours(days, data, start, source, counts):
    prior = []
    for i, d in enumerate(days):
        if d.year < 2016:
            continue
        if d in rp.HALF_DAYS:
            if i >= start:
                counts["short"] += 1
            continue
        bars = [source.get(t) for t in rp.starts(d)]
        valid = all(b and b.volume for b in bars)
        if i >= start:
            if not valid:
                counts["gap"] += 1
            elif len(prior) < 14 or None in prior:
                counts["warmup"] += 1
            elif data[i-1].scale != data[i].scale:
                counts["action"] += 1
            else:
                previous = data[i-1].close * data[i].scale
                yield d, bars, decisions(bars, prior, previous)
        moves = [abs(b.raw_close / bars[0].raw_open - 1) for b in bars[:4]] if valid else None
        prior = prior[-13:] + [moves]


def daily_inputs(symbol, calendar):
    raw = u.read(u.DATA / f"{symbol}_daily.csv")
    days = [date.fromisoformat(r["date"]) for r in raw]
    check_days(calendar, days)
    data = [Day(*(rp.raw(r[k]) for k in ("close", "high", "low", "scale"))) for r in raw]
    if any(not r.low <= r.close <= r.high for r in data):
        raise rp.InputError("Invalid daily range.")
    # T and PFE have non-integer distribution factors. Start fresh on the later basis.
    first = next(i for i, r in enumerate(data) if r.scale == int(r.scale))
    start = max(first + 200, next(i for i, d in enumerate(days) if d.year >= 2016))
    return days, data, start


def stock(symbol, calendar):
    days, data, start = daily_inputs(symbol, calendar)
    counts = dict(short=0, gap=0, warmup=0, action=0)
    available = list(hours(days, data, start, h.indexed(u.DATA / f"{symbol}.csv"), counts))
    coverage = dict(symbol=symbol, first=days[start], last=days[-1], daily=len(days)-start,
                    hourly=len(available), **counts)
    if coverage["daily"] != len(available) + sum(counts.values()):
        raise rp.ReplayError("Incomplete coverage report.")
    series = {}
    for bps in (5, 20):
        slip = D(bps) / 10000
        for rule in ("breakout", "average", "hold"):
            series[rule, bps] = dict(zip(days[start:], daily(data, start, rule, slip), strict=True))
    for rule, bps in (("momentum", 0), ("momentum", 5), ("momentum", 20),
                      ("day_hold", 5), ("day_hold", 20)):
        slip = D(bps) / 10000 if bps else None
        curve = {}
        equity = CASH
        for d, bars, targets in available:
            curve[d] = intraday(bars, targets if rule == "momentum" else [True]*4, slip, equity)
            equity = curve[d].equity
        series[rule, bps] = curve
    return coverage, series


def combine(rows):
    """Equally weight observed accounts. Match the basket's exposure at each interval."""
    use = tuple(map(mean, zip(*(r.exposure for r in rows), strict=True)))
    market = tuple(map(mean, zip(*(r.market for r in rows), strict=True)))
    return dict(n=len(rows), ret=mean(r.ret for r in rows), use=mean(use),
                matched=sum(a*b for a, b in zip(use, market, strict=True)),
                turnover=mean(r.turnover for r in rows), orders=sum(r.orders for r in rows),
                rejected=sum(r.rejected for r in rows))


def performance(returns):
    values = [D(1)]
    for r in returns:
        values.append(values[-1] * (1+r))
    growth = float(values[-1]) ** (252 / (len(values)-1)) - 1
    return dict(net_pct=round((values[-1]-1)*100, 5), ann_pct=round(growth*100, 5),
                dd_pct=round(100*rp.drawdown(values), 5))


def summarize(series, tags):
    months, summary, regimes, sensitivity = [], [], [], []
    for (rule, bps), panel in series.items():
        meta = dict(rule=rule, bps=bps)
        daily_rows = {d: combine(panel[d].values()) for d in sorted(panel)}
        if bps == 5:
            contribution = defaultdict(D)
            for by_name in panel.values():
                for symbol, step in by_name.items():
                    contribution[symbol] += step.ret / len(by_name)
            top = sorted(contribution, key=contribution.get, reverse=True)[:3]
            remaining = [[s.ret for name, s in panel[d].items() if name not in top]
                         for d in daily_rows]
            sensitivity.append(dict(rule=rule, excluded=" ".join(top),
                                    **performance(mean(x) for x in remaining if x)))
        periods = defaultdict(list)
        for d, row in daily_rows.items():
            periods[str(d)[:7]].append(row)
        monthly = []
        for month, rows in periods.items():
            monthly.append(dict(**meta, month=month, regime=tags[month], days=len(rows),
                                names=round(mean(r["n"] for r in rows), 2),
                                net_pct=performance(r["ret"] for r in rows)["net_pct"],
                                matched_pct=performance(r["matched"] for r in rows)["net_pct"],
                                use_pct=round(mean(r["use"] for r in rows)*100, 5)))
        months.extend(monthly)
        for period, selected in (("all", list(daily_rows)), ("early", [d for d in daily_rows if d.year < 2024]),
                                 ("later", [d for d in daily_rows if d.year >= 2024]),
                                 ("2022", [d for d in daily_rows if d.year == 2022])):
            rows = [daily_rows[d] for d in selected]
            match = performance(r["matched"] for r in rows)
            summary.append(dict(**meta, period=period, first=selected[0], last=selected[-1],
                                days=len(rows), **performance(r["ret"] for r in rows),
                                matched_ann_pct=match["ann_pct"], matched_dd_pct=match["dd_pct"],
                                use_pct=round(mean(r["use"] for r in rows)*100, 5),
                                annual_turnover=round(mean(r["turnover"] for r in rows)*252, 4),
                                fills=sum(r["orders"] for r in rows),
                                rejected=sum(r["rejected"] for r in rows)))
            included = {str(d)[:7] for d in selected}
            for tag in ("down", "choppy", "up", "other"):
                group = [r for r in monthly if r["month"] in included and r["regime"] == tag]
                if group:
                    regimes.append(dict(**meta, period=period, regime=tag, months=len(group),
                                        mean_pct=round(mean(r["net_pct"] for r in group), 5),
                                        matched_pct=round(mean(r["matched_pct"] for r in group), 5),
                                        worst_pct=min(r["net_pct"] for r in group),
                                        wins=sum(r["net_pct"] > 0 for r in group)))
    for name, rows in (("summary", summary), ("months", months), ("regimes", regimes),
                       ("sensitivity", sensitivity)):
        h.csv_out(OUT / f"{name}.csv", rows)


def main():
    OUT.mkdir(exist_ok=True)
    calendar = [d for d in h.daily()[1] if d < date(2026, 12, 1)]
    tags = {r["month"]: "up" if D(r["spy_pct"]) >= 4 else r["regime"]
            for r in u.read(h.OUT / "market_months.csv")}
    stocks, coverage = [], []
    panel = defaultdict(lambda: defaultdict(dict))
    for symbol in u.SYMBOLS:
        audit, series = stock(symbol, calendar)
        coverage.append(audit)
        for key, curve in series.items():
            rule, bps = key
            for d, r in curve.items():
                panel[key][d][symbol] = r
            rows = list(curve.values())
            result = performance(r.ret for r in rows)
            if abs(result["net_pct"] - (rows[-1].equity / CASH - 1)*100) > D(".00001"):
                raise rp.ReplayError("Account returns do not reconcile.")
            stocks.append(dict(symbol=symbol, rule=rule, bps=bps, first=min(curve), last=max(curve),
                               days=len(rows), **result, use_pct=round(mean(mean(r.exposure) for r in rows)*100, 5),
                               fees=round(sum(r.fees for r in rows), 2),
                               fills=sum(r.orders for r in rows), rejected=sum(r.rejected for r in rows)))
        print(symbol, audit["daily"], audit["hourly"], flush=True)
    h.csv_out(OUT / "coverage.csv", coverage)
    h.csv_out(OUT / "stocks.csv", stocks)
    summarize(panel, tags)


if __name__ == "__main__":
    main()
