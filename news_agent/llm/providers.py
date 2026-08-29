"""Multi-provider LLM abstraction for ranking + (later) analysis.

One entry point, :func:`complete_json`, takes a model name and returns the
model's text response (expected JSON). The provider is inferred from the model
name so the rest of the app never branches on it:

    deepseek-*                 -> DeepSeek   (OpenAI-compatible, httpx)
    gpt-* / o1-* / o3-* / openai:*  -> OpenAI (OpenAI-compatible, httpx)
    claude-*                   -> Anthropic  (Messages API, httpx)
    gemini-* / anything else   -> Gemini     (google-genai SDK)

DeepSeek/OpenAI/Anthropic go over httpx (no extra SDK dependency); only Gemini
needs the ``google-genai`` package. Add a provider by extending the routing
table below — callers stay unchanged.
"""
from __future__ import annotations

import logging

log = logging.getLogger("news_agent.providers")

_DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
_OPENAI_URL = "https://api.openai.com/v1/chat/completions"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"


def provider_name(model: str) -> str:
    m = (model or "").lower()
    if m.startswith("deepseek"):
        return "deepseek"
    if m.startswith("openai:") or m.startswith(("gpt-", "gpt", "o1", "o3", "o4")):
        return "openai"
    if m.startswith("claude"):
        return "anthropic"
    return "gemini"


def _bare_model(model: str) -> str:
    """Strip an optional ``openai:`` prefix used to force the OpenAI route."""
    return model.split(":", 1)[1] if model.lower().startswith("openai:") else model


def api_key_for(model: str, cfg) -> str | None:
    return {
        "deepseek": cfg.deepseek_api_key,
        "openai": cfg.openai_api_key,
        "anthropic": cfg.anthropic_api_key,
        "gemini": cfg.gemini_api_key,
    }[provider_name(model)]


def env_var_for(model: str) -> str:
    return {
        "deepseek": "DEEPSEEK_API_KEY",
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }[provider_name(model)]


def sdk_available(model: str) -> bool:
    """Whether the client library for this model's provider is importable."""
    if provider_name(model) == "gemini":
        try:
            import google.genai  # noqa: F401
            return True
        except ImportError:
            return False
    try:
        import httpx  # noqa: F401
        return True
    except ImportError:
        return False


def complete_json(model: str, system: str, user: str, api_key: str,
                  temperature: float = 0.2, timeout: float = 90.0) -> str:
    """Run one completion and return the raw text (JSON). Raises on failure."""
    provider = provider_name(model)
    if provider == "deepseek":
        return _openai_compatible(_DEEPSEEK_URL, model, system, user, api_key,
                                  temperature, timeout)
    if provider == "openai":
        return _openai_compatible(_OPENAI_URL, _bare_model(model), system, user,
                                  api_key, temperature, timeout)
    if provider == "anthropic":
        return _anthropic(model, system, user, api_key, temperature, timeout)
    return _gemini(model, system, user, api_key, temperature, timeout)


def _openai_compatible(url: str, model: str, system: str, user: str, api_key: str,
                       temperature: float, timeout: float) -> str:
    """DeepSeek and OpenAI share the /chat/completions contract."""
    import httpx
    payload = {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    resp = httpx.post(
        url,
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"},
        json=payload, timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def _anthropic(model: str, system: str, user: str, api_key: str,
               temperature: float, timeout: float) -> str:
    import httpx
    payload = {
        "model": model,
        "max_tokens": 8192,
        "temperature": temperature,
        "system": system + "\n\nReturn ONLY a JSON object, no prose or fences.",
        "messages": [{"role": "user", "content": user}],
    }
    resp = httpx.post(
        _ANTHROPIC_URL,
        headers={"x-api-key": api_key,
                 "anthropic-version": _ANTHROPIC_VERSION,
                 "Content-Type": "application/json"},
        json=payload, timeout=timeout,
    )
    resp.raise_for_status()
    blocks = resp.json().get("content", [])
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    if not text:
        raise RuntimeError("empty response from Anthropic")
    return text


def _gemini(model: str, system: str, user: str, api_key: str,
            temperature: float, timeout: float) -> str:
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=api_key,
                          http_options=types.HttpOptions(timeout=int(timeout * 1000)))
    resp = client.models.generate_content(
        model=model, contents=user,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            temperature=temperature,
            max_output_tokens=16384,
        ),
    )
    text = resp.text
    if not text:
        raise RuntimeError("empty response from Gemini (safety block or truncation)")
    return text
