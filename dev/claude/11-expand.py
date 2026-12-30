"""Build Task 11 entry signals from a pinned local OHLCV release. No network I/O."""
import sys
from collections import defaultdict
from dataclasses import replace
from decimal import Decimal as D
from hashlib import file_digest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
from gridapp import history as h, selection as s, trend as t, universe as u, weak_markets as w  # noqa: E402

CACHE = ROOT / "state" / "task11"


def load(name, digest, **kwargs):
    path = CACHE / (name + ".parquet")
    with path.open("rb") as f:
        if file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"Unexpected {name} release")
    return pd.read_parquet(path, **kwargs)


def build(spy):
    members = load("membership_intervals", "a68fc79922980db6545d2d23e2e2ad8ac90c0a03072efeeb3dcbe1f73349998b")
    days = list(spy)
    dates = pd.DatetimeIndex(days)
    first = dates.searchsorted("2007-01-01") - 1
    recent = dates.searchsorted("2016-01-01") - 1
    pools = {d: {} for d in days[first:]}
    ranges = defaultdict(list)
    for r in members.itertuples():
        a = max(first, dates.searchsorted(r.start))
        b = len(days) if pd.isna(r.end) else dates.searchsorted(r.end)
        if a < b:
            ranges[r.ticker].append((a, b))
    data = load("prices", "07581a70b780ba844f1ef0f440c594d1252d6ea1ea32333629c603d9a64923c6",
                columns=["ticker", "date", "source", "high", "low", "close", "volume", "stock_splits"],
                filters=[("date", ">=", dates[0])])
    data = data[data.ticker.isin(ranges)]
    audit, liquid = [], set()
    actions, terminal = defaultdict(dict), defaultdict(dict)
    market = pd.Series([float(x) for x in spy.values()], index=dates).pct_change(63)
    for sym, group in data.groupby("ticker"):
        included = np.zeros(len(days), dtype=bool)
        for a, b in ranges[sym]:
            included[a:b] = True
        bars = group.set_index("date").sort_index()
        source = bars.source[~bars.source.str.endswith(("-splice", "-patch"))].mode().iloc[0]
        splits = bars.stock_splits.fillna(0).replace(0, 1)
        if (splits <= 0).any() or not np.isfinite(splits).all():
            raise ValueError(f"Bad split for {sym}")
        scale = splits[::-1].cumprod()[::-1].shift(-1, fill_value=1)
        if source in ("tiingo", "wiki", "crsp"):
            bars[["high", "low", "close"]] = bars[["high", "low", "close"]].div(scale, axis=0)
            bars["volume"] *= scale
        # Only a terminal source record can trigger the last-mark recovery proxy.
        final = dates.searchsorted(bars.index[-1])
        if final+1 < len(days) and dates[final] == bars.index[-1]:
            terminal[days[final+1]][sym] = D(str(bars.close.iloc[-1]*scale.iloc[-1]))
        for when, ratio in splits[splits % 1 != 0].items():
            if when in dates:
                actions[when.date()][sym] = D(str(bars.close.at[when]*scale.at[when]*ratio))
        bars = bars.reindex(dates)
        scale = scale.reindex(dates)
        c, hi, lo, vol = bars.close, bars.high, bars.low, bars.volume
        valid = (lo > 0) & (lo <= c) & (c <= hi) & np.isfinite(hi)
        ready = valid.rolling(200).sum().eq(200) & included
        prev = c.shift()
        tr = np.maximum(hi, prev) - np.minimum(lo, prev)
        atr = tr.shift().rolling(14).mean()
        top = hi.shift().rolling(20).max()
        floor = lo.where(valid).shift().rolling(10).min()
        rel = c.pct_change(63, fill_method=None) - market
        # Recheck near-threshold and positive candidates with the original Decimal rules.
        hits = ready & (c > top) & (atr > 0) & (tr >= float(s.THRESHOLD)*atr-1e-9) & (rel >= -1e-12)
        readings = {}
        quotes = bars[["close", "high", "low"]].to_numpy()
        for i in np.flatnonzero(hits):
            factor = D(str(round(scale.iat[i], 10)))
            history = [t.Day(D(str(a)), D(str(b)), D(str(c0)), factor)
                       for a, b, c0 in quotes[i-63:i+1].tolist()]
            reading = s.measure(history, spy[days[i]] / spy[days[i-63]] - 1)
            if s.candidates({sym: reading}, "risk"):
                readings[i] = reading
            else:
                hits.iat[i] = False
        rvol = vol.where(vol > 0).shift().rolling(20).mean()
        active = hits & (vol >= 1.5*rvol)
        audit.append(dict(symbol=sym, source=source, member_days=included.sum(),
                          invalid_days=(included & ~valid).sum(), ready_days=ready.sum(),
                          member_since_2016=included[recent:].sum(), ready_since_2016=ready.iloc[recent:].sum(),
                          hits_since_2016=hits.iloc[recent:].sum(),
                          hits=hits.sum(), rvol_hits=active.sum(),
                          volume_missing=(hits & (rvol.isna() | ~(vol > 0))).sum()))
        # Cache marks only from a candidate through the close following its exit.
        # A close can mark inventory even if an incomplete channel prevents a new exit signal.
        selling = floor.notna() & (c < floor)
        idx = np.arange(len(days))
        held = np.maximum.accumulate(np.where(hits, idx, -1)) > np.maximum.accumulate(
            np.where(selling, idx, -1))
        needed = held | np.r_[False, held[:-1]] | np.r_[False, False, held[:-2]]
        for i in np.flatnonzero(needed & (c > 0) & np.isfinite(c)):
            d = days[i]
            if i in readings:
                pools[d][sym] = readings[i]
                if active.iat[i]:
                    liquid.add((d, sym))
                continue
            factor = D(str(round(scale.iat[i], 10)))
            pools[d][sym] = s.Reading(D(str(c.iat[i]))*factor, factor, D(0), D(0), None,
                                      D(0), D(0), False, bool(selling.iat[i]))
    if {r["symbol"] for r in audit} != set(ranges):
        raise ValueError("Missing entire member histories")
    w.OUT.mkdir(exist_ok=True)
    h.csv_out(w.OUT / "coverage.csv", audit)
    return pools, liquid, actions, terminal


def panels(original, full, liquid, actions, terminal):
    common = {d: full[d] for d in original}
    added = {d: {k: r for k, r in pool.items() if k not in u.SYMBOLS} for d, pool in common.items()}

    def settlements(fraction):
        return {d: actions.get(d, {}) | {k: price*fraction for k, price in terminal.get(d, {}).items()}
                for d in actions.keys() | terminal.keys()}

    base = settlements(D(1))
    others = {d: {k: v for k, v in pool.items() if k not in u.SYMBOLS} for d, pool in base.items()}
    yield "original", original, None
    yield "member_control", {d: {k: r for k, r in pool.items() if k in u.SYMBOLS}
                             for d, pool in common.items()}, base
    yield "historical", common, base
    yield "additional", added, others
    yield "union", {d: original[d] | added[d] for d in original}, others
    yield "rvol", {d: {k: replace(r, breakout=False) if r.breakout and (d, k) not in liquid else r
                       for k, r in pool.items()} for d, pool in common.items()}, base
    yield "long_history", full, base
    stress = settlements(D(".8"))
    yield "historical_haircut", common, stress
    yield "long_haircut", full, stress


if __name__ == "__main__":
    original, spy = s.inputs()
    w.report(panels(original, *build(spy)), spy)
