"""In-process asyncio event bus.

Publishers never block: a slow subscriber loses its oldest events instead of
stalling the engine. Topics are plain strings ("spot", "model", "fill", ...).
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

log = structlog.get_logger(__name__)

Handler = Callable[[str, Any], Awaitable[None] | None]


class Subscription:
    def __init__(self, bus: EventBus, topics: tuple[str, ...], maxsize: int) -> None:
        self._bus = bus
        self.topics = topics
        self.queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0

    def _offer(self, topic: str, payload: Any) -> None:
        if self.queue.full():
            try:
                self.queue.get_nowait()
                self.dropped += 1
            except asyncio.QueueEmpty:  # pragma: no cover - race only
                pass
        self.queue.put_nowait((topic, payload))

    async def get(self) -> tuple[str, Any]:
        return await self.queue.get()

    def close(self) -> None:
        self._bus._unsubscribe(self)


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, list[Subscription]] = defaultdict(list)
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._tasks: set[asyncio.Task[None]] = set()

    def subscribe(self, *topics: str, maxsize: int = 2000) -> Subscription:
        """Queue-backed subscription. ``"*"`` receives every topic."""
        sub = Subscription(self, topics, maxsize)
        for topic in topics:
            self._subs[topic].append(sub)
        return sub

    def _unsubscribe(self, sub: Subscription) -> None:
        for topic in sub.topics:
            if sub in self._subs.get(topic, []):
                self._subs[topic].remove(sub)

    def on(self, topic: str, handler: Handler) -> None:
        """Register a callback (sync or async). Exceptions are logged, never raised."""
        self._handlers[topic].append(handler)

    def publish(self, topic: str, payload: Any = None) -> None:
        for sub in (*self._subs.get(topic, ()), *self._subs.get("*", ())):
            sub._offer(topic, payload)
        for handler in (*self._handlers.get(topic, ()), *self._handlers.get("*", ())):
            try:
                result = handler(topic, payload)
                if asyncio.iscoroutine(result):
                    task = asyncio.get_running_loop().create_task(self._guard(topic, result))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
            except Exception:  # noqa: BLE001 - a bad handler must not break publishers
                log.exception("bus.handler_failed", topic=topic)

    @staticmethod
    async def _guard(topic: str, coro: Awaitable[None]) -> None:
        try:
            await coro
        except Exception:  # noqa: BLE001
            log.exception("bus.async_handler_failed", topic=topic)
