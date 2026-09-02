"""Shared test factories.

Single home for the fixtures/builders that several test modules need, so no
test module imports from a sibling ``test_*`` module (D24). Import from here:

    from tests.factories import make_opp, make_item, report, bars, opp, CREATED

Every builder takes keyword overrides and returns a fully-formed contract
object, so callers vary only what the test cares about.
"""
from __future__ import annotations

import pandas as pd

from news_agent.contracts.schemas import (BacktestReport, NewsItem,
                                           Opportunity)

# --- Opportunity -------------------------------------------------------------

CREATED = "2026-09-01T20:00:00+00:00"


def make_opp(**overrides) -> Opportunity:
    """A vetted equity long Opportunity; override any field by keyword."""
    base = dict(id="nvda-long-abc123", asset="equity", symbol="NVDA",
                direction="long", entry_ref=100.0, stop=97.0, target=105.0,
                atr=2.0, score=0.6, thesis="AI demand",
                news_ids=("https://x/1",), firewall="pass", preset="normal",
                option_hint={"class": "call", "expiry_bucket": "2-6w",
                             "moneyness": "ATM"})
    base.update(overrides)
    return Opportunity(**base)


def opp(direction="long", stop=97.0, target=105.0, **kw) -> Opportunity:
    """Minimal Opportunity for replay/grading tests (no option hint)."""
    base = dict(id="t-1", asset="equity", symbol="NVDA", direction=direction,
                entry_ref=100.0, stop=stop, target=target, atr=2.0, score=0.6,
                thesis="t", news_ids=("u",), firewall="pass", preset="normal")
    base.update(kw)
    return Opportunity(**base)


# --- NewsItem ----------------------------------------------------------------

def make_item(title="Story", url="https://x/1", *, score=7.0, sentiment=None,
              direction=None, tickers=(), asset_class=None,
              thesis="") -> NewsItem:
    return NewsItem(title=title, url=url, vendor="Reuters", section="Markets",
                    published=None, age_hours=1.0, score=score,
                    sentiment=sentiment, direction=direction,
                    tickers=tuple(tickers), asset_class=asset_class,
                    thesis=thesis)


# --- BacktestReport ----------------------------------------------------------

def report(hit=0.6, rr=1.2, n=10, dd=0.05, period="p") -> BacktestReport:
    return BacktestReport(period=period, n_ideas=n, hit_rate=hit, avg_rr=rr,
                          max_dd=dd)


# --- price bars --------------------------------------------------------------

def bars(rows) -> pd.DataFrame:
    """rows: (date, open, high, low, close) -> OHLCV DataFrame."""
    idx = pd.DatetimeIndex([r[0] for r in rows])
    return pd.DataFrame({"open": [r[1] for r in rows],
                         "high": [r[2] for r in rows],
                         "low": [r[3] for r in rows],
                         "close": [r[4] for r in rows],
                         "volume": [1e6] * len(rows)}, index=idx)


# --- RSS payload -------------------------------------------------------------

RSS_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Test</title>
<item><title>{title}</title><link>{link}</link>
<pubDate>Wed, 27 Aug 2026 10:00:00 GMT</pubDate>
<description>{desc}</description></item>
</channel></rss>"""


def make_rss(title="Test headline about markets", link="https://ex.com/x",
             desc="body") -> bytes:
    return RSS_TEMPLATE.format(title=title, link=link, desc=desc).encode("utf-8")
