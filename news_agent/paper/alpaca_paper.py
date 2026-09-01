"""Shadow paper-trading track (W4-K1) — strictly opt-in, strictly paper.

Mirrors accepted equity/ETF opportunities as bracket orders on Alpaca's
PAPER endpoint so forward-grading gains a broker-fill reality check. Safety
properties, enforced by tests:

- the ONLY base URL in this module is the paper endpoint; the live host
  never appears here and no caller can override the URL
- disabled unless ``NEWS_AGENT_PAPER_TRACK=1`` (explicit opt-in)
- FX and options are skipped (Alpaca equities only)
- everything fails open: an error logs and skips, never raises

This is a measurement instrument, not an execution path: the agent remains
alerts-only.
"""
from __future__ import annotations

import logging
import os

from ..config import _load_dotenv
from ..contracts.schemas import Opportunity

log = logging.getLogger("news_agent.paper")

PAPER_BASE_URL = "https://paper-api.alpaca.markets"
_ENABLE_ENV = "NEWS_AGENT_PAPER_TRACK"


def paper_track_enabled() -> bool:
    _load_dotenv()
    return os.environ.get(_ENABLE_ENV, "") == "1"


def _keys() -> tuple[str, str]:
    _load_dotenv()
    return (os.environ.get("ALPACA_API_KEY", ""),
            os.environ.get("ALPACA_SECRET_KEY")
            or os.environ.get("ALPACA_API_SECRET", ""))


def submit_shadow_orders(opportunities: list[Opportunity], *, qty: int = 1,
                         post_fn=None, enabled: bool | None = None) -> list[dict]:
    """Submit paper bracket orders for accepted equity/ETF opportunities.

    Returns audit records for what was submitted/skipped. ``post_fn`` is
    injectable for tests; the URL is composed here and only here.
    """
    if enabled is None:
        enabled = paper_track_enabled()
    if not enabled:
        return []
    key, secret = _keys()
    if not key or not secret:
        log.warning("paper track enabled but Alpaca keys missing")
        return []
    if post_fn is None:
        import httpx

        def post_fn(url, payload, headers):
            return httpx.post(url, json=payload, headers=headers, timeout=15.0)

    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    records: list[dict] = []
    for opp in opportunities:
        if opp.asset not in ("equity", "etf"):
            records.append({"id": opp.id, "status": "skipped",
                            "reason": f"asset {opp.asset} not paper-tradable"})
            continue
        side = "buy" if opp.direction == "long" else "sell"
        payload = {
            "symbol": opp.symbol, "qty": qty, "side": side,
            "type": "market", "time_in_force": "day",
            "order_class": "bracket",
            "take_profit": {"limit_price": round(opp.target, 2)},
            "stop_loss": {"stop_price": round(opp.stop, 2)},
        }
        try:
            resp = post_fn(f"{PAPER_BASE_URL}/v2/orders", payload, headers)
            ok = getattr(resp, "status_code", 0) in (200, 201)
            records.append({"id": opp.id, "status": "submitted" if ok
                            else f"http {getattr(resp, 'status_code', '?')}",
                            "side": side, "symbol": opp.symbol})
            log.info("paper bracket %s %s: %s", side, opp.symbol,
                     records[-1]["status"])
        except Exception as exc:  # noqa: BLE001  (shadow track never breaks anything)
            log.warning("paper order failed for %s: %s", opp.symbol, exc)
            records.append({"id": opp.id, "status": "error",
                            "reason": str(exc)[:120]})
    return records
