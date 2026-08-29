"""Feed registry: builtin curated sources + user-added sources.

Three fetch modes:
  - "native": the URL is a working RSS/Atom feed (parsed by feedparser).
  - "gnews" : a Google News RSS search URL (site- or topic-scoped, last 24h);
              gnews.py resolves the redirect links back to source URLs.
  - "scrape": an arbitrary HTML listing page; fetch.py best-effort extracts
              anchor links as headlines (fail-open).

Users add their own sources at runtime (persisted to ``output/sources.json``),
so coverage is not limited to this hardcoded set — that is the goal-4
"many user-provided OR self-discovered sources" primitive.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from urllib.parse import quote_plus

log = logging.getLogger("news_agent.sources")

SECTIONS = ("Business", "Technology", "World", "Markets", "Macro", "FX")
MODES = ("native", "gnews", "scrape")


def gnews_url(site: str, section_query: str) -> str:
    """Google News RSS scoped to one outlet + topic, last 24h."""
    q = f"site:{site} {section_query} when:1d"
    return ("https://news.google.com/rss/search?q="
            f"{quote_plus(q)}&hl=en-US&gl=US&ceid=US:en")


def gnews_topic_url(query: str) -> str:
    """Google News RSS for a broad topic (not site-scoped), last 24h."""
    q = f"{query} when:1d"
    return ("https://news.google.com/rss/search?q="
            f"{quote_plus(q)}&hl=en-US&gl=US&ceid=US:en")


@dataclass(frozen=True)
class FeedSource:
    vendor: str
    section: str                 # one of SECTIONS
    mode: str                    # one of MODES
    url: str
    tier: str = "premium"        # "premium" | "independent" | "user"
    kind: str = "builtin"        # "builtin" | "user"
    enabled: bool = True

    def key(self) -> str:
        return f"{self.vendor}|{self.section}|{self.url}"


# --- Native section feeds ----------------------------------------------------
NATIVE = [
    FeedSource("Financial Times", "Business",   "native", "https://www.ft.com/companies?format=rss"),
    FeedSource("Financial Times", "Technology", "native", "https://www.ft.com/companies/technology?format=rss"),
    FeedSource("Financial Times", "World",      "native", "https://www.ft.com/world?format=rss"),
    FeedSource("Wall Street Journal", "Business",   "native", "https://feeds.content.dowjones.io/public/rss/WSJcomUSBusiness"),
    FeedSource("Wall Street Journal", "Technology", "native", "https://feeds.content.dowjones.io/public/rss/RSSWSJD"),
    FeedSource("Wall Street Journal", "World",      "native", "https://feeds.content.dowjones.io/public/rss/RSSWorldNews"),
    FeedSource("The Economist", "Business",   "native", "https://www.economist.com/business/rss.xml"),
    FeedSource("The Economist", "Technology", "native", "https://www.economist.com/science-and-technology/rss.xml"),
    FeedSource("The Economist", "World",      "native", "https://www.economist.com/international/rss.xml"),
    # Markets-focused majors with reliable native RSS.
    FeedSource("CNBC", "Markets", "native", "https://www.cnbc.com/id/10000664/device/rss/rss.html"),
    FeedSource("CNBC", "Business", "native", "https://www.cnbc.com/id/10001147/device/rss/rss.html"),
    FeedSource("MarketWatch", "Markets", "native", "http://feeds.marketwatch.com/marketwatch/topstories/"),
]

# --- Google News RSS fallbacks (no reliable native feed) ---------------------
GNEWS = [
    FeedSource("Reuters", "Business",   "gnews", gnews_url("reuters.com", "business")),
    FeedSource("Reuters", "Technology", "gnews", gnews_url("reuters.com", "technology")),
    FeedSource("Reuters", "World",      "gnews", gnews_url("reuters.com", "world")),
    FeedSource("Reuters", "FX",         "gnews", gnews_url("reuters.com", "currencies forex dollar")),
    FeedSource("Bloomberg", "Business",   "gnews", gnews_url("bloomberg.com", "markets business")),
    FeedSource("Bloomberg", "Technology", "gnews", gnews_url("bloomberg.com", "technology")),
    FeedSource("Bloomberg", "World",      "gnews", gnews_url("bloomberg.com", "world politics")),
]

# --- Topic feeds for macro & FX (goal 7 + FX asset class) --------------------
TOPICS = [
    FeedSource("Google News", "Macro", "gnews",
               gnews_topic_url("Federal Reserve OR interest rate OR CPI inflation "
                               "OR nonfarm payrolls OR jobs report"), tier="independent"),
    FeedSource("Google News", "Macro", "gnews",
               gnews_topic_url("US economy OR Treasury yields OR recession OR GDP"),
               tier="independent"),
    FeedSource("Google News", "FX", "gnews",
               gnews_topic_url("forex OR currency OR US dollar OR EUR/USD OR USD/JPY "
                               "OR central bank"), tier="independent"),
    FeedSource("Google News", "World", "gnews",
               gnews_topic_url("geopolitics OR war OR sanctions OR oil supply"),
               tier="independent"),
]

# --- Independent / specialist outlets ----------------------------------------
INDEPENDENT = [
    FeedSource("SemiAnalysis",   "Technology", "native", "https://www.semianalysis.com/feed", tier="independent"),
    FeedSource("Ars Technica",   "Technology", "native", "https://feeds.arstechnica.com/arstechnica/index", tier="independent"),
    FeedSource("Hacker News",    "Technology", "native", "https://hnrss.org/frontpage", tier="independent"),
    FeedSource("Calculated Risk", "Business",  "native", "https://www.calculatedriskblog.com/feeds/posts/default", tier="independent"),
    FeedSource("The Big Picture", "Business",  "native", "https://ritholtz.com/feed/", tier="independent"),
    FeedSource("Federal Reserve", "Macro", "native", "https://www.federalreserve.gov/feeds/press_all.xml", tier="independent"),
]

BUILTIN_FEEDS: list[FeedSource] = NATIVE + GNEWS + TOPICS + INDEPENDENT


# --- User source persistence -------------------------------------------------
def load_user_sources(path: Path | None) -> list[FeedSource]:
    """Load user-added sources from a JSON file. Fail-open to []."""
    if not path or not Path(path).is_file():
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        log.warning("could not read user sources %s: %s", path, e)
        return []
    out: list[FeedSource] = []
    for row in data if isinstance(data, list) else []:
        try:
            out.append(FeedSource(
                vendor=str(row["vendor"]), section=str(row.get("section", "Business")),
                mode=str(row.get("mode", "native")), url=str(row["url"]),
                tier=str(row.get("tier", "user")), kind="user",
                enabled=bool(row.get("enabled", True))))
        except (KeyError, TypeError):
            continue
    return out


def save_user_sources(path: Path, sources: list[FeedSource]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    rows = [asdict(s) for s in sources if s.kind == "user"]
    Path(path).write_text(json.dumps(rows, indent=2), encoding="utf-8")


def add_user_source(path: Path, source: FeedSource) -> list[FeedSource]:
    """Add (or replace by key) a user source and persist. Returns the new list."""
    source = replace(source, kind="user", tier=source.tier or "user")
    if source.mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {source.mode!r}")
    existing = [s for s in load_user_sources(path) if s.key() != source.key()]
    existing.append(source)
    save_user_sources(path, existing)
    return existing


# --- Assembly ----------------------------------------------------------------
def all_feeds(user_sources_path: Path | None = None,
              include_disabled: bool = False) -> list[FeedSource]:
    """Builtin feeds + persisted user feeds (deduped by key)."""
    merged: dict[str, FeedSource] = {f.key(): f for f in BUILTIN_FEEDS}
    for s in load_user_sources(user_sources_path):
        merged[s.key()] = s          # user override wins on key clash
    feeds = list(merged.values())
    if not include_disabled:
        feeds = [f for f in feeds if f.enabled]
    return feeds


def feeds_for(feeds: list[FeedSource] | None = None,
              vendors: list[str] | None = None,
              sections: list[str] | None = None) -> list[FeedSource]:
    """Filter a feed list by vendor and/or section (both optional)."""
    out = feeds if feeds is not None else list(BUILTIN_FEEDS)
    if vendors:
        vset = {v.lower() for v in vendors}
        out = [f for f in out if f.vendor.lower() in vset]
    if sections:
        sset = {s.lower() for s in sections}
        out = [f for f in out if f.section.lower() in sset]
    return out
