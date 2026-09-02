"""Ingestion-layer tests: models, sources registry, dedupe, fetch, article."""
from __future__ import annotations

import pytest

from tests.factories import make_rss

from news_agent import fetch as fetch_mod
from news_agent.article import extract_text
from news_agent.dedupe import deduplicate
from news_agent.fetch import fetch_all, fetch_feed
from news_agent.models import Headline, compute_content_hash
from news_agent.sources import (BUILTIN_FEEDS, FeedSource, add_user_source,
                                all_feeds, feeds_for, gnews_url, load_user_sources)


# --- models ------------------------------------------------------------------
def test_content_hash_is_vendor_independent_and_normalized():
    a = compute_content_hash("Nvidia Soars!", "Reuters")
    b = compute_content_hash("nvidia   soars", "Bloomberg")
    assert a == b                      # casing/punct/space + vendor-independent
    assert a != compute_content_hash("Fed holds rates", "Reuters")


def test_content_hash_non_ascii_titles_dont_collide():
    # CJK titles normalize to empty under the ASCII filter; must fall back to
    # the raw title so two distinct stories keep distinct hashes.
    assert compute_content_hash("英伟达大涨", "Sina") != \
        compute_content_hash("美联储维持利率", "Sina")


def test_to_dict_preserves_legacy_contract():
    h = Headline(title="t", url="u", vendor="v", section="Markets", published=None)
    keys = set(h.to_dict())
    # Exact keys Trading_agent's news_feed.py relies on must all be present.
    assert {"title", "url", "vendor", "section", "published", "age_hours",
            "score", "reason", "keyword_hits", "affects", "alternates"} == keys
    assert "article_text" not in h.to_dict()          # M0 field stays out of contract
    assert "article_text" in h.to_record()            # but is in the storage record


# --- sources -----------------------------------------------------------------
def test_gnews_url_scopes_site_and_day():
    url = gnews_url("reuters.com", "forex")
    assert "news.google.com/rss/search" in url
    assert "reuters.com" in url and "when%3A1d" in url


def test_builtin_registry_covers_fx_and_macro():
    sections = {f.section for f in BUILTIN_FEEDS}
    assert {"FX", "Macro", "Markets"} <= sections     # user asset classes covered


def test_feeds_for_filters_by_section():
    fx = feeds_for(BUILTIN_FEEDS, sections=["FX"])
    assert fx and all(f.section == "FX" for f in fx)


def test_add_and_load_user_source_roundtrip(tmp_path):
    path = tmp_path / "sources.json"
    src = FeedSource("My Blog", "Markets", "native", "https://blog/feed")
    add_user_source(path, src)
    loaded = load_user_sources(path)
    assert len(loaded) == 1
    assert loaded[0].vendor == "My Blog" and loaded[0].kind == "user"


def test_all_feeds_merges_user_over_builtin(tmp_path):
    path = tmp_path / "sources.json"
    add_user_source(path, FeedSource("Indie", "Technology", "native", "https://i/feed"))
    merged = all_feeds(path)
    assert any(f.vendor == "Indie" for f in merged)
    assert len(merged) == len(BUILTIN_FEEDS) + 1


def test_add_user_source_rejects_bad_mode(tmp_path):
    with pytest.raises(ValueError):
        add_user_source(tmp_path / "s.json",
                        FeedSource("X", "Markets", "bogus", "https://x"))


# --- dedupe ------------------------------------------------------------------
def test_deduplicate_clusters_near_identical(sample_headlines):
    out = deduplicate(sample_headlines, threshold=85)
    assert len(out) == 2               # two Nvidia dupes collapse; Fed stays
    rep = next(h for h in out if "Nvidia" in h.title)
    assert rep.alternates              # the other Nvidia attached as alternate


# --- article extraction ------------------------------------------------------
def test_extract_text_strips_tags_and_scripts():
    html = "<html><body><script>bad()</script><p>Hello &amp; world</p></body></html>"
    text = extract_text(html)
    assert "Hello & world" in text
    assert "bad()" not in text


def test_extract_text_truncates():
    assert len(extract_text("<p>" + "x" * 5000 + "</p>", max_chars=100)) == 100


# --- fetch (mocked network) --------------------------------------------------
def test_fetch_feed_parses_rss(monkeypatch):
    monkeypatch.setattr(fetch_mod, "_fetch_raw",
                        lambda url, client=None: make_rss(
                            title="Fed signals rate cut", link="https://ex.com/fed"))
    src = FeedSource("Reuters", "Macro", "native", "https://feed")
    items = fetch_feed(src)
    assert len(items) == 1
    assert items[0].title == "Fed signals rate cut"
    assert items[0].published is not None


def test_fetch_feed_scrape_mode_extracts_anchors(monkeypatch):
    html = ('<a href="/story-one">A very long headline about the stock market</a>'
            '<a href="/x">short</a>'
            '<a href="https://abs.com/2">Another sufficiently long market headline</a>')
    monkeypatch.setattr(fetch_mod, "_fetch_raw",
                        lambda url, client=None: html.encode("utf-8"))
    src = FeedSource("Scrape", "Markets", "scrape", "https://site.com/news")
    items = fetch_feed(src)
    assert len(items) == 2             # short anchor filtered out
    assert items[0].url == "https://site.com/story-one"   # relative resolved


def test_fetch_all_is_failopen(monkeypatch):
    def flaky(url, client=None):
        return make_rss() if "good" in url else None
    monkeypatch.setattr(fetch_mod, "_fetch_raw", flaky)
    sources = [FeedSource("Good", "Markets", "native", "https://good/feed"),
               FeedSource("Dead", "Markets", "native", "https://dead/feed")]
    items = fetch_all(sources, workers=2)
    assert len(items) == 1             # dead feed doesn't kill the run
