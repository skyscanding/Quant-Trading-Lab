"""Reconnect/backoff state machine (W2-D2, transport-agnostic).

Drives any long-lived connection coroutine (websocket stream, SSE, poll
session): run it, and when it ends — cleanly or by exception — wait an
exponentially growing delay and reconnect. A connection that stayed up at
least ``reset_after`` seconds resets the ladder; ``max_failures`` consecutive
short-lived attempts end the loop ("gave_up") so a dead endpoint cannot spin
forever. Clock and sleep are injectable, so the machine is fully testable
with a fake clock and zero real waiting.

Contract for ``connect``: an async callable that runs for the life of one
connection. Returning normally means a clean disconnect; raising means a
failed/broken connection. Both back off (a server that instantly closes
cleanly must not hot-loop). ``asyncio.CancelledError`` always propagates.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

log = logging.getLogger("news_agent.monitor.backoff")


async def run_with_reconnect(
        connect: Callable[[], Awaitable[None]], *,
        stop: asyncio.Event,
        base_delay: float = 1.0,
        factor: float = 2.0,
        max_delay: float = 60.0,
        max_failures: int = 8,
        reset_after: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        on_event: Callable[..., None] | None = None) -> str:
    """Supervise ``connect`` until ``stop`` is set. Returns "stopped" or
    "gave_up"."""
    def emit(kind: str, **kw) -> None:
        if on_event is not None:
            try:
                on_event(kind, **kw)
            except Exception:  # noqa: BLE001  (observer must not kill the loop)
                log.debug("on_event observer raised", exc_info=True)

    failures = 0
    while not stop.is_set():
        started = clock()
        try:
            await connect()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001  (every failure is a retry case)
            log.warning("connection ended with error: %s", exc)
            emit("disconnect", error=str(exc))
        else:
            emit("disconnect", error=None)
        if stop.is_set():
            return "stopped"

        if clock() - started >= reset_after:
            failures = 0                    # it was a real, long-lived session
        failures += 1
        if failures > max_failures:
            emit("give_up", failures=failures)
            log.error("giving up after %d consecutive short-lived connections",
                      failures)
            return "gave_up"

        delay = min(max_delay, base_delay * factor ** (failures - 1))
        emit("reconnect", attempt=failures, delay=delay)
        try:
            await asyncio.wait_for(_wait_or_sleep(stop, delay, sleep),
                                   timeout=None)
        except asyncio.CancelledError:
            raise
    return "stopped"


async def _wait_or_sleep(stop: asyncio.Event, delay: float,
                         sleep: Callable[[float], Awaitable[None]]) -> None:
    """Sleep ``delay`` but wake immediately if ``stop`` gets set (only when
    using the real asyncio sleep; injected fake sleeps just run)."""
    if sleep is asyncio.sleep:
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
    else:
        await sleep(delay)
