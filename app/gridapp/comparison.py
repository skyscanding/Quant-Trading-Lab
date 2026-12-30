"""Offline experiments. Only this module enables the two experimental rules."""

import argparse
import json
from collections import Counter
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from . import replay as rp
from .engine import Engine
from .store import NY


def signal(previous_days, closes):
    if len(previous_days) < 50:
        return "warmup"
    prices = [closes.get(day) for day in previous_days[-50:]]
    if None in prices:
        return "missing"
    return "below" if 50 * prices[-1] < sum(prices) else "allow"


class StudyEngine(Engine):
    blocked = moving = False
    pending = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.resets = []
        self.skipped_resets = 0
        self.restricted = set()

    def _send(self, o):
        if self.blocked and o.side == "BUY":
            return
        return super()._send(o)

    def _trade(self):
        if self.blocked and self.running:
            buys = [o for o in self._grid_live() if o.side == "BUY"]
            self.restricted.update(o.id for o in buys)
            if buys:
                self._cancel_pending(self._request_cancel(buys))
        if self.moving and self.running:
            now = self.clock().astimezone(NY)
            q = self.quotes[self.grid.symbol]
            if (q.time == now and q.last > self.grid.upper and not self.cancelling
                    and not self.confirming and not self._position(self.grid.symbol)
                    and not any(self.held)
                    and (not self.resets or self.resets[-1]["day"] != str(now.date()))):
                live = self._grid_live()
                if all(o.status == "SUBMITTED" and not o.filled for o in live):
                    proposed = rp.fixed_grid(q.last, self.grid.symbol)
                    if proposed.cost > proposed.budget or proposed.budget > self.cash:
                        self.skipped_resets += 1
                        return super()._trade()
                    self.pending = now, q.last, self.cash, live
                    self.stop()
                    return
        super()._trade()

    def cycle(self):
        super().cycle()
        if self.pending is None or self.state != "Stopped":
            return
        at, price, cash, orders = self.pending
        if (self.failures or self.cancelling or self._grid_live() or any(self.held)
                or self._position(self.grid.symbol) or cash != self.cash
                or any(self.broker.book[o.id].status != "CANCELED" for o in orders)
                or self.clock() - at > rp.BURST[-1]):
            raise rp.ReplayError("Cannot restart after an uncertain cancellation or a late fill.")
        grid = rp.fixed_grid(price, self.grid.symbol)
        self.start(grid)
        self.broker.floor = grid.floor
        self.resets.append(dict(day=str(at.date()), trigger=at.isoformat(),
                                restart=self.clock().astimezone(NY).isoformat(),
                                price=str(price), cash_before=str(cash), cash_after=str(self.cash),
                                shares_before=0, shares_after=sum(self.held), cancelled=len(orders),
                                levels=list(map(str, grid.lines)), commitment=str(grid.cost),
                                floor=str(grid.floor)))
        self.pending = None


class Study(rp.Replay):
    engine_type = StudyEngine

    def session(self, bars, *, blocked):
        self.engine.blocked = blocked
        for bar in bars:
            self.step(bar)
        self._close()  # confirm DAY expiry under this session's signal

    def _verify(self):
        self.grid = self.engine.grid
        super()._verify()
        if self.engine.pending is not None:
            self.stopped_at = None  # a planned reset is not a terminal floor stop


def hold(bars, cash, costs):
    """First grid decision at 10:30. Use the next interval open and whole shares."""
    entry = bars[1]
    if entry.time != bars[0].time + rp.HOUR or not entry.volume:
        raise rp.ReplayError("Missing benchmark entry.")
    price = entry.open + costs.slippage
    qty = int(cash // price)
    while qty and qty * price + costs.fee("BUY", qty, price) > cash:
        qty -= 1
    if not qty or qty > entry.volume:
        raise rp.ReplayError("Cannot fill the benchmark order.")
    fee = costs.fee("BUY", qty, price)
    remaining = cash - qty * price - fee
    fill = rp.Fill(entry.time, 1, None, "BUY", qty, price, fee, remaining, qty,
                   "FILLED", entry.time, entry.time)
    curve = []
    for i, bar in enumerate(bars):
        at = min(bar.time + rp.HOUR, rp.close_at(bar.time.date()))
        balance, shares = (remaining, qty) if i else (cash, 0)
        value = shares * bar.close
        equity = balance + value
        curve.append((at, balance, shares, bar.close, equity, value / equity))
    return curve, [fill]


def periods(days, curve, fills, initial, study=None, restrictions=None):
    split = len(days) // 2
    orders = study.db.orders() if study else []
    result = {}
    for label, dates in [("full", days), ("first", days[:split]), ("second", days[split:])]:
        chosen = set(dates)
        rows = [p for p in curve if p[0].astimezone(NY).date() in chosen]
        trades = [f for f in fills if f.bar.date() in chosen]
        start = result["first"]["end_equity"] if label == "second" else initial
        equity = [p[4] for p in rows]
        mean = sum(equity) / len(rows)
        utilization = sum(p[5] for p in rows) / len(rows)
        ret = equity[-1] / start - 1
        active = {p[0].astimezone(NY).date() for p in rows if p[2]}
        placed = [o for o in orders if o.created.astimezone(NY).date() in chosen]
        submitted = len(placed) if study else len(trades)
        done = sum(o.status == "FILLED" for o in placed) if study else len(trades)
        blocked = Counter((restrictions or {}).get(d, "allow") for d in dates)
        cancelled = [o for o in placed if o.side == "BUY" and o.status == "CANCELED"]
        result[label] = dict(
            start_equity=start, end_equity=equity[-1], net=equity[-1] - start,
            return_pct=ret * 100, drawdown_pct=rp.drawdown([start] + equity) * 100,
            fees=sum((f.fee for f in trades), D(0)), mean_use_pct=utilization * 100,
            return_per_use=ret / utilization if utilization else None,
            peak_shares=max(p[2] for p in rows), end_shares=rows[-1][2],
            sessions=len(dates), bars=len(rows), observed_days=len({p[0].date() for p in rows}),
            active_days=len(chosen & study.active) if study else len(active),
            invested_days=len(active), filtered_days=len(dates) - blocked["allow"],
            missing_days=blocked["missing"], below_days=blocked["below"],
            cancelled_buys=len(cancelled),
            filter_cancels=sum(o.id in study.engine.restricted for o in cancelled)
            if restrictions else 0,
            orders=submitted, fills=len(trades), fill_pct=D(100)*done/submitted if submitted else None,
            turnover=sum((f.qty * f.price for f in trades), D(0)) / mean,
            resets=sum(date.fromisoformat(r["day"]) in chosen for r in study.engine.resets)
            if isinstance(study, Study) else 0,
        )
    return result


def save(path, data):
    path.write_text(json.dumps(data, indent=2, default=lambda x: format(x, ".8f"),
                               allow_nan=False), encoding="utf-8")


def compare(path, out, *, closes=None):
    baseline, original = rp.baseline(path)
    rp.write(baseline, original, out / "A")
    bars, _ = rp.load(path)
    by_day, calendar, _, warm = rp.window(bars)
    days = [d for d in calendar if d > warm]
    if closes is None:
        closes = {d: by_day[d][-1].close for d in calendar
                  if by_day[d] and by_day[d][-1].time == rp.starts(d)[-1]}
    signals = {d: signal(calendar[:i], closes) for i, d in enumerate(calendar) if d > warm}
    cash, costs = baseline.start_cash, baseline.broker.costs
    variants = {"A": periods(days, baseline.equity, baseline.broker.fills, cash, baseline)}
    evaluation = [b for b in bars if b.time.date() > warm]
    curve, fills = hold(evaluation, cash, costs)
    rp.write_curve(fills, curve, out / "C")
    variants["C"] = periods(days, curve, fills, cash)
    save(out / "signals.json", {str(k): v for k, v in signals.items()})
    for name in ("B", "D"):
        r = Study(baseline.grid, cash=cash, costs=costs)
        r.engine.moving = name == "D"
        for day in days:
            r.session(by_day[day], blocked=name == "B" and signals[day] != "allow")
        r.finish()
        book = rp.accounts(cash, r.broker.fills, bars[-1].close)
        for message in r.warnings:
            if not message.startswith("Waiting up to 60 seconds for the account to confirm a recent sale."):
                raise rp.ReplayError(message)
        if (r.db.orders(live=True) or r.engine.pending
                or book["cash"] != r.broker.balance or book["shares"] != r.equity[-1][2]
                or book["net"] != r.equity[-1][4] - cash):
            raise rp.ReplayError(f"Unresolved orders or accounting discrepancy in {name}.")
        measures = periods(days, r.equity, r.broker.fills, cash, r, signals if name == "B" else None)
        variants[name] = measures
        stop = r.stopped_at[0].astimezone(NY).isoformat() if r.stopped_at else None
        rp.write(r, dict(stop=stop, reason=r.stopped_at[1] if stop else None,
                         notices=dict(r.warnings), ledger={k: str(v) for k, v in book.items()},
                         resets=r.engine.resets,
                         skipped=dict(Counter(s.reason for s in r.broker.skipped)),
                         outside=len(r.broker.outside)), out / name)
    report = dict(symbol="AAPL", start=str(days[0]), split=str(days[len(days)//2]),
                  end=str(days[-1]), sha256=original["data"]["sha256"],
                  costs=original["parameters"]["costs"], variants=variants)
    save(out / "summary.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    compare(args.csv, args.out)
