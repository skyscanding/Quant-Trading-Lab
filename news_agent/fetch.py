"""Fetch + normalize feeds — concurrent, fail-open.

Each source is fetched independently in a thread pool and wrapped in
try/except so one dead feed never kills the run. Supports three modes:
  - native : RSS/Atom via feedparser
  - gnews  : Google News RSS (redirect links resolved later by gnews.py)
  - scrape : arbitrary HTML listing page -> anchor links (best-effort)
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import parse_qs, urljoin, urlparse

import feedparser
import httpx

from . import net
from .models import Headline
from .sources import FeedSource

log = logging.getLogger("news_agent.fetch")

_UA = "Mozilla/5.0 (compatible; NewsAgent/1.0; +local)"
_TIMEOUT = 15.0
_ANCHOR_RE = re.compile(r'<a\s+[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                        re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def _to_utc(struct_time) -> datetime | None:
    if not struct_time:
        return None
    try:
        return datetime(*struct_time[:6], tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _clean_gnews_title(title: str, vendor: str) -> str:
    suffix = f" - {vendor}"
    if title.endswith(suffix):
        return title[: -len(suffix)].strip()
    if " - " in title:
        head, _, tail = title.rpartition(" - ")
        if len(tail) < 40 and head:
            return head.strip()
    return title.strip()


def _unwrap_gnews_url(link: str) -> str:
    try:
        parsed = urlparse(link)
        if "news.google.com" in parsed.netloc:
            qs = parse_qs(parsed.query)
            if "url" in qs and qs["url"]:
                return qs["url"][0]
    except Exception:  # noqa: BLE001
        pass
    return link


def _fetch_raw(url: str, client: httpx.Client | None = None) -> bytes | None:
    """SSRF-guarded, size-capped GET. Returns raw bytes or None (fail-open)."""
    if client is None:                       # standalone call (tests / one-off)
        with httpx.Client(timeout=_TIMEOUT, headers={"User-Agent": _UA},
                          follow_redirects=False) as c:
            fetched = net.safe_get(c, url)
    else:
        fetched = net.safe_get(client, url)
    return fetched.content if fetched else None


def _parse_rss(raw: bytes, source: FeedSource, limit: int) -> list[Headline]:
    parsed = feedparser.parse(raw)
    if parsed.bozo and not parsed.entries:
        log.warning("unparseable feed (%s / %s): %s",
                    source.vendor, source.section, parsed.bozo_exception)
        return []
    out: list[Headline] = []
    for entry in parsed.entries[:limit]:
        title = entry.get("title", "").strip()
        link = entry.get("link", "").strip()
        if not title or not link:
            continue
        if source.mode == "gnews":
            title = _clean_gnews_title(title, source.vendor)
            link = _unwrap_gnews_url(link)
        published = _to_utc(entry.get("published_parsed")) \
            or _to_utc(entry.get("updated_parsed"))
        out.append(Headline(
            title=title, url=link, vendor=source.vendor,
            section=source.section, published=published,
            summary=entry.get("summary", "").strip()))
    return out


def _scrape_html(raw: bytes, source: FeedSource, limit: int) -> list[Headline]:
    """Best-effort: pull anchor links off an HTML listing page.

    No timestamps available, so published=None (age filter keeps None items).
    Intentionally conservative: absolute http(s) links with link text long
    enough to plausibly be a headline. Fail-open — returns whatever it finds.
    """
    try:
        html = raw.decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return []
    seen: set[str] = set()
    out: list[Headline] = []
    for href, inner in _ANCHOR_RE.findall(html):
        title = _TAG_RE.sub("", inner)
        title = re.sub(r"\s+", " ", title).strip()
        url = urljoin(source.url, href.strip())
        if not title or len(title) < 30 or not url.startswith("http"):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append(Headline(title=title, url=url, vendor=source.vendor,
                            section=source.section, published=None))
        if len(out) >= limit:
            break
    return out


def fetch_feed(source: FeedSource, client: httpx.Client | None = None,
               limit: int = 40) -> list[Headline]:
    """Fetch and normalize one source. Returns [] on any failure."""
    raw = _fetch_raw(source.url, client)
    if raw is None:
        return []
    try:
        if source.mode == "scrape":
            items = _scrape_html(raw, source, limit)
        else:
            items = _parse_rss(raw, source, limit)
    except Exception as e:  # noqa: BLE001
        log.warning("parse failed (%s/%s): %s", source.vendor, source.section, e)
        return []
    log.info("%-18s %-10s -> %d items", source.vendor, source.section, len(items))
    return items


def fetch_all(sources: list[FeedSource], limit: int = 40,
              workers: int = 8) -> list[Headline]:
    """Fetch every source concurrently. One dead feed never kills the run."""
    if not sources:
        return []
    headlines: list[Headline] = []
    failures: list[FeedSource] = []
    n_workers = max(1, min(workers, len(sources)))
    # One pooled client shared across the thread pool (httpx.Client is
    # thread-safe); follow_redirects=False so net.safe_get vets every hop.
    with httpx.Client(timeout=_TIMEOUT, headers={"User-Agent": _UA},
                      follow_redirects=False) as client:
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            results = pool.map(
                lambda s: (s, fetch_feed(s, client, limit=limit)), sources)
            for src, items in results:
                if items:
                    headlines.extend(items)
                else:
                    failures.append(src)
    if failures:
        log.warning("%d feed(s) returned nothing: %s", len(failures),
                    ", ".join(f"{f.vendor}/{f.section}" for f in failures))
    return headlines
