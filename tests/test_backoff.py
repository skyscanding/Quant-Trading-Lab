"""W2-D2 [FABLE]: reconnect/backoff state machine — fake clock, no network."""
from __future__ import annotations

import asyncio

import pytest

from news_agent.monitor.backoff import run_with_reconnect


class Harness:
    """Fake clock + sleep; scripted connect behaviors."""

    def __init__(self, script):
        # script: list of ("raise", uptime) | ("return", uptime) | ("stop", uptime)
        self.script = list(script)
        self.now = 0.0
        self.sleeps: list[float] = []
        self.events: list[tuple] = []
        self.stop = asyncio.Event()

    def clock(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay

    async def connect(self) -> None:
        if not self.script:
            self.stop.set()
            return
        action, uptime = self.script.pop(0)
        self.now += uptime
        if action == "raise":
            raise ConnectionError("boom")
        if action == "stop":
            self.stop.set()

    def on_event(self, kind: str, **kw) -> None:
        self.events.append((kind, kw))

    def run(self, **kw):
        return asyncio.run(run_with_reconnect(
            self.connect, stop=self.stop, sleep=self.sleep, clock=self.clock,
            on_event=self.on_event, **kw))


def test_exponential_backoff_sequence_and_cap():
    h = Harness([("raise", 0.0)] * 5 + [("stop", 0.0)])
    result = h.run(base_delay=1.0, factor=2.0, max_delay=8.0, reset_after=30.0)
    assert result == "stopped"
    assert h.sleeps == [1.0, 2.0, 4.0, 8.0, 8.0]      # capped at max_delay


def test_long_lived_connection_resets_backoff():
    # two quick failures, then a connection that lives 100s, then a failure:
    # the post-uptime failure restarts the ladder at base delay
    h = Harness([("raise", 0.0), ("raise", 0.0), ("raise", 100.0),
                 ("stop", 0.0)])
    h.run(base_delay=1.0, factor=2.0, max_delay=60.0, reset_after=30.0)
    assert h.sleeps == [1.0, 2.0, 1.0]


def test_gives_up_after_max_consecutive_failures():
    h = Harness([("raise", 0.0)] * 10)
    result = h.run(base_delay=0.5, max_failures=3, reset_after=30.0)
    assert result == "gave_up"
    assert len(h.sleeps) == 3                          # slept between tries only
    assert ("give_up", {"failures": 4}) in [(k, v) for k, v in h.events] or \
        any(k == "give_up" for k, _ in h.events)


def test_stop_during_connection_exits_without_sleep():
    h = Harness([("stop", 5.0)])
    result = h.run()
    assert result == "stopped"
    assert h.sleeps == []


def test_clean_disconnect_also_backs_off():
    # a server that immediately closes cleanly must not hot-loop
    h = Harness([("return", 0.0), ("return", 0.0), ("stop", 0.0)])
    h.run(base_delay=1.0, factor=2.0, reset_after=30.0)
    assert h.sleeps == [1.0, 2.0]


def test_events_emitted_for_reconnects():
    h = Harness([("raise", 0.0), ("stop", 0.0)])
    h.run(base_delay=1.0)
    kinds = [k for k, _ in h.events]
    assert "reconnect" in kinds


def test_cancellation_propagates():
    async def scenario():
        stop = asyncio.Event()

        async def hang():
            await asyncio.sleep(3600)

        task = asyncio.create_task(run_with_reconnect(hang, stop=stop))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
