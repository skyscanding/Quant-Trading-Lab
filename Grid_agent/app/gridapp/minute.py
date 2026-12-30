"""Offline OIH execution sensitivity. Local daily grids, separate from the hourly service."""
import csv
from collections import defaultdict
from datetime import datetime
from decimal import Decimal as D, ROUND_HALF_UP
from statistics import mean

from . import band, history, replay as rp
from .grid import Order, crosses, wanted

SAMPLE = history.DATA.parents[1] / "state" / "task07-NaatWNJD.csv"
CASH = D(10000)


def sessions(path):
    groups = defaultdict(dict)
    last = None
    with path.open(encoding="ascii", newline="") as f:
        for day, clock, o, h, low, c, volume in csv.reader(f):
            t = datetime.strptime(day + clock, "%m/%d/%Y%H:%M").replace(tzinfo=rp.NY)
            d = t.date()
            b = rp.Bar(t, rp.raw(o), rp.raw(h), rp.raw(low), rp.raw(c), int(volume))
            if ((last and t <= last) or not rp.session(d) or b.volume <= 0
                    or not rp.starts(d)[0] <= t < rp.close_at(d)
                    or b.low > min(b.open, b.close) or b.high < max(b.open, b.close)):
                raise rp.InputError(f"Bad minute {t}.")
            groups[d][t.hour * 60 + t.minute - 570] = b
            last = t
    if not groups or list(groups) != rp.sessions(min(groups), max(groups)):
        raise rp.InputError("Missing trading days.")
    for d, bars in groups.items():
        if 0 not in bars or (209 if d in rp.HALF_DAYS else 389) not in bars:
            raise rp.InputError(f"Incomplete open or close on {d}.")
    return list(groups.values())


def first_fill(orders, bar, path, through):
    """Resting orders only. Gaps at the open take priority over either extreme."""
    extremes = (bar.high, bar.low) if path == "high" else (bar.low, bar.high)
    for point in (bar.open, *extremes):
        for order in orders:
            _, side, _, price = order
            if (point <= price - through if side == "BUY" else point >= price + through):
                return order
    return None


def checkpoints(day):
    result = {}
    value = volume = 0
    for i in range(max(day) + 1):
        if i in day:
            b = day[i]
            volume += b.volume
            value += (b.high + b.low + b.close) / 3 * b.volume
        if (i + 1) % 30 == 0:
            if not any(k in day for k in range(i - 29, i + 1)):
                raise rp.InputError("Empty decision interval.")
            result[i + 1] = b.close, value / volume
    return result


def grid(center, width):
    half = center * width / 2
    lower, upper = ((center + x).quantize(rp.CENT, rounding=ROUND_HALF_UP) for x in (-half, half))
    g = rp.Grid("OIH", lower, upper, 10, 1, CASH, D(1), False)
    g.validate(CASH)
    return g


def quotes(g, last, held, allow):
    orders, live = [], []
    for level, side, qty, price in wanted(g, last, held, []):
        if (not allow and side == "BUY") or crosses(g.symbol, side, price, live):
            continue
        live.append(Order(str(level), g.symbol, side, qty, price))
        orders.append((level, side, qty, price))
    return orders


def simulate(day, checks, limits, width, rule, path, through, costs):
    g = grid(day[0].open, width)
    cash, fees, traded = CASH, D(0), D(0)
    held, orders, curve = [0] * 10, [], []
    sent = fills = resets = peak = 0
    pending = None
    end = max(day) + 1
    for i in range(end):
        if i == end - 5:
            orders = []
            pending = ("SELL", sum(held)) if any(held) else None
            sent += int(bool(pending))
        elif i in checks:
            # Requote at each half hour using only the previous completed bucket.
            last, vwap = checks[i]
            lower, upper = limits[i]
            if rule == "trend":
                target = 10 if last > max(upper, vwap) else 0
                delta = target - sum(held)
                pending = ("BUY" if delta > 0 else "SELL", abs(delta)) if delta else None
                sent += int(bool(pending))
            else:
                if rule == "up" and not any(held) and not resets and last > g.upper:
                    g = grid(last, width)
                    resets += 1
                orders = quotes(g, last, held, rule != "gate" or last >= lower)
                sent += len(orders)
        if i not in day:
            continue
        bar = day[i]
        # Leave one full minute for a signal or cancel/replace to reach the market.
        match = None
        if i % 30 and i != end - 5:
            if pending and bar.volume >= pending[1]:
                side, qty = pending
                px = bar.open + (costs.slippage if side == "BUY" else -costs.slippage)
                match = (None, side, qty, px)
                pending = None
            elif orders:
                match = first_fill(orders, bar, path, through)
                if match:
                    orders.remove(match)
        if match:
            level, side, qty, price = match
            fee = costs.fee(side, qty, price)
            fills += 1
            fees += fee
            traded += qty * price
            cash += (1 if side == "SELL" else -1) * qty * price - fee
            before = sum(held)
            if level is None:
                held = [int(side == "BUY")] * 10
            else:
                held[level] = int(side == "BUY")
            if cash < 0 or sum(held) - before != (qty if side == "BUY" else -qty):
                raise rp.ReplayError("Minute account mismatch.")
            peak = max(peak, sum(held))
        curve.append(cash + sum(held) * bar.close)
    if any(held) or pending:
        raise rp.ReplayError("Unable to flatten before close.")
    return dict(day=day[0].time.date(), strategy=rule, net=cash - CASH, fees=fees, orders=sent,
                fills=fills, turnover=traded / CASH, peak_shares=peak, resets=resets,
                drawdown_pct=round(100 * rp.drawdown([CASH] + curve), 6)), curve


def run(days):
    prior = []
    previous = None
    for day in days:
        checks = checkpoints(day)
        opening = day[0].open
        if len(prior) == 14:
            limits = {i: band.bounds(opening, previous, [moves[i] for _, moves in prior])
                      for i in checks}
            width = mean(w for w, _ in prior)
            for rule in ("fixed", "up", "gate", "trend"):
                for case, path, through, fee, slip in (
                    ("strict", "low", rp.CENT, ".01", ".01"),
                    ("high_first", "high", rp.CENT, ".01", ".01"),
                    ("touch", "low", D(0), ".01", ".01"),
                    ("stress", "low", rp.CENT, ".02", ".03"),
                ):
                    costs = rp.Costs(order=D(fee), slippage=D(slip))
                    row, curve = simulate(day, checks, limits, width, rule, path, through, costs)
                    yield dict(case=case, **row), curve
        previous = day[max(day)].close
        if max(day) == 389:
            span = max(b.high for b in day.values()) - min(b.low for b in day.values())
            prior.append((span / opening, {i: abs(c / opening - 1) for i, (c, _) in checks.items()}))
            prior = prior[-14:]


if __name__ == "__main__":
    rows, groups, curves = [], defaultdict(list), defaultdict(lambda: [CASH])
    for row, equity in run(sessions(SAMPLE)):
        rows.append(row)
        key = row["strategy"], row["case"]
        groups[key].append(row)
        offset = curves[key][-1] - CASH
        curves[key].extend(v + offset for v in equity)
    summary = []
    for (rule, case), items in groups.items():
        totals = {k: sum(r[k] for r in items)
                  for k in ("net", "fees", "orders", "fills", "turnover", "resets")}
        summary.append(dict(strategy=rule, case=case, sessions=len(items), **totals,
                            fill_pct=round(100 * totals["fills"] / totals["orders"], 3)
                            if totals["orders"] else "",
                            drawdown_pct=round(100 * rp.drawdown(curves[rule, case]), 5)))
    band.OUT.mkdir(exist_ok=True)
    history.csv_out(band.OUT / "minute.csv", rows)
    history.csv_out(band.OUT / "minute_summary.csv", summary)
