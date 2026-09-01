"""Contract schemas: frozen dataclasses + JSON-Schema export.

Every record is immutable (`frozen=True`) and validates its enums / coherence
in ``__post_init__`` — an invalid record cannot be constructed. ``to_dict`` /
``from_dict`` give JSON round-trips (tuples <-> lists); ``NewsItem`` also emits
the legacy ``news_YYYY-MM-DD.json`` shape so Trading_agent keeps working.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field, fields
from typing import Optional, Union, get_args, get_origin, get_type_hints

# --- Enum vocabularies (single source of truth) ------------------------------
ASSET_CLASSES = ("equity", "etf", "fx", "option")
DIRECTIONS = ("long", "short")
CHANNELS = ("direct", "supplier", "customer", "competitor", "macro", "regulatory")
PRESETS = ("conservative", "normal", "aggressive")
IMPORTANCE = ("low", "medium", "high")
MACRO_KINDS = ("scheduled", "surprise")

# field name -> allowed enum values (used by validation + schema export)
_ENUM_FIELDS: dict[str, tuple[str, ...]] = {
    "direction": DIRECTIONS,
    "asset": ASSET_CLASSES,
    "asset_class": ASSET_CLASSES,
    "preset": PRESETS,
    "aggressiveness_preset": PRESETS,
    "importance": IMPORTANCE,
    "kind": MACRO_KINDS,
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

    def __post_init__(self) -> None:
        _require(self.direction, DIRECTIONS, "direction", optional=True)
        _require(self.asset_class, ASSET_CLASSES, "asset_class", optional=True)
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
    firewall: str                   # "pass" | "veto:<reason>" | "clamped:<reason>"
    preset: str                     # conservative | normal | aggressive
    option_hint: Optional[dict] = None  # {expiry_bucket, moneyness, class}

    def __post_init__(self) -> None:
        _require(self.asset, ASSET_CLASSES, "asset")
        _require(self.direction, DIRECTIONS, "direction")
        _require(self.preset, PRESETS, "preset")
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


# --- JSON-Schema export ------------------------------------------------------
_REGISTRY = {c.__name__: c for c in
             (NewsItem, Opportunity, MacroEvent, Directive, BacktestReport, ApiState)}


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
    if origin is Union:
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
    return {}


def json_schema(cls) -> dict:
    """A minimal JSON Schema (object) for a contract dataclass."""
    hints = get_type_hints(cls)
    props: dict = {}
    required: list[str] = []
    for f in fields(cls):
        prop = _json_type(hints.get(f.name))
        if f.name in _ENUM_FIELDS:
            prop = {**prop, "enum": list(_ENUM_FIELDS[f.name])}
        props[f.name] = prop
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
            required.append(f.name)
    return {"title": cls.__name__, "type": "object",
            "properties": props, "required": required}


def export_all() -> dict[str, dict]:
    """All contract JSON Schemas, keyed by name."""
    return {name: json_schema(cls) for name, cls in _REGISTRY.items()}
