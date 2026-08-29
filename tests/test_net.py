"""SSRF guard + safe_get redirect-validation tests (no real network)."""
from __future__ import annotations

import ipaddress

import pytest

from news_agent import net


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """Resolve IP-literal hosts (v4 or v6) to themselves, named hosts to a
    public IP — so tests exercise is_public_http_url's classification without
    real DNS."""
    def getaddrinfo(host, port, *a, **kw):
        try:
            ipaddress.ip_address(host)
            ip = host                          # already a literal IP
        except ValueError:
            ip = "93.184.216.34"               # named host -> public
        return [(2, 1, 6, "", (ip, port or 80))]
    monkeypatch.setattr(net.socket, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize("url,ok", [
    ("https://example.com/feed", True),
    ("http://example.com/feed", True),
    ("ftp://example.com/x", False),          # non-http scheme
    ("http://127.0.0.1/admin", False),       # loopback
    ("http://10.0.0.5/x", False),            # private
    ("http://169.254.169.254/latest/meta-data", False),  # cloud metadata (link-local)
    ("http://[::1]/x", False),               # ipv6 loopback
    ("not-a-url", False),
])
def test_is_public_http_url(url, ok):
    assert net.is_public_http_url(url) is ok


# --- fake httpx client for safe_get -----------------------------------------
class _Stream:
    def __init__(self, resp):
        self.resp = resp

    def __enter__(self):
        return self.resp

    def __exit__(self, *a):
        return False


class _Resp:
    def __init__(self, status=200, headers=None, body=b"", is_redirect=False):
        self.status_code = status
        self.headers = headers or {}
        self._body = body
        self.is_redirect = is_redirect
        self.encoding = "utf-8"

    def iter_bytes(self, *a):
        yield self._body


class _Client:
    def __init__(self, responses):
        self._responses = list(responses)
        self.urls = []

    def stream(self, method, url):
        self.urls.append(url)
        return _Stream(self._responses.pop(0))


def test_safe_get_reads_body_and_caps():
    client = _Client([_Resp(body=b"x" * 100)])
    out = net.safe_get(client, "https://example.com/a", max_bytes=10)
    assert out is not None
    assert len(out.content) == 10                 # capped


def test_safe_get_blocks_redirect_to_private_host():
    # First hop is public and redirects to loopback -> must be refused.
    client = _Client([_Resp(status=302, is_redirect=True,
                            headers={"location": "http://127.0.0.1/secret"})])
    assert net.safe_get(client, "https://example.com/a") is None


def test_safe_get_follows_public_redirect():
    client = _Client([
        _Resp(status=302, is_redirect=True,
              headers={"location": "https://example.com/final"}),
        _Resp(body=b"ok"),
    ])
    out = net.safe_get(client, "https://example.com/a")
    assert out is not None and out.content == b"ok"
    assert client.urls[-1] == "https://example.com/final"


def test_safe_get_returns_none_on_4xx():
    assert net.safe_get(_Client([_Resp(status=404)]), "https://example.com/a") is None
