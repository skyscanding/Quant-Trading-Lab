"""Safe HTTP fetch with SSRF protection + bounded reads.

Feed URLs, RSS ``<link>`` targets, scraped anchors, and user-added sources are
all partially attacker-influenced, and redirects can retarget a request. This
module refuses any URL (and any redirect hop) that resolves to a loopback,
private, link-local, or otherwise non-public address — closing the door on
``127.0.0.1`` services and the cloud metadata endpoint ``169.254.169.254`` —
and caps how many bytes a single response may pull into memory.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

log = logging.getLogger("news_agent.net")

DEFAULT_MAX_BYTES = 8_000_000     # 8 MB ceiling on any single response body
DEFAULT_MAX_REDIRECTS = 5


def is_public_http_url(url: str) -> bool:
    """True only if url is http(s) and every resolved IP is a public address."""
    try:
        p = urlparse(url)
    except Exception:  # noqa: BLE001
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except Exception as e:  # noqa: BLE001  (DNS failure, etc.)
        log.debug("dns resolution failed for %s: %s", p.hostname, e)
        return False
    for info in infos:
        ip = info[4][0]
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_reserved or addr.is_multicast or addr.is_unspecified):
            log.warning("blocked non-public address %s for host %s", ip, p.hostname)
            return False
    return True


@dataclass
class Fetched:
    status_code: int
    headers: dict
    content: bytes
    encoding: str | None = None

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")


def safe_get(client, url: str, *, max_redirects: int = DEFAULT_MAX_REDIRECTS,
             max_bytes: int = DEFAULT_MAX_BYTES) -> Fetched | None:
    """GET url, validating the host at every redirect hop and capping the read.

    ``client`` MUST be created with ``follow_redirects=False`` so we can vet
    each hop. Returns None (fail-open) on block, network error, 4xx/5xx, or
    too many redirects.
    """
    current = url
    for _ in range(max_redirects + 1):
        if not is_public_http_url(current):
            return None
        try:
            with client.stream("GET", current) as resp:
                if resp.is_redirect:
                    loc = resp.headers.get("location")
                    if not loc:
                        return None
                    current = urljoin(current, loc)   # resolve relative redirects
                    continue
                if resp.status_code >= 400:
                    return None
                data = bytearray()
                for chunk in resp.iter_bytes():
                    data += chunk
                    if len(data) >= max_bytes:
                        break
                return Fetched(resp.status_code, dict(resp.headers),
                               bytes(data[:max_bytes]), resp.encoding)
        except Exception as e:  # noqa: BLE001
            log.warning("fetch failed for %s: %s", current, e)
            return None
    log.warning("too many redirects starting from %s", url)
    return None
