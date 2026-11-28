"""Kalshi WebSocket order books (DEMO exchange only).

Kalshi's WebSocket needs an authenticated connection even for public channels, and this
app only ever holds demo credentials, so the stream connects to the demo host and nowhere
else. Production market data is polled over keyless REST instead.

Resilience:
* ``seq`` must be contiguous per subscription. A gap means a missed message, so the local
  book can no longer be trusted: it is replaced from a REST snapshot at once, and a fresh
  WebSocket snapshot is requested so the stream is consistent again.
* Reconnects use exponential backoff with jitter.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import structlog
import websockets

from .. import clock
from ..execution.orderbook import OrderBook
from ..safety import LiveTradingForbidden
from .kalshi_auth import KalshiSigner
from .kalshi_http import DEMO_WS, DEMO_WS_HOSTS
from .kraken_ws import backoff_delay

log = structlog.get_logger(__name__)

ZERO = Decimal(0)


def guard_ws_url(url: str) -> None:
    """Only the demo WebSocket hosts are reachable."""
    parts = urlsplit(url)
    if parts.scheme != "wss" or (parts.hostname or "").lower() not in DEMO_WS_HOSTS:
        raise LiveTradingForbidden(f"Kalshi WebSocket is only allowed on the demo exchange, not {parts.hostname!r}")


class BookKeeper:
    """Applies ``orderbook_snapshot`` / ``orderbook_delta`` messages and detects sequence gaps."""

    def __init__(self) -> None:
        self.levels: dict[str, dict[str, dict[Decimal, Decimal]]] = {}
        self.updated: dict[str, float] = {}
        self.last_seq: dict[int, int] = {}  # sid -> last seq seen
        self.gaps = 0
        self.stale: set[str] = set()  # tickers whose book must be replaced before use

    def apply(self, message: dict[str, Any]) -> str:
        """Returns "snapshot", "delta", "gap" (the caller must resync) or "ignored"."""
        kind = message.get("type")
        if kind not in ("orderbook_snapshot", "orderbook_delta"):
            return "ignored"
        sid, seq = message.get("sid"), message.get("seq")
        gap = False
        if isinstance(sid, int) and isinstance(seq, int):
            previous = self.last_seq.get(sid)
            gap = previous is not None and seq != previous + 1
            self.last_seq[sid] = seq
        body = message.get("msg") or {}
        ticker = body.get("market_ticker")
        if not ticker:
            return "gap" if gap else "ignored"
        if gap:
            # Something was missed on this subscription: every book fed by it is suspect.
            self.gaps += 1
            self.stale.update(self.levels)
            self.stale.add(ticker)

        if kind == "orderbook_snapshot":
            self.levels[ticker] = {
                "yes": self._side(body.get("yes_dollars_fp")),
                "no": self._side(body.get("no_dollars_fp")),
            }
            self.updated[ticker] = clock.now()
            self.stale.discard(ticker)  # a snapshot is a full replacement
            return "gap" if gap and self.stale else "snapshot"

        if gap or ticker in self.stale or ticker not in self.levels:
            return "gap"  # never apply a delta on top of a book we do not trust
        try:
            price, delta = Decimal(str(body["price_dollars"])), Decimal(str(body["delta_fp"]))
        except (KeyError, ArithmeticError):
            return "ignored"
        side = self.levels[ticker]["yes" if body.get("side") == "yes" else "no"]
        quantity = side.get(price, ZERO) + delta
        if quantity > 0:
            side[price] = quantity
        else:
            side.pop(price, None)
        self.updated[ticker] = clock.now()
        return "delta"

    @staticmethod
    def _side(rows: Any) -> dict[Decimal, Decimal]:
        out: dict[Decimal, Decimal] = {}
        for row in rows or []:
            try:
                price, quantity = Decimal(str(row[0])), Decimal(str(row[1]))
            except (ArithmeticError, IndexError, TypeError):
                continue
            if quantity > 0:
                out[price] = quantity
        return out

    def replace(self, ticker: str, book: OrderBook) -> None:
        """Install a REST snapshot for ``ticker`` (resync after a gap)."""
        self.levels[ticker] = {"yes": dict(book.yes_bids), "no": dict(book.no_bids)}
        self.updated[ticker] = book.ts
        self.stale.discard(ticker)

    def book(self, ticker: str) -> OrderBook | None:
        """The current book, or None if we have none or it is waiting for a resync."""
        levels = self.levels.get(ticker)
        if levels is None or ticker in self.stale:
            return None
        return OrderBook(
            yes_bids=sorted(levels["yes"].items(), key=lambda lv: lv[0], reverse=True),
            no_bids=sorted(levels["no"].items(), key=lambda lv: lv[0], reverse=True),
            ts=self.updated.get(ticker, clock.now()),
        )


class KalshiOrderbookStream:
    def __init__(self, signer: KalshiSigner, tickers: Callable[[], list[str]], *, url: str = DEMO_WS,
                 rest_snapshot: Callable[[list[str]], Awaitable[dict[str, OrderBook]]] | None = None) -> None:
        guard_ws_url(url)
        self.url = url
        self.signer = signer
        self.tickers = tickers
        self.rest_snapshot = rest_snapshot
        self.books = BookKeeper()
        self.connected = False
        self.reconnects = 0
        self.last_error: str | None = None
        self._id = 0

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    async def resync(self, ws: Any, tickers: list[str]) -> None:
        """Replace suspect books from REST now, and ask the stream for fresh snapshots."""
        if self.rest_snapshot is not None and tickers:
            try:
                for ticker, book in (await self.rest_snapshot(tickers)).items():
                    self.books.replace(ticker, book)
            except Exception as exc:  # noqa: BLE001
                log.warning("kalshi_ws.rest_resync_failed", error=str(exc)[:160])
        if tickers:
            await ws.send(json.dumps({"id": self._next_id(), "cmd": "update_subscription",
                                      "params": {"channels": ["orderbook_delta"], "market_tickers": tickers, "action": "get_snapshot"}}))

    async def handle(self, ws: Any, raw: str | bytes) -> str:
        try:
            message = json.loads(raw)
        except (ValueError, TypeError):
            return "ignored"
        outcome = self.books.apply(message)
        if outcome == "gap":
            log.warning("kalshi_ws.sequence_gap", gaps=self.books.gaps)
            await self.resync(ws, sorted(self.books.stale))
        return outcome

    async def run(self) -> None:
        attempt = 0
        path = urlsplit(self.url).path
        while True:
            tickers = self.tickers()
            if not tickers:
                await asyncio.sleep(5)
                continue
            try:
                headers = self.signer.headers("GET", path)
                async with websockets.connect(self.url, additional_headers=headers, ping_interval=20, ping_timeout=20, close_timeout=5) as ws:
                    self.connected, attempt = True, 0
                    self.books = BookKeeper()  # a new connection has new sids and sequence numbers
                    await ws.send(json.dumps({"id": self._next_id(), "cmd": "subscribe",
                                              "params": {"channels": ["orderbook_delta"], "market_tickers": tickers}}))
                    async for raw in ws:
                        await self.handle(ws, raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"[:160]
            self.connected = False
            self.reconnects += 1
            delay = backoff_delay(attempt)
            attempt += 1
            log.warning("kalshi_ws.reconnecting", error=self.last_error, delay=round(delay, 2))
            await asyncio.sleep(delay)
