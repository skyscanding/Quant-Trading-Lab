"""Contract schemas: frozen dataclasses + JSON-Schema export.

Every record is immutable (`frozen=True`) and validates its enums / coherence
in ``__post_init__`` — an invalid record cannot be constructed. ``to_dict`` /
``from_dict`` give JSON round-trips (tuples <-> lists); ``NewsItem`` also emits
the legacy ``news_YYYY-MM-DD.json`` shape so Trading_agent keeps working.
"""
from __future__ import annotations

import dataclasses
import logging
import types
from dataclasses import dataclass, field, fields
from typing import Optional, Union, get_args, get_origin, get_type_hints

log = logging.getLogger("news_agent.contracts.schemas")

# --- Enum vocabularies (single source of truth) ------------------------------
ASSET_CLASSES = ("equity", "etf", "fx", "option")
DIRECTIONS = ("long", "short")
CHANNELS = ("direct", "supplier", "customer", "competitor", "macro", "regulatory")
PRESETS = ("conservative", "normal", "aggressive")
IMPORTANCE = ("low", "medium", "high")
MACRO_KINDS = ("scheduled", "surprise")
# Market-data provenance (P2-1). `level` is the KIND of observation only;
# staleness is delay_minutes + as_of, and coverage is carried by `source`.
DATA_LEVELS = ("tick", "close", "unknown")
QUOTE_STATUS = ("ok", "no_provider", "not_found", "provider_error")
# verdict prefixes an Opportunity may legally carry; "veto" is deliberately
# absent — a vetoed candidate never becomes a record (D18)
FIREWALL_VERDICTS = ("pass", "clamped")
LEVELS_SOURCES = ("atr", "fallback_pct")
# where a story's score came from — only "llm_rank" scores may serve as
# evidence weight in the signal engine (D17); "keyword" is relevance only
WEIGHT_SOURCES = ("llm_rank", "keyword", "default")

# field name -> allowed enum values (used by validation + schema export)
_ENUM_FIELDS: dict[str, tuple[str, ...]] = {
    "direction": DIRECTIONS,
    "asset": ASSET_CLASSES,
    "asset_class": ASSET_CLASSES,
    "preset": PRESETS,
    "aggressiveness_preset": PRESETS,
    "importance": IMPORTANCE,
    "kind": MACRO_KINDS,
    "level": DATA_LEVELS,
    "status": QUOTE_STATUS,
    "entry_level": DATA_LEVELS,
    "weight_source": WEIGHT_SOURCES,   # Optional -> exporter adds null (D20 fix)
    # NOT here: "levels_source" ("" on pre-P2 rows would contradict the enum —
    # the D20 failure mode) and "firewall" (carries a ":<CODES>" suffix).
}

_NONE = type(None)


def _require(value, allowed: tuple[str, ...], name: str, *, optional: bool = False) -> None:
    if value is None and optional:
        return
    if value not in allowed:
        raise ValueError(f"{name!r} must be one of {allowed}, got {value!r}")


def _to_jsonable(v):
    if isinstance(v, tuple):
        return [_to_jsonable(x) for x in v]
    if isinstance(v, list):
        return [_to_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {k: _to_jsonable(x) for k, x in v.items()}
    return v


class _Contract:
    """Mixin: generic JSON round-trip for frozen dataclasses."""

    def to_dict(self) -> dict:
        return {f.name: _to_jsonable(getattr(self, f.name)) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict):
        names = {f.name for f in fields(cls)}
        kwargs = {}
        for k, v in data.items():
            if k not in names:
                continue
            kwargs[k] = tuple(v) if isinstance(v, list) else v
        return cls(**kwargs)


# --- NewsItem v2 -------------------------------------------------------------
_LEGACY_KEYS = ("title", "url", "vendor", "section", "published", "age_hours",
                "score", "reason", "keyword_hits", "affects", "alternates")


@dataclass(frozen=True)
class NewsItem(_Contract):
    title: str
    url: str
    vendor: str
    section: str
    published: Optional[str]        # ISO8601 UTC or None
    age_hours: Optional[float]
    score: Optional[float]
    reason: str = ""
    keyword_hits: tuple[str, ...] = ()
    affects: tuple[dict, ...] = ()  # {ticker, channel}
    alternates: tuple[dict, ...] = ()
    # v2 additions (M1):
    sentiment: Optional[float] = None      # [-1, 1]
    direction: Optional[str] = None        # long | short | None
    tickers: tuple[str, ...] = ()          # validated symbols
    asset_class: Optional[str] = None      # equity | etf | fx | option
    thesis: str = ""
    # v2.1 additive (P2-4c, D17): provenance of `score`, so relevance can
    # never masquerade as directional conviction downstream
    weight_source: Optional[str] = None    # WEIGHT_SOURCES | None (untagged)
    evidence_weight: Optional[float] = None  # usable weight iff llm_rank

    def __post_init__(self) -> None:
        _require(self.direction, DIRECTIONS, "direction", optional=True)
        _require(self.asset_class, ASSET_CLASSES, "asset_class", optional=True)
        _require(self.weight_source, WEIGHT_SOURCES, "weight_source",
                 optional=True)
        for a in self.affects:
            if a.get("channel") is not None:
                _require(a.get("channel"), CHANNELS, "affects.channel")

    def to_legacy_dict(self) -> dict:
        """Exactly the keys Trading_agent's news_feed.py consumes."""
        return {k: _to_jsonable(getattr(self, k)) for k in _LEGACY_KEYS}


# --- Opportunity -------------------------------------------------------------
@dataclass(frozen=True)
class Opportunity(_Contract):
    id: str
    asset: str                      # equity | etf | fx | option
    symbol: str
    direction: str                  # long | short
    entry_ref: float
    stop: float
    target: float
    atr: Optional[float]
    score: float
    thesis: str
    news_ids: tuple[str, ...]
    firewall: str                   # "pass" | "clamped:<CODES>" — vetoes never
                                    # produce a record (Decision.opportunity=None)
    preset: str                     # conservative | normal | aggressive
    option_hint: Optional[dict] = None  # {expiry_bucket, moneyness, class}
    # v1.2 additive provenance (P2-4, D5/D10/D18/D25) — defaults are the shim
    # that keeps every pre-migration row deserializable; never make required.
    created_at: Optional[str] = None        # storage stamp, ISO8601 UTC
    entry_as_of: Optional[str] = None       # venue/bar time of entry_ref
    entry_level: str = "unknown"            # DATA_LEVELS — kind of entry print
    entry_source: str = ""                  # "finnhub" | "alpaca" | "yfinance" | ""
    levels_source: str = ""                 # "atr" | "fallback_pct" | "" (pre-P2 rows)
    firewall_codes: tuple[str, ...] = ()    # structured twin of the verdict suffix

    def __post_init__(self) -> None:
        _require(self.asset, ASSET_CLASSES, "asset")
        _require(self.direction, DIRECTIONS, "direction")
        _require(self.preset, PRESETS, "preset")
        _require(self.firewall.split(":", 1)[0], FIREWALL_VERDICTS, "firewall")
        _require(self.entry_level, DATA_LEVELS, "entry_level")
        if self.levels_source:                  # "" = unknown provenance (old row)
            _require(self.levels_source, LEVELS_SOURCES, "levels_source")
        if self.direction == "long" and not (self.stop < self.entry_ref < self.target):
            raise ValueError("long requires stop < entry_ref < target")
        if self.direction == "short" and not (self.target < self.entry_ref < self.stop):
            raise ValueError("short requires target < entry_ref < stop")


# --- MacroEvent --------------------------------------------------------------
@dataclass(frozen=True)
class MacroEvent(_Contract):
    when: str
    country: str
    event: str
    importance: str                 # low | medium | high
    consensus: Optional[float]
    previous: Optional[float]
    actual: Optional[float]
    kind: str                       # scheduled | surprise

    def __post_init__(self) -> None:
        _require(self.importance, IMPORTANCE, "importance")
        _require(self.kind, MACRO_KINDS, "kind")


# --- Directive (autonomy) ----------------------------------------------------
@dataclass(frozen=True)
class Directive(_Contract):
    id: str
    reason: str
    evidence_refs: tuple[str, ...]
    focus_sections: tuple[str, ...] = ()
    focus_tickers: tuple[str, ...] = ()
    aggressiveness_preset: Optional[str] = None
    schedule_task: Optional[dict] = None    # {name, when}

    def __post_init__(self) -> None:
        _require(self.aggressiveness_preset, PRESETS, "aggressiveness_preset",
                 optional=True)


# --- BacktestReport ----------------------------------------------------------
@dataclass(frozen=True)
class BacktestReport(_Contract):
    period: str
    n_ideas: int                    # closed (resolved) ideas only
    hit_rate: float
    avg_rr: float
    max_dd: float
    per_preset: dict = field(default_factory=dict)
    # additive v1.1 (2026-08-29): sample-visibility counters so a broken data
    # feed is distinguishable from a quiet period
    n_open: int = 0                 # still-live ideas excluded from stats
    n_no_data: int = 0              # ideas dropped for missing bars


# --- ApiState (Qt UI poll snapshot) ------------------------------------------
@dataclass(frozen=True)
class ApiState(_Contract):
    generated_at: Optional[str] = None
    session: str = "unknown"
    monitor_status: dict = field(default_factory=dict)
    watchlist: tuple[dict, ...] = ()
    opportunities: tuple[dict, ...] = ()
    macro: tuple[dict, ...] = ()
    # names of sections whose read failed this snapshot — an empty table caused
    # by a broken store must never look like a genuinely quiet market (D19)
    section_errors: tuple[str, ...] = ()


# --- Quote (market-data provenance, P2-1) ------------------------------------
@dataclass(frozen=True)
class Quote(_Contract):
    """One price observation, with its provenance.

    ``price`` is present iff ``status == "ok"`` — a caller can therefore branch
    on the CAUSE of a miss instead of a bare ``None``.

    Three INDEPENDENT axes, never collapsed into one enum (section 4.2):
      * WHAT KIND of observation  -> ``level``        ("tick" | "close")
      * HOW STALE                 -> ``delay_minutes`` (declared) and
                                     ``as_of`` vs ``observed_at`` (measured)
      * WHO/WHAT COVERAGE         -> ``source``
    ``observed_at`` is when we fetched; ``as_of`` is the venue/bar timestamp
    the provider reported (or ``None`` when it supplied none).
    """
    symbol: str
    asset: str                      # equity | etf | fx | option
    status: str                     # ok | no_provider | not_found | provider_error
    level: str                      # tick | close | unknown  -- KIND only
    observed_at: str                # ISO8601 UTC — our fetch time
    price: Optional[float] = None   # present iff status == "ok"
    as_of: Optional[str] = None     # ISO8601 UTC — venue/bar time, if reported
    delay_minutes: Optional[int] = None   # provider-DECLARED delay; None = undeclared
    source: str = ""                # "finnhub" | "alpaca" | "yfinance" | ""
    detail: str = ""                # short human note, e.g. "HTTP 429"

    def __post_init__(self) -> None:
        _require(self.asset, ASSET_CLASSES, "asset")
        _require(self.status, QUOTE_STATUS, "status")
        _require(self.level, DATA_LEVELS, "level")
        if self.status == "ok":
            if not isinstance(self.price, (int, float)) or not (self.price > 0):
                raise ValueError("status 'ok' requires a positive price")
        elif self.price is not None:
            raise ValueError("price must be None unless status == 'ok'")
        if self.delay_minutes is not None:
            if not isinstance(self.delay_minutes, int) or self.delay_minutes < 0:
                raise ValueError("delay_minutes must be None or a non-negative int")

    @property
    def definitive(self) -> bool:
        """True when the answer is about the SYMBOL, not about our plumbing.

        Only definitive answers may be memoized by ``validate_symbol`` — a 429
        or a missing key must never blacklist a real ticker (D1).
        """
        return self.status in ("ok", "not_found")

    def age_seconds(self, now_iso: Optional[str] = None) -> Optional[float]:
        """MEASURED age of ``as_of``, or ``None`` when no venue time exists.

        Defaults to measuring against ``observed_at`` — the age the provider
        actually served us — so the local clock never enters the comparison.
        Pass ``now_iso`` only to age a stored Quote.

        Independent of ``delay_minutes``, which is what the provider CLAIMS.
        """
        if not self.as_of:
            return None
        from datetime import datetime
        a = datetime.fromisoformat(self.as_of.replace("Z", "+00:00"))
        n = datetime.fromisoformat((now_iso or self.observed_at).replace("Z", "+00:00"))
        return (n - a).total_seconds()


# --- JSON-Schema export ------------------------------------------------------
_REGISTRY = {c.__name__: c for c in
             (NewsItem, Opportunity, MacroEvent, Directive, BacktestReport,
              ApiState, Quote)}


def _json_type(hint) -> dict:
    if hint in (str,):
        return {"type": "string"}
    if hint in (bool,):
        return {"type": "boolean"}
    if hint in (int,):
        return {"type": "integer"}
    if hint in (float,):
        return {"type": "number"}
    origin = get_origin(hint)
    if origin is Union or origin is types.UnionType:      # typing.Optional AND X | None (D21)
        non_none = [a for a in get_args(hint) if a is not _NONE]
        sub = _json_type(non_none[0]) if non_none else {}
        t = sub.get("type")
        if isinstance(t, str):
            sub = {**sub, "type": [t, "null"]}
        return sub
    if origin in (tuple, list):
        return {"type": "array"}
    if hint is dict or origin is dict:
        return {"type": "object"}
    log.warning("json_schema: no JSON type mapping for %r; emitting {}", hint)  # D21
    return {}


def json_schema(cls) -> dict:
    """A minimal JSON Schema (object) for a contract dataclass."""
    hints = get_type_hints(cls)
    props: dict = {}
    required: list[str] = []
    for f in fields(cls):
        prop = _json_type(hints.get(f.name))
        if f.name in _ENUM_FIELDS:
            values = list(_ENUM_FIELDS[f.name])
            t = prop.get("type")
            if isinstance(t, list) and "null" in t:   # nullable enum admits None (D20)
                values = values + [None]
            prop = {**prop, "enum": values}
        props[f.name] = prop
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
            required.append(f.name)
    return {"title": cls.__name__, "type": "object",
            "properties": props, "required": required}


def export_all() -> dict[str, dict]:
    """All contract JSON Schemas, keyed by name."""
    return {name: json_schema(cls) for name, cls in _REGISTRY.items()}
