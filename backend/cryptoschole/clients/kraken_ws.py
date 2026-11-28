"""Kraken public WebSocket v2 (ticker). Market data only: no auth, no order methods.

Reconnects with exponential backoff and jitter, and treats a silent socket as dead
(Kraken sends a heartbeat every second on an idle connection).
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Callable

import structlog
import websockets

from .. import clock
from .public_data import Quote

log = structlog.get_logger(__name__)

KRAKEN_WS_V2 = "wss://ws.kraken.com/v2"
SYMBOLS = {"BTC": "BTC/USD", "ETH": "ETH/USD"}
ASSET_BY_SYMBOL = {v: k for k, v in SYMBOLS.items()}


def backoff_delay(attempt: int, base: float = 0.5, cap: float = 30.0) -> float:
    """Exponential backoff with jitter: uniform in [0.5, 1.0] × min(cap, base·2^attempt)."""
    return random.uniform(0.5, 1.0) * min(cap, base * (2**attempt))


def parse_ticker_message(raw: str | bytes) -> list[Quote]:
    """Quotes from a v2 ``ticker`` snapshot/update; anything else yields []."""
    try:
        msg = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(msg, dict) or msg.get("channel") != "ticker":
        return []
    out = []
    now = clock.now()
    for row in msg.get("data") or []:
        asset = ASSET_BY_SYMBOL.get(row.get("symbol", ""))
        bid, ask = row.get("bid"), row.get("ask")
        if asset and bid and ask and bid > 0 and ask > 0:
            out.append(Quote("kraken", asset, float(bid), float(ask), now))
    return out


class KrakenTickerStream:
    def __init__(self, assets: list[str], on_quote: Callable[[Quote], None], *, url: str = KRAKEN_WS_V2,
                 silence_timeout: float = 15.0) -> None:
        self.assets = [a for a in assets if a in SYMBOLS]
        self.on_quote = on_quote
        self.url = url
        self.silence_timeout = silence_timeout
        self.connected = False
        self.last_message: float | None = None
        self.reconnects = 0

    async def run(self) -> None:
        attempt = 0
        while True:
            try:
                async with websockets.connect(self.url, ping_interval=20, ping_timeout=20, close_timeout=5, max_size=2**20) as ws:
                    await ws.send(json.dumps({
                        "method": "subscribe",
                        "params": {"channel": "ticker", "symbol": [SYMBOLS[a] for a in self.assets], "event_trigger": "bbo"},
                    }))
                    self.connected = True
                    attempt = 0
                    log.info("kraken_ws.connected", symbols=self.assets)
                    while True:
                        raw = await asyncio.wait_for(ws.recv(), timeout=self.silence_timeout)
                        self.last_message = clock.now()
                        for quote in parse_ticker_message(raw):
                            self.on_quote(quote)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - any failure means reconnect
                self.connected = False
                self.reconnects += 1
                delay = backoff_delay(attempt)
                attempt += 1
                log.warning("kraken_ws.reconnecting", error=f"{type(exc).__name__}: {exc}"[:160], delay=round(delay, 2))
                await asyncio.sleep(delay)
