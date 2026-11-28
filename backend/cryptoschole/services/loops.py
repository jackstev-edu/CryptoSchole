"""Supervised background loops: never die, back off on errors, report health."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import structlog

from .. import clock
from ..clients.kraken_ws import backoff_delay

log = structlog.get_logger(__name__)


@dataclass
class LoopHealth:
    name: str
    last_ok: float | None = None
    last_error: str | None = None
    last_error_ts: float | None = None
    errors: int = 0
    runs: int = 0
    consecutive_errors: int = 0
    extra: dict = field(default_factory=dict)

    def age(self) -> float | None:
        return None if self.last_ok is None else clock.now() - self.last_ok

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "age": None if self.last_ok is None else round(clock.now() - self.last_ok, 1),
            "last_error": self.last_error,
            "errors": self.errors,
            "runs": self.runs,
            **self.extra,
        }


async def periodic(
    health: LoopHealth,
    interval: Callable[[], float],
    step: Callable[[], Awaitable[None]],
    *,
    initial_delay: float = 0.0,
) -> None:
    """Run ``step`` forever every ``interval()`` seconds. Errors back off exponentially with jitter."""
    if initial_delay > 0:
        await asyncio.sleep(initial_delay)
    while True:
        try:
            await step()
            health.last_ok = clock.now()
            health.runs += 1
            health.consecutive_errors = 0
            delay = interval()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a loop must survive any single failure
            health.errors += 1
            health.consecutive_errors += 1
            health.last_error = f"{type(exc).__name__}: {exc}"[:200]
            health.last_error_ts = clock.now()
            delay = max(interval(), backoff_delay(min(health.consecutive_errors, 8)))
            if health.consecutive_errors in (1, 5) or health.consecutive_errors % 25 == 0:
                log.warning("loop.error", loop=health.name, error=health.last_error, retry_in=round(delay, 1))
        await asyncio.sleep(delay)
