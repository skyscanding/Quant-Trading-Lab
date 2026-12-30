"""The only network boundary for DeepSeek. Never expose remote error details."""

import json

import requests

MODEL = "deepseek-flash"

PROMPT = """You manage one long-only US stock grid with sandbox money. Use only the facts
provided. Null means unknown, not zero. Return exactly one json object like these:
{"action":"HOLD","reason":"No clear range."}
{"action":"START","symbol":"AAPL","lower":96,"upper":104,"levels":6,"shares":1,"floor":93,"reason":"Price swings inside this range."}
{"action":"EXIT","reason":"The range broke."}
HOLD changes nothing. START only when stopped and flat. Choose a supplied symbol,
lower < last < upper, 2 to 50 levels and whole shares per level. The floor below
lower is the stop-loss. EXIT stops a running grid and sells its shares at market.
To change ranges EXIT first and START later. Code discards decisions outside limits.
Each percentage step must earn well over the bid-ask spread plus $0.01 per order.
Shares kept after close can gap below the floor overnight. A grid suits prices swinging
in a range. HOLD for strong trends, earnings within the next few days or no clear case.
Give reason as one plain English sentence under 200 characters."""


class PermanentError(Exception):
    """Switch off until the user corrects the problem."""

    def __init__(self, status: int) -> None:
        self.status = status
        self.message = ("The DeepSeek account has no balance." if status == 402
                        else "DeepSeek refused the key.")
        super().__init__(self.message)


class TemporaryError(Exception):
    """Wait until the next question."""


def ask(key: str, facts: dict) -> str:
    return complete(key, facts, PROMPT)[0]


def complete(key: str, facts: dict, prompt: str) -> tuple[str, dict]:
    try:
        response = requests.post(
            "https://api.deepseek.com/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            timeout=(5, 30),
            allow_redirects=False,
            json=dict(
                model=MODEL, thinking={"type": "disabled"}, temperature=0,
                max_tokens=500, response_format={"type": "json_object"}, stream=False,
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": json.dumps(facts, allow_nan=False, separators=(",", ":"))},
                ],
            ),
        )
        if response.status_code in (401, 402):
            raise PermanentError(response.status_code)
        if response.status_code == 200:
            body = response.json()
            choice = body["choices"][0]
            answer = choice["message"]["content"]
            if (choice["finish_reason"] == "stop" and isinstance(answer, str)
                    and answer.strip() and key not in answer):
                usage = body.get("usage")
                return answer, usage if isinstance(usage, dict) else {}
            raise TemporaryError("invalid_response")
        raise TemporaryError("rate_limit" if response.status_code == 429 else "http_error")
    except requests.Timeout:
        raise TemporaryError("timeout") from None
    except (PermanentError, TemporaryError):
        raise
    except Exception:  # noqa: BLE001 - the exception can contain credentials
        raise TemporaryError("DeepSeek did not answer.") from None
