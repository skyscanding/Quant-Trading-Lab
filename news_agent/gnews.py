"""Resolve Google News RSS redirect links to their real source URLs.

Lifted from the original news-agent (unchanged logic). Google News RSS wraps
every article in a ``news.google.com/rss/articles/CBMi...`` link whose real
destination is protobuf-encoded; recovering it needs a two-step handshake
against Google's internal batchexecute endpoint. FAIL OPEN, CONCURRENT, CACHED.
"""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from .models import Headline

log = logging.getLogger("news_agent.gnews")

_UA = "Mozilla/5.0 (compatible; NewsAgent/1.0; +local)"
_BATCH_URL = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
_SIG_RE = re.compile(r'data-n-a-sg="([^"]+)"')
_TS_RE = re.compile(r'data-n-a-ts="([^"]+)"')


def is_gnews_url(url: str) -> bool:
    try:
        return urlparse(url).netloc.endswith("news.google.com")
    except Exception:  # noqa: BLE001
        return False


def article_id(url: str) -> str | None:
    """Extract the CBMi... article id from a Google News articles/read link."""
    try:
        parts = urlparse(url).path.strip("/").split("/")
    except Exception:  # noqa: BLE001
        return None
    if len(parts) >= 2 and parts[-2] in ("articles", "read") and parts[-1]:
        return parts[-1]
    return None


def _build_payload(art_id: str, ts: int, sig: str) -> str:
    inner = [
        "garturlreq",
        [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1,
          None, None, None, None, None, 0, 1],
         "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
        art_id, ts, sig,
    ]
    req = [[["Fbv4je", json.dumps(inner), None, "generic"]]]
    return "f.req=" + quote(json.dumps(req))


def parse_batch_response(text: str) -> str | None:
    """Pull the decoded URL out of a batchexecute response body.

    The body is Google's anti-JSON-hijack format: a ``)]}'`` guard line, then
    LENGTH-FRAMED chunks — a decimal byte-count line followed by a single-line
    JSON array. Splitting on blank lines does NOT isolate those frames, so we
    scan every line that looks like a JSON array (starts with ``[``) and try to
    parse it. The Fbv4je row's payload holds the real article URL.
    """
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("[") or ("Fbv4je" not in line and "garturlres" not in line):
            continue
        try:
            arr = json.loads(line)
        except json.JSONDecodeError:
            continue
        for row in arr:
            if isinstance(row, list) and len(row) > 2 and row[1] == "Fbv4je":
                try:
                    payload = json.loads(row[2])
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(payload, list) and len(payload) > 1:
                    url = payload[1]
                    if isinstance(url, str) and url.startswith("http"):
                        return url
    return None


def _decode_one(client: httpx.Client, art_id: str) -> str | None:
    try:
        page = client.get(f"https://news.google.com/rss/articles/{art_id}")
        page.raise_for_status()
        sig = _SIG_RE.search(page.text)
        ts = _TS_RE.search(page.text)
        if not (sig and ts):
            return None
        body = _build_payload(art_id, int(ts.group(1)), sig.group(1))
        resp = client.post(
            _BATCH_URL,
            headers={"content-type":
                     "application/x-www-form-urlencoded;charset=UTF-8"},
            content=body,
        )
        resp.raise_for_status()
        return parse_batch_response(resp.text)
    except Exception as e:  # noqa: BLE001
        log.debug("decode failed for %s: %s", art_id, e)
        return None


def _decode_many(art_ids: list[str], workers: int, timeout: float) -> dict[str, str]:
    out: dict[str, str] = {}
    n_workers = max(1, min(workers, len(art_ids)))
    with httpx.Client(timeout=timeout, headers={"User-Agent": _UA},
                      follow_redirects=True) as client:
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            for aid, url in zip(art_ids,
                                pool.map(lambda a: _decode_one(client, a), art_ids)):
                if url:
                    out[aid] = url
    return out


def _load_cache(path: Path | None) -> dict[str, str]:
    if not path or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_cache(path: Path | None, cache: dict[str, str]) -> None:
    if not path:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cache, indent=0), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log.debug("could not write gnews cache: %s", e)


def resolve_links(headlines: list[Headline], workers: int = 8,
                  cache_path: Path | None = None, timeout: float = 20.0) -> int:
    """Rewrite Google News links (and alternates) to real source URLs in place."""
    ids: dict[str, str] = {}

    def note(url: str) -> None:
        if is_gnews_url(url):
            aid = article_id(url)
            if aid:
                ids[aid] = url

    for h in headlines:
        note(h.url)
        for a in h.alternates:
            note(a.get("url", ""))

    if not ids:
        return 0

    cache = _load_cache(cache_path)
    todo = [aid for aid in ids if aid not in cache]
    log.info("resolving google-news links: %d to fetch, %d cached",
             len(todo), len(ids) - len(todo))

    if todo:
        cache.update(_decode_many(todo, workers=workers, timeout=timeout))
        _save_cache(cache_path, cache)

    def swap(url: str) -> str:
        aid = article_id(url) if is_gnews_url(url) else None
        return cache.get(aid, url) if aid else url

    resolved = 0
    for h in headlines:
        new = swap(h.url)
        if new != h.url:
            h.url = new
            resolved += 1
        for a in h.alternates:
            a["url"] = swap(a.get("url", ""))

    unresolved = len(ids) - sum(1 for aid in ids if aid in cache)
    log.info("resolved %d/%d google-news links (%d still redirect)",
             len(ids) - unresolved, len(ids), unresolved)
    return resolved
