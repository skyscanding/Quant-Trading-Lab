"""Full-article body fetch (M0, optional).

Pulls each story's page and extracts readable text so the LLM layer (M1) and
archival get more than an RSS summary. Dependency-light: strips tags with
regex rather than adding readability/bs4. Concurrent, fail-open, truncated.
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from . import net
from .models import Headline

log = logging.getLogger("news_agent.article")

_UA = "Mozilla/5.0 (compatible; NewsAgent/1.0; +local)"
_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>",
                              re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def extract_text(html: str, max_chars: int = 20000) -> str:
    """Very light HTML -> text. Good enough for LLM context; not a full reader."""
    body = _SCRIPT_STYLE_RE.sub(" ", html)
    body = _TAG_RE.sub(" ", body)
    body = (body.replace("&nbsp;", " ").replace("&amp;", "&")
            .replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'")
            .replace("&quot;", '"'))
    body = _WS_RE.sub(" ", body).strip()
    return body[:max_chars]


def _fetch_one(client: httpx.Client, h: Headline, max_chars: int) -> None:
    fetched = net.safe_get(client, h.url)      # SSRF-guarded + byte-capped
    if fetched is None:
        return
    ctype = fetched.headers.get("content-type", "")
    if "html" not in ctype and "text" not in ctype:
        return
    h.article_text = extract_text(fetched.text, max_chars=max_chars)


def fetch_articles(headlines: list[Headline], workers: int = 6,
                   timeout: float = 20.0, max_chars: int = 20000) -> int:
    """Populate ``article_text`` in place. Returns how many were fetched."""
    targets = [h for h in headlines if h.url.startswith("http") and not h.article_text]
    if not targets:
        return 0
    n_workers = max(1, min(workers, len(targets)))
    with httpx.Client(timeout=timeout, headers={"User-Agent": _UA},
                      follow_redirects=False) as client:
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            list(pool.map(lambda h: _fetch_one(client, h, max_chars), targets))
    got = sum(1 for h in targets if h.article_text)
    log.info("fetched article bodies for %d/%d headlines", got, len(targets))
    return got
