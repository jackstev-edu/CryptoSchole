"""WebSocket fan-out: one socket per browser, every bus event forwarded as JSON."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..safety import is_cross_site

log = structlog.get_logger(__name__)
router = APIRouter()

#: Topics pushed to browsers. Internal-only topics are simply not listed.
PUBLIC_TOPICS = (
    "spot", "vol", "model", "ladder", "fill", "decision", "pnl", "news", "health", "engine",
    "strategy", "replicator", "hedge", "settlement", "kraken", "backtest",
)  # fmt: skip


def _default(value: Any) -> Any:
    from decimal import Decimal

    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return str(value)


@router.websocket("/ws")
async def ws_endpoint(socket: WebSocket) -> None:
    # WebSockets are not covered by the browser's same-origin policy, so check it ourselves:
    # another website must not be able to read the live feed from localhost.
    if is_cross_site(socket.headers):
        await socket.close(code=1008)
        return
    await socket.accept()
    runtime = socket.app.state.runtime
    sub = runtime.bus.subscribe(*PUBLIC_TOPICS, maxsize=500)

    async def pump() -> None:
        while True:
            topic, payload = await sub.get()
            await socket.send_text(json.dumps({"topic": topic, "data": payload}, default=_default))

    async def drain() -> None:
        # We do not act on client messages; reading keeps disconnects visible.
        while True:
            await socket.receive_text()

    try:
        await socket.send_text(json.dumps({"topic": "hello", "data": runtime.health()}, default=_default))
        tasks = [asyncio.create_task(pump()), asyncio.create_task(drain())]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            exc = task.exception()
            if exc and not isinstance(exc, WebSocketDisconnect):
                log.debug("ws.closed", error=str(exc))
    except WebSocketDisconnect:
        pass
    finally:
        sub.close()
