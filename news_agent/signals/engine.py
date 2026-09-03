"""Signal engine (W1-C1): analyzed NewsItems -> firewall-vetted Opportunities.

Aggregates NewsItem v2 records per validated symbol (weighted net sentiment,
long/short vote resolution with an explicit SHORT path), attaches a reference
price + ATR from the data adapters, computes ATR/preset SL/TP, and hands every
candidate to the risk firewall — the only path to a contract ``Opportunity``.

All data lookups are injectable (``quote_fn``/``bars_fn``/``fx_fn``/``atr_fn``)
so tests never touch the network; defaults resolve lazily to the real
:mod:`news_agent.data` adapters.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

from ..contracts.schemas import PRESETS, NewsItem
from ..data.fx import is_fx_pair
from ..risk.firewall import Candidate, Decision, Firewall
from . import sltp
from .options import option_hint

log = logging.getLogger("news_agent.signals.engine")

# direction consensus: |weighted net sentiment| must clear this
NET_THRESHOLD = 0.15
# sentiment assumed for a story that states a direction but no number
DEFAULT_SIGNED = 0.5
# weight for stories without a rank score (rank scale is 0-10)
DEFAULT_WEIGHT = 5.0
# corroboration factor: 1 story x0.70, 2 stories x0.85, >=3 x1.00
_CORROBORATION = (0.70, 0.85, 1.00)

@dataclass(frozen=True)
class _Agg:
    """Per-symbol aggregate of directional news evidence."""
    symbol: str
    direction: str                  # long | short
    net: float
    score: float                    # 0..1
    asset: str
    thesis: str
    news_ids: tuple[str, ...]


@dataclass(frozen=True)
class EngineResult:
    opportunities: tuple = ()
    vetoes: tuple[Decision, ...] = ()
    report: dict = field(default_factory=dict)


def _aggregate(items: list[NewsItem], report: dict) -> list[_Agg]:
    """Group directional evidence by symbol; resolve direction + score.

    Consensus deliberately requires BOTH the weighted net magnitude and the
    story-count majority to agree — a lone heavyweight story cannot override
    several opposing ones, and vice versa (conservative by design).
    """
    buckets: dict[str, list[NewsItem]] = {}
    for item in items:
        # normalize to the firewall's symbol identity; dedupe within an item
        # so a repeated ticker can't double-count one story's weight
        for sym in dict.fromkeys(t.strip().upper() for t in item.tickers if t.strip()):
            buckets.setdefault(sym, []).append(item)

    # D17: only LLM-ranked scores may weight direction. A batch mixing weight
    # origins degrades to uniform weights — comparing a keyword hit-count
    # against an LLM conviction score is meaningless.
    sources = sorted({it.weight_source or "default" for it in items})
    report["weight_source"] = sources
    mixed = len({s for s in sources if s != "default"}) > 1
    if mixed:
        log.warning("mixed weight sources %s — falling back to uniform "
                    "evidence weights", sources)

    aggs: list[_Agg] = []
    for sym, group in buckets.items():
        num = den = 0.0
        longs = shorts = 0
        best: tuple[float, str] = (-1.0, "")    # (weight, thesis)
        for it in group:
            signed: Optional[float] = it.sentiment
            if signed is None:
                signed = {"long": DEFAULT_SIGNED,
                          "short": -DEFAULT_SIGNED}.get(it.direction)
            if signed is None:
                continue                        # evidence only, not directional
            # evidence weight, never the relevance score (D17); `is not None`,
            # not truthiness — 0.0 means "weightless", not "use the default"
            if (not mixed and it.weight_source == "llm_rank"
                    and it.evidence_weight is not None
                    and it.evidence_weight >= 0):
                weight = it.evidence_weight
            else:
                weight = DEFAULT_WEIGHT
            num += weight * signed
            den += weight
            if signed > 0:
                longs += 1
            elif signed < 0:
                shorts += 1
            if it.thesis and weight > best[0]:
                best = (weight, it.thesis)
        if den == 0.0:                          # nothing directional at all —
            report.setdefault("no_direction", []).append(sym)
            continue                            # visible, not silent (an LLM
                                                # regression must not look like
                                                # a quiet news day)

        net = num / den
        n_dir = longs + shorts
        if net >= NET_THRESHOLD and longs >= shorts:
            direction = "long"
        elif net <= -NET_THRESHOLD and shorts >= longs:
            direction = "short"
        else:
            report.setdefault("no_consensus", []).append(sym)
            continue

        score = min(1.0, abs(net) * _CORROBORATION[min(n_dir - 1, 2)])
        aggs.append(_Agg(
            symbol=sym, direction=direction, net=net, score=score,
            asset=_resolve_asset(sym, group), thesis=best[1],
            news_ids=tuple(dict.fromkeys(it.url for it in group))))
    return aggs


def _resolve_asset(symbol: str, group: list[NewsItem]) -> str:
    votes = [it.asset_class for it in group if it.asset_class]
    if "fx" in votes or is_fx_pair(symbol):
        return "fx"
    if votes.count("etf") > votes.count("equity") + votes.count("option"):
        return "etf"
    # "option" votes trade the UNDERLYING equity here (no chain data yet —
    # W4 stretch); the optionality is conveyed via option_hint instead.
    return "equity"


def _entry_of(quote) -> tuple[float | None, str | None, str, str]:
    """Normalize one producer result to (price, as_of, level, source).

    A :class:`~..contracts.schemas.Quote` yields its provenance; a bare
    float (legacy shims, every injected test stub) yields unknown
    provenance; ``None`` and a non-ok Quote both read as "no price".
    """
    if quote is None:
        return None, None, "unknown", ""
    if hasattr(quote, "status"):        # Quote — price is None unless ok
        return (quote.price, quote.as_of,
                quote.level or "unknown", quote.source or "")
    return float(quote), None, "unknown", ""


def build_opportunities(items: list[NewsItem], *, preset: str = "normal",
                        quote_fn: Callable[[str], object] | None = None,
                        bars_fn: Callable[[str], object] | None = None,
                        fx_fn: Callable[[str], object] | None = None,
                        atr_fn: Callable[[object], float | None] | None = None,
                        firewall: Firewall | None = None,
                        max_candidates: int = 10,
                        with_option_hints: bool = True) -> EngineResult:
    """News -> vetted daily long/short list. Fail-open on data gaps."""
    if preset not in PRESETS:       # fail fast, before any LLM/network spend
        raise ValueError(f"preset must be one of {PRESETS}, got {preset!r}")
    if quote_fn is None or bars_fn is None or fx_fn is None or atr_fn is None:
        # defaults bind the Quote-returning producers so entry provenance
        # flows to the record (P2-4); injected bare-float fns keep working
        from ..data.daily import compute_atr, get_daily_bars
        from ..data.fx import get_fx_quote
        from ..data.quotes import get_quote_result
        quote_fn = quote_fn or get_quote_result
        bars_fn = bars_fn or get_daily_bars
        fx_fn = fx_fn or get_fx_quote
        atr_fn = atr_fn or compute_atr
    firewall = firewall or Firewall()

    report: dict = {"no_consensus": [], "no_price": [], "bad_levels": [],
                    "no_direction": [], "clamps": []}
    aggs = _aggregate(items, report)
    aggs.sort(key=lambda a: -a.score)
    dropped_by_cap = max(0, len(aggs) - max(0, max_candidates))
    aggs = aggs[:max(0, max_candidates)]

    accepted, vetoes = [], []
    for agg in aggs:
        if agg.asset == "fx":
            quote = fx_fn(agg.symbol)
            bars = bars_fn(f"{agg.symbol}=X")
        else:
            quote = quote_fn(agg.symbol)
            bars = bars_fn(agg.symbol)
        entry, entry_as_of, entry_level, entry_source = _entry_of(quote)
        if entry is None:
            report["no_price"].append(agg.symbol)
            continue
        atr = atr_fn(bars) if bars is not None else None

        levels = sltp.compute_levels(entry, agg.direction, preset, atr=atr,
                                     asset=agg.asset)
        if levels is None:
            report["bad_levels"].append(agg.symbol)
            continue

        hint = (option_hint(agg.direction, preset, agg.asset, agg.score)
                if with_option_hints else None)
        decision = firewall.vet(Candidate(
            symbol=agg.symbol, asset=agg.asset, direction=agg.direction,
            entry_ref=entry, stop=levels.stop, target=levels.target, atr=atr,
            score=agg.score, thesis=agg.thesis, news_ids=agg.news_ids,
            preset=preset, option_hint=hint, levels_source=levels.source,
            entry_as_of=entry_as_of, entry_level=entry_level,
            entry_source=entry_source))
        if decision.opportunity is not None:
            accepted.append(decision.opportunity)
            if decision.codes:      # keep the pre-clamp audit trail
                report["clamps"].append(decision.to_dict())
        else:
            vetoes.append(decision)

    accepted.sort(key=lambda o: -o.score)
    report.update(candidates=len(aggs), accepted=len(accepted),
                  vetoed=len(vetoes), dropped_by_cap=dropped_by_cap,
                  preset=preset)
    log.info("signals: %d candidate(s) -> %d accepted, %d vetoed",
             len(aggs), len(accepted), len(vetoes))
    return EngineResult(opportunities=tuple(accepted), vetoes=tuple(vetoes),
                        report=report)
