"""Read-only offline assessment preview. Only --paid-assessment enables a request."""

import argparse
import hashlib
import json
import os
import re
from datetime import UTC, date, datetime
from pathlib import Path

from . import deepseek
from .autopilot import _unique

RESULTS = Path(__file__).resolve().parents[2] / "research" / "results" / "assessments"
VERSION = "comparison-1"
CHOICES = {
    "summary": ["Exposure differs across variants.", "Activity differs across halves.",
                "The filtered grid has fewer fills.", "The reset grid retains inventory."],
    "limitations": ["Only one symbol was tested.", "The sample was already inspected.",
                    "Hourly bars hide event ordering.", "Some scheduled closes are missing."],
    "checks": ["Compare matched exposure.", "Check unseen sessions.",
               "Separate retained inventory gains.", "Review missing session closes.",
               "Stress execution costs."],
}
PROMPT = """Review an offline hourly AAPL simulation on one previously inspected path.
A is a fixed grid. B filters buys on 50 prior session closes and blocks missing windows.
C buys and holds. D resets a flat grid upward and keeps inventory on a floor stop.
Compare full and split periods. Choose the most relevant supported observation, limitation
and verification check. Return one JSON object with exactly the following keys and one
exact string per key selected from its list. Do not provide instructions for trading.
""" + json.dumps(CHOICES)
COUNTS = set("""peak_shares end_shares sessions bars observed_days active_days invested_days
filtered_days missing_days below_days cancelled_buys filter_cancels orders fills resets""".split())
MEASURES = set("""start_equity end_equity net return_pct drawdown_pct fees mean_use_pct
return_per_use fill_pct turnover""".split())
SEND = """sessions observed_days active_days invested_days missing_days filtered_days fills
end_shares resets return_pct drawdown_pct mean_use_pct fees""".split()


def require(ok):
    if not ok:
        raise ValueError("Invalid assessment data.")


def fields(obj, names):
    require(type(obj) is dict and obj.keys() == set(names))


def number(value):
    return type(value) is str and re.fullmatch(r"-?[0-9]{1,9}(?:\.[0-9]{1,8})?", value)


def payload(raw):
    data = json.loads(raw, object_pairs_hook=_unique)
    fields(data, ["symbol", "start", "split", "end", "sha256", "variants", "costs"])
    require(data["symbol"] == "AAPL")
    require(isinstance(data["sha256"], str) and re.fullmatch("[A-F0-9]{64}", data["sha256"]))
    dates = [data[k] for k in ("start", "split", "end")]
    require(all(isinstance(d, str) and date.fromisoformat(d).isoformat() == d for d in dates))
    require(dates[0] < dates[1] <= dates[2])
    fields(data["costs"], ["order", "share", "sec", "taf", "slippage"])
    require(all(number(n) and not n.startswith("-") for n in data["costs"].values()))
    fields(data["variants"], "ABCD")
    for periods in data["variants"].values():
        fields(periods, ["full", "first", "second"])
        for label, metrics in periods.items():
            fields(metrics, COUNTS | MEASURES)
            for k in COUNTS:
                require(type(metrics[k]) is int and 0 <= metrics[k] <= 10_000_000)
            for k in MEASURES:
                require(number(metrics[k]) or
                        (k in ("return_per_use", "fill_pct") and metrics[k] is None))
            periods[label] = {k: metrics[k] for k in SEND}
    del data["sha256"]
    return data


def assess(raw, key):
    facts = payload(raw)
    require(isinstance(key, str) and key.strip())
    record = dict(input_id=hashlib.sha256(raw).hexdigest(), model=deepseek.MODEL,
                  prompt_version=VERSION, timestamp=datetime.now(UTC).isoformat(), usage={})
    try:
        answer, usage = deepseek.complete(key, facts, PROMPT)
        record["usage"] = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                           if type(usage.get(k)) is int and 0 <= usage[k] <= 100_000_000}
        result = json.loads(answer, object_pairs_hook=_unique)
        fields(result, CHOICES)
        require(all(result[k] in choices for k, choices in CHOICES.items()))
        record["assessment"] = result
    except deepseek.PermanentError as exc:
        record["error"] = "balance" if exc.status == 402 else "authentication"
    except deepseek.TemporaryError as exc:
        allowed = ("rate_limit", "http_error", "timeout", "invalid_response")
        record["error"] = str(exc) if str(exc) in allowed else "transport"
    except (ValueError, RecursionError):
        record["error"] = "invalid_response"
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--paid-assessment", action="store_true",
                        help="Send one paid DeepSeek request using DEEPSEEK_API_KEY.")
    args = parser.parse_args(argv)
    try:
        raw = args.summary.read_bytes()
        if not args.paid_assessment:
            print("Local preview only. A paid request may incur input and output token charges.")
            print(json.dumps(payload(raw), indent=2))
            return 0
        key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not key:
            parser.error("A paid assessment requires DEEPSEEK_API_KEY.")
        RESULTS.mkdir(exist_ok=True, parents=True)
        path = RESULTS / (datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + ".json")
        result = assess(raw, key)
        with path.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        print(path, result.get("error", "saved"))
        return int("error" in result)
    except (ValueError, RecursionError):
        parser.error("Invalid Task 03 summary.")
    except OSError:
        parser.error("Cannot read the summary or save the assessment.")


if __name__ == "__main__":
    raise SystemExit(main())
