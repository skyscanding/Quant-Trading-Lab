"""Relevance ranking (lifted from the original news-agent, profile mode).

Scores each story 0-10 against the prose interest profile using the configured
model (provider inferred by name). Batched into chunks scored concurrently.

Design invariants kept from the original:
  * RANK, don't hard-filter — every headline gets a score; cutoff is applied later.
  * PROVIDER-AGNOSTIC — the model name selects the backend (see providers).
  * FAIL OPEN — any API/parse error falls back to keyword scoring.

M1 will extend the schema to emit direction (long/short) + extracted tickers +
thesis, and restore portfolio-materiality attribution.
"""
from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor

from .config import Config
from .llm import providers
from .models import Headline

log = logging.getLogger("news_agent.rank")

_TRANSIENT = ("429", "500", "502", "503", "504",
              "unavailable", "resource_exhausted", "overloaded", "timeout")


def _is_transient(err: Exception) -> bool:
    msg = str(err).lower()
    return any(tok in msg for tok in _TRANSIENT)


# --- Cheap keyword scorer (fallback + cross-check) ---------------------------
def keyword_score(h: Headline, interests: list[str]) -> tuple[float, list[str]]:
    text = f"{h.title} {h.summary}".lower()
    hits = [kw for kw in interests if kw.lower() in text]
    return (min(10.0, 2.0 * len(hits)), hits)


def _apply_keyword_scores(headlines: list[Headline], interests: list[str]) -> None:
    for h in headlines:
        score, hits = keyword_score(h, interests)
        h.keyword_hits = hits
        if h.score is None:
            h.score = score
            h.weight_source = "keyword"     # relevance only — never evidence (D17)
            if hits:
                h.reason = "keyword match: " + ", ".join(hits[:4])


_SYSTEM_PROFILE = """You are a news relevance filter for a single reader.
Score each headline 0-10 for how much it matches the reader's interest profile.
10 = squarely on-profile and important; 0 = irrelevant.
Judge on the headline and summary only. Be decisive; spread scores across the
range rather than clustering everything at 5.
Return ONLY JSON (no prose, no fences):
{"scores":[{"id":<int>,"score":<int 0-10>,"reason":"<max 12 words>"}]}"""


def _build_user_prompt(headlines: list[Headline], context: str) -> str:
    lines = [context, "", "HEADLINES:"]
    for i, h in enumerate(headlines):
        summary = (h.summary[:200] + "…") if len(h.summary) > 200 else h.summary
        lines.append(f"{i}. [{h.section}] {h.title} ({h.vendor})"
                     + (f" — {summary}" if summary else ""))
    lines.append("\nReturn the JSON now.")
    return "\n".join(lines)


def _salvage_objects(cleaned: str) -> list:
    """Extract complete {...} score objects from a truncated/malformed array."""
    start = cleaned.find("[")
    body = cleaned[start + 1:] if start != -1 else cleaned
    objs, depth, obj_start, instr, esc = [], 0, None, False, False
    for i, c in enumerate(body):
        if instr:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                instr = False
            continue
        if c == '"':
            instr = True
        elif c == "{":
            if depth == 0:
                obj_start = i
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0 and obj_start is not None:
                objs.append(body[obj_start:i + 1])
                obj_start = None
    out = []
    for o in objs:
        try:
            out.append(json.loads(o))
        except json.JSONDecodeError:
            continue
    return out


def _parse_scores(raw: str) -> dict[int, dict]:
    """Parse the model's JSON; salvage complete objects from a truncated body."""
    if not raw or not raw.strip():
        raise ValueError("empty response")
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            data = data.get("scores") or data.get("results") or []
    except json.JSONDecodeError:
        data = _salvage_objects(cleaned)
    out: dict[int, dict] = {}
    for row in data:
        try:
            affects = row.get("affects") or []
            affects = [{"ticker": str(a.get("ticker", "")).upper(),
                        "channel": str(a.get("channel", "")).lower()}
                       for a in affects if a.get("ticker")]
            out[int(row["id"])] = {
                "score": float(row["score"]),
                "reason": str(row.get("reason", "")).strip(),
                "affects": affects,
            }
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    return out


def classify_error(err: Exception | str) -> str:
    s = str(err).lower()
    if "429" in s or "resource_exhausted" in s or "quota" in s:
        return "rate limit (429)"
    if "503" in s or "unavailable" in s or "overloaded" in s:
        return "model overloaded (503)"
    if "404" in s or "not found" in s:
        return "model not found (404)"
    if "401" in s or "403" in s or "permission" in s or "api key" in s:
        return "auth error (401/403)"
    if "timeout" in s or "timed out" in s:
        return "timeout"
    if any(t in s for t in ("expecting", "delimiter", "unterminated", "json", "malformed")):
        return "malformed response"
    if any(t in s for t in ("empty response", "blocked", "safety", "nonetype")):
        return "empty/blocked response"
    return "error"


def _rank_with_llm(headlines: list[Headline], cfg: Config, report: dict) -> bool:
    model = cfg.rank_model
    report.update(provider=providers.provider_name(model), model=model,
                  mode="profile", total=len(headlines), scored=0, chunks=0,
                  chunks_failed=0, errors=[], fallback="none")

    if not providers.sdk_available(model):
        log.warning("SDK for %s not installed; using keyword fallback", model)
        report.update(fallback="full", errors=["SDK not installed"])
        return False
    key = providers.api_key_for(model, cfg)
    if not key:
        which = providers.env_var_for(model)
        log.warning("%s unset; using keyword fallback", which)
        report.update(fallback="full", errors=[f"{which} not set"])
        return False

    system = _SYSTEM_PROFILE
    context = f"READER INTEREST PROFILE:\n{cfg.interest_profile}"

    size = max(1, cfg.rank_chunk_size)
    chunks = [(i, headlines[i:i + size]) for i in range(0, len(headlines), size)]

    def score_chunk(offset: int, chunk: list[Headline]):
        user = _build_user_prompt(chunk, context)
        last = None
        for attempt in range(1, cfg.rank_max_retries + 1):
            try:
                raw = providers.complete_json(model, system, user, key, temperature=0.2)
                return {offset + k: v for k, v in _parse_scores(raw).items()}, None
            except Exception as e:  # noqa: BLE001
                last = e
                if _is_transient(e) and attempt < cfg.rank_max_retries:
                    time.sleep(2 ** attempt)
                    continue
                log.warning("%s chunk @%d failed (%s)",
                            providers.provider_name(model), offset, str(e)[:80])
                return {}, classify_error(e)
        return {}, classify_error(last)

    scores: dict[int, dict] = {}
    errors: list[str] = []
    workers = max(1, min(cfg.rank_workers, len(chunks)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for part, err in pool.map(lambda c: score_chunk(*c), chunks):
            scores.update(part)
            if err:
                errors.append(err)

    report.update(chunks=len(chunks), chunks_failed=len(errors),
                  scored=len(scores), errors=sorted(set(errors)))
    if not scores:
        log.warning("model returned no usable scores; using keyword fallback")
        report["fallback"] = "full"
        return False

    report["fallback"] = "partial" if errors else "none"
    for i, h in enumerate(headlines):
        if i in scores:
            h.score = scores[i]["score"]
            h.weight_source = "llm_rank"
            h.reason = scores[i]["reason"]
            h.affects = scores[i]["affects"]
    log.info("%s (%s) scored %d/%d headlines across %d chunks (%d failed)",
             providers.provider_name(model), model, len(scores),
             len(headlines), len(chunks), len(errors))
    return True


def rank(headlines: list[Headline], cfg: Config,
         report: dict | None = None) -> list[Headline]:
    """Score in place, then sort. Fills ``report`` with a status summary."""
    if report is None:
        report = {}
    if not headlines:
        report.update(total=0, scored=0, fallback="none", errors=[])
        return headlines
    used_llm = _rank_with_llm(headlines, cfg, report)
    _apply_keyword_scores(headlines, cfg.interest_keywords)
    if not used_llm:
        log.info("ranked by keywords only")
    headlines.sort(key=lambda h: h.sort_key())
    return headlines
