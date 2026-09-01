"""Per-role model registry (multi-LLM).

Maps each analysis ROLE to a ``ModelSpec`` (model + settings + fallback chain).
The provider is inferred from the model name by :mod:`.providers`, so adding a
provider is config, not code: drop a key in ``.env`` and a line in
``models.yaml``. Every call is logged to the :class:`~.ledger.Ledger`, and a
transient failure (429/5xx/timeout) walks the fallback chain before giving up.

Architecture: the registry is the single front door for role-based LLM calls
(analyze/thesis/macro/focus/narrate). The high-volume M0 ``rank`` path still
calls :mod:`.providers` directly for now; it can migrate onto ``role="rank"``
without changing this contract.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import PROJECT_ROOT
from . import providers
from .ledger import Ledger

log = logging.getLogger("news_agent.llm.registry")

ROLES = ("rank", "analyze", "thesis", "macro", "focus", "narrate")

_TRANSIENT = ("429", "500", "502", "503", "504", "unavailable",
              "resource_exhausted", "overloaded", "timeout", "timed out")


def _is_transient(err: Exception) -> bool:
    s = str(err).lower()
    return any(t in s for t in _TRANSIENT)


@dataclass(frozen=True)
class ModelSpec:
    role: str
    model: str
    api_key_env: str | None = None     # override; else inferred from the provider
    temperature: float = 0.2
    timeout: float = 90.0
    fallbacks: tuple[str, ...] = ()     # alternate models tried on failure


# Built-in defaults (plan §1.1). Overridable per role via models.yaml.
_DEFAULTS: dict[str, ModelSpec] = {
    "rank":    ModelSpec("rank", "deepseek-v4-flash", temperature=0.2),
    "analyze": ModelSpec("analyze", "deepseek-v4-flash", temperature=0.2),
    "thesis":  ModelSpec("thesis", "deepseek-v4-pro", temperature=0.3,
                         fallbacks=("deepseek-v4-flash",)),
    "macro":   ModelSpec("macro", "deepseek-v4-flash", temperature=0.3),
    "focus":   ModelSpec("focus", "deepseek-v4-pro", temperature=0.2,
                         fallbacks=("deepseek-v4-flash",)),
    "narrate": ModelSpec("narrate", "deepseek-v4-flash", temperature=0.4),
}


def default_yaml_path(cfg) -> Path:
    """models.yaml resolution order: cfg override -> project root -> packaged."""
    if getattr(cfg, "models_yaml_path", None):
        return Path(cfg.models_yaml_path)
    root = PROJECT_ROOT / "models.yaml"
    return root if root.is_file() else Path(__file__).parent / "models.yaml"


def _specs_from_yaml(path: Path) -> dict[str, ModelSpec]:
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[str, ModelSpec] = {}
    for role, cfg in data.items():
        if role not in ROLES or not isinstance(cfg, dict) or "model" not in cfg:
            continue
        out[role] = ModelSpec(
            role=role, model=str(cfg["model"]),
            api_key_env=cfg.get("api_key_env"),
            temperature=float(cfg.get("temperature", 0.2)),
            timeout=float(cfg.get("timeout", 90.0)),
            fallbacks=tuple(cfg.get("fallbacks", []) or ()))
    return out


class Registry:
    """Resolves roles to models and runs completions with fallback + logging."""

    def __init__(self, cfg, specs: dict[str, ModelSpec] | None = None,
                 ledger: Ledger | None = None) -> None:
        self.cfg = cfg
        self._specs: dict[str, ModelSpec] = dict(specs or _DEFAULTS)
        self.ledger = ledger

    @classmethod
    def load(cls, cfg, yaml_path: Path | None = None,
             ledger: Ledger | None = None) -> "Registry":
        specs = dict(_DEFAULTS)
        path = yaml_path or default_yaml_path(cfg)
        if path and Path(path).is_file():
            specs.update(_specs_from_yaml(Path(path)))
            log.info("loaded model registry from %s", path)
        return cls(cfg, specs, ledger)

    def reload(self, yaml_path: Path | None = None) -> None:
        """Hot-reload specs from yaml (keeps defaults for unlisted roles)."""
        specs = dict(_DEFAULTS)
        path = yaml_path or default_yaml_path(self.cfg)
        if path and Path(path).is_file():
            specs.update(_specs_from_yaml(Path(path)))
        self._specs = specs

    def spec(self, role: str) -> ModelSpec:
        if role not in self._specs:
            raise KeyError(f"unknown role {role!r}; known: {sorted(self._specs)}")
        return self._specs[role]

    def _key_for(self, model: str, spec: ModelSpec) -> str | None:
        if spec.api_key_env:
            return os.environ.get(spec.api_key_env)
        return providers.api_key_for(model, self.cfg)

    def available(self, role: str) -> bool:
        """True if the role's primary (or a fallback) model has SDK + key."""
        spec = self.spec(role)
        for model in (spec.model, *spec.fallbacks):
            if providers.sdk_available(model) and self._key_for(model, spec):
                return True
        return False

    def complete(self, role: str, system: str, user: str) -> str:
        """Run the role's model, walking the fallback chain. Raises if all fail."""
        spec = self.spec(role)
        last: Exception | None = None
        for model in (spec.model, *spec.fallbacks):
            key = self._key_for(model, spec)
            if not providers.sdk_available(model):
                last = RuntimeError(f"SDK for {model} unavailable")
                continue
            if not key:
                last = RuntimeError(f"{providers.env_var_for(model)} not set")
                continue
            t0 = time.monotonic()
            try:
                text = providers.complete_json(
                    model, system, user, key,
                    temperature=spec.temperature, timeout=spec.timeout)
                self._record(role, model, system, user, text, t0, ok=True)
                return text
            except Exception as e:  # noqa: BLE001
                self._record(role, model, system, user, "", t0, ok=False,
                             error=str(e)[:200])
                last = e
                if _is_transient(e):
                    log.warning("role %s model %s transient (%s); trying next",
                                role, model, str(e)[:60])
                continue                     # try next fallback on any failure
        raise RuntimeError(f"all models failed for role {role!r}: {last}")

    def _record(self, role, model, system, user, text, t0, *, ok, error="") -> None:
        if self.ledger is None:
            return
        latency_ms = (time.monotonic() - t0) * 1000.0
        try:
            self.ledger.record(
                role=role, provider=providers.provider_name(model), model=model,
                prompt_chars=len(system) + len(user), completion_chars=len(text),
                latency_ms=latency_ms, ok=ok, error=error)
        except Exception as e:  # noqa: BLE001  (ledger must never break a call)
            log.debug("ledger write failed: %s", e)
