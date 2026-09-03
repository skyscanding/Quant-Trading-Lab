"""LLM analysis: per-story direction / tickers / thesis extraction (M1, W1-B).

Runs the ``analyze`` role over ranked headlines and enriches each into a
``NewsItem`` v2 with sentiment, direction (long/short), extracted tickers,
asset_class, and a one-line thesis. This deliberately relaxes M0's
"never invent tickers" rule (the goal-5 asset-discovery unlock) — so every
extracted symbol passes a **validation gate**: it is checked against a real
quote (``data.quotes.validate_symbol``, cached) and hallucinated tickers are
dropped before anything downstream trusts them.

Fail-open: if the ``analyze`` role is unavailable, or a chunk errors, the
affected headlines still become valid ``NewsItem`` records carrying only their
M0 fields (direction=None, tickers=()).
"""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .contracts.schemas import ASSET_CLASSES, DIRECTIONS, NewsItem
from .models import Headline
from .rank import _salvage_objects  # reuse the truncated-JSON salvage

log = logging.getLogger("news_agent.analyze")

_SYSTEM_ANALYZE = """You are a markets analyst. For each headline decide how it \
bears on tradable US assets. Return ONLY JSON, no prose or code fences:
{"items":[{"id":<int>,"sentiment":<float -1..1>,"direction":"long|short|none",\
"tickers":["NVDA"],"asset_class":"equity|etf|fx|option|none","thesis":"<=20 words"}]}
Rules:
- sentiment: -1 (very bearish) .. +1 (very bullish) for the primary asset.
- direction: the trade the news implies; "none" if unclear or not tradable.
- tickers: real US-listed symbols (or FX pairs like EURUSD) the news is about — \
the actual symbol, not the company name. Empty if none is clearly implied.
- asset_class: of the primary ticker; "none" if unclear.
- Be decisive, but do NOT fabricate tickers you are unsure exist."""


def _build_prompt(headlines: list[Headline]) -> str:
    lines = ["HEADLINES:"]
    for i, h in enumerate(headlines):
        summary = (h.summary[:200] + "…") if len(h.summary) > 200 else h.summary
        lines.append(f"{i}. [{h.section}] {h.title} ({h.vendor})"
                     + (f" — {summary}" if summary else ""))
    lines.append("\nReturn the JSON now.")
    return "\n".join(lines)


def _parse_analysis(raw: str) -> dict[int, dict]:
    """Parse the analyze JSON into {id: fields}, coercing enums to valid values.

    Invalid direction/asset_class collapse to None so the resulting NewsItem
    stays constructible. Salvages complete objects from a truncated response.
    """
    if not raw or not raw.strip():
        return {}
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
    try:
        data = json.loads(cleaned)
        rows = data.get("items") or data.get("results") or [] if isinstance(data, dict) else data
    except json.JSONDecodeError:
        rows = _salvage_objects(cleaned)
    out: dict[int, dict] = {}
    for row in rows:
        try:
            idx = int(row["id"])
        except (KeyError, ValueError, TypeError):
            continue
        out[idx] = {
            "sentiment": _as_sentiment(row.get("sentiment")),
            "direction": _as_enum(row.get("direction"), DIRECTIONS),
            "asset_class": _as_enum(row.get("asset_class"), ASSET_CLASSES),
            "tickers": _as_tickers(row.get("tickers")),
            "thesis": str(row.get("thesis", "")).strip()[:200],
        }
    return out


def _as_sentiment(v) -> float | None:
    try:
        return max(-1.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return None


def _as_enum(v, allowed: tuple[str, ...]) -> str | None:
    s = str(v or "").strip().lower()
    return s if s in allowed else None


def _as_tickers(v) -> list[str]:
    if not isinstance(v, (list, tuple)):
        return []
    out, seen = [], set()
    for t in v:
        sym = str(t or "").strip().upper()
        if sym and sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out


def _gate_tickers(tickers: list[str], validate_fn: Callable[[str], bool]) -> tuple[str, ...]:
    """Keep only symbols that validate against a real quote (already deduped)."""
    return tuple(t for t in tickers if validate_fn(t))


def _to_newsitem(h: Headline, **enrich) -> NewsItem:
    weight_source = getattr(h, "weight_source", None)
    return NewsItem(
        title=h.title, url=h.url, vendor=h.vendor, section=h.section,
        published=h.published.isoformat() if h.published else None,
        age_hours=h.age_hours, score=h.score, reason=h.reason,
        keyword_hits=tuple(h.keyword_hits), affects=tuple(h.affects),
        alternates=tuple(h.alternates),
        weight_source=weight_source,
        # a score of unknown origin is relevance at best, never evidence (D17)
        evidence_weight=h.score if weight_source is not None else None,
        **enrich)


def analyze_headlines(headlines: list[Headline], registry, *,
                      validate: bool = True,
                      validate_fn: Callable[[str], bool] | None = None,
                      chunk_size: int = 40, workers: int = 4,
                      report: dict | None = None) -> list[NewsItem]:
    """Enrich headlines into NewsItem v2 via the analyze role. Fail-open.

    ``registry`` is an llm.Registry (needs ``available(role)`` + ``complete``).
    Extracted tickers are gated by ``validate_fn`` (defaults to
    ``data.quotes.validate_symbol``) unless ``validate=False``.
    """
    if report is None:
        report = {}
    if not headlines:
        report.update(total=0, analyzed=0, errors=[])
        return []

    if validate and validate_fn is None:
        from .data import quotes  # lazy: avoids hard data dep
        from .data.fx import is_fx_pair

        # FX pairs are recognized structurally — equity quote endpoints 404
        # on them, so they must never decide an FX symbol's validity.
        def validate_fn(t: str) -> bool:
            return is_fx_pair(t) or quotes.validate_symbol(t)

    parsed: dict[int, dict] = {}
    errors: list[str] = []
    if registry is not None and registry.available("analyze"):
        size = max(1, chunk_size)
        chunks = [(i, headlines[i:i + size]) for i in range(0, len(headlines), size)]

        def do_chunk(offset: int, chunk: list[Headline]):
            try:
                raw = registry.complete("analyze", _SYSTEM_ANALYZE, _build_prompt(chunk))
            except Exception as e:  # noqa: BLE001  (fail-open per chunk)
                return {}, str(e)[:120]
            return {offset + k: v for k, v in _parse_analysis(raw).items()}, None

        n_workers = max(1, min(workers, len(chunks)))
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            for part, err in pool.map(lambda c: do_chunk(*c), chunks):
                parsed.update(part)
                if err:
                    errors.append(err)
    else:
        log.info("analyze role unavailable; emitting un-enriched NewsItems")

    results: list[NewsItem] = []
    tickers_proposed = tickers_kept = 0
    for i, h in enumerate(headlines):
        p = parsed.get(i)
        if not p:
            results.append(_to_newsitem(h))
            continue
        tickers_proposed += len(p["tickers"])
        tickers = (_gate_tickers(p["tickers"], validate_fn)
                   if validate and validate_fn else tuple(p["tickers"]))
        tickers_kept += len(tickers)
        results.append(_to_newsitem(
            h, sentiment=p["sentiment"], direction=p["direction"],
            tickers=tickers, asset_class=p["asset_class"], thesis=p["thesis"]))

    report.update(total=len(headlines), analyzed=len(parsed),
                  errors=sorted(set(errors)),
                  tickers_proposed=tickers_proposed, tickers_kept=tickers_kept)
    if tickers_proposed and not tickers_kept:
        # quotes.validate_symbol fails EVERY symbol when no data-provider key
        # is configured (or the network is down) — a config regression must
        # not be indistinguishable from a quiet news day.
        log.warning("ticker gate rejected all %d proposed symbol(s) — "
                    "check FINNHUB/ALPACA keys and connectivity",
                    tickers_proposed)
    log.info("analyzed %d/%d headlines (%d chunk errors)",
             len(parsed), len(headlines), len(errors))
    return results
