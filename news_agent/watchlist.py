"""Watchlist lifecycle + news-driven discovery (W3-I1/I2).

States (stored as full history in ``watchlist_history``):

    WATCH       discovered via validated news tickers — worth polling
    FLAGGED     produced a candidate the firewall vetoed — interesting
    MONITORING  has an accepted opportunity — actively tracked
    DROPPED     stale: no fresh evidence for ``stale_days``

Rules: evidence only ever upgrades (WATCH < FLAGGED < MONITORING) or
re-affirms; the only downgrade is staleness -> DROPPED, and MONITORING is
exempt from it (an accepted idea may be a live position — dropping it would
silently disable its price surveillance; revisit when position/outcome
tracking exists). Every transition is recorded with a reason, so the UI can
show the full lifecycle.

I3 (source self-discovery with probation) is deferred to the W4 stretch.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from .models import utcnow

log = logging.getLogger("news_agent.watchlist")

STALE_DAYS = 7
_RANK = {"WATCH": 1, "FLAGGED": 2, "MONITORING": 3}
_REAFFIRM_AFTER_HOURS = 24.0        # bump a fresh-evidence symbol at most daily


def update_watchlist(store, *, items=(), accepted=(), vetoes=(),
                     now_fn=utcnow, stale_days: int = STALE_DAYS) -> dict:
    """Apply one refresh cycle's evidence to the watchlist. Returns changes."""
    now = now_fn()
    states = store.watchlist_states()
    changes: dict[str, list[str]] = {"added": [], "upgraded": [],
                                     "reaffirmed": [], "dropped": []}

    desired: dict[str, tuple[str, str]] = {}      # sym -> (state, reason)

    def propose(sym: str, state: str, reason: str) -> None:
        sym = (sym or "").strip().upper()
        if not sym:
            return
        cur = desired.get(sym)
        if cur is None or _RANK[state] > _RANK[cur[0]]:
            desired[sym] = (state, reason)

    for item in items:
        for sym in getattr(item, "tickers", ()) or ():
            propose(sym, "WATCH", "news discovery")
    for decision in vetoes:
        propose(getattr(decision, "symbol", ""), "FLAGGED",
                f"vetoed candidate ({getattr(decision, 'verdict', '')})")
    for opp in accepted:
        propose(opp.symbol, "MONITORING", f"opportunity {opp.id} accepted")

    changes["errors"] = []
    now_iso = now.isoformat()

    def apply(sym: str, state: str, reason: str, bucket: str) -> None:
        # one symbol's storage hiccup must not abort the rest of the sweep
        try:
            store.watchlist_set(sym, state, reason, at=now_iso)
            changes[bucket].append(sym)
        except Exception as exc:  # noqa: BLE001
            log.warning("watchlist write failed for %s: %s", sym, exc)
            changes["errors"].append(sym)

    for sym, (state, reason) in desired.items():
        current = states.get(sym)
        if current is None:
            apply(sym, state, reason, "added")
        elif _RANK[state] > _RANK[current["state"]]:
            apply(sym, state, reason, "upgraded")
        else:
            # same or lower evidence: re-affirm (bump the timestamp) at most
            # once a day so history stays readable
            at = datetime.fromisoformat(current["at"])
            if now - at >= timedelta(hours=_REAFFIRM_AFTER_HOURS):
                apply(sym, current["state"],
                      "re-affirmed by fresh evidence", "reaffirmed")

    horizon = now - timedelta(days=stale_days)
    for sym, info in states.items():
        if sym in desired:
            continue
        # MONITORING = an accepted (possibly live) opportunity — staleness
        # must never silently disable its price surveillance
        if info["state"] == "MONITORING":
            continue
        if datetime.fromisoformat(info["at"]) < horizon:
            apply(sym, "DROPPED", f"no evidence for {stale_days}d", "dropped")

    if any(changes.values()):
        log.info("watchlist: +%d added, %d upgraded, %d dropped",
                 len(changes["added"]), len(changes["upgraded"]),
                 len(changes["dropped"]))
    return changes
