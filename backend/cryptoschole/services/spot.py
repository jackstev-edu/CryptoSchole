"""Spot proxy for the settlement index.

Kalshi settles on CF Benchmarks' real-time index (BRTI / ETHUSD_RTI), which we cannot
read without an entitlement. The proxy is the MEDIAN of fresh mid-quotes from several
venues, sampled once per second into a ring buffer so that window averages (the last
60 s before expiry, a 15-minute contract's starting window) can be computed exactly
the way the contract terms describe.
"""

from __future__ import annotations

import asyncio
import statistics
from collections import deque
from collections.abc import Callable

import structlog

from .. import clock
from ..bus import EventBus
from ..clients.kraken_ws import KrakenTickerStream
from ..clients.public_data import Bar, PublicData, Quote
from ..db import Database, SpotBar
from ..settings import ConfigStore
from .loops import LoopHealth, periodic

log = structlog.get_logger(__name__)


class SpotService:
    def __init__(self, config: ConfigStore, bus: EventBus, data: PublicData, db: Database | None = None) -> None:
        self.config = config
        self.bus = bus
        self.data = data
        self.db = db
        self.quotes: dict[str, dict[str, Quote]] = {}
        self.history: dict[str, deque[tuple[int, float]]] = {}
        self.bars: dict[str, deque[Bar]] = {}
        self._forming: dict[str, Bar] = {}
        self.health: dict[str, LoopHealth] = {}
        self.sample_listeners: list[Callable[[str, int, float], None]] = []
        self.bar_listeners: list[Callable[[str, Bar], None]] = []
        self._stream: KrakenTickerStream | None = None
        self._tasks: list[asyncio.Task] = []
        self._last_sample: dict[str, tuple[int, float]] = {}

    # ------------------------------------------------------------------ lifecycle

    @property
    def assets(self) -> list[str]:
        return list(self.config.app.assets)

    def _ensure(self, asset: str) -> None:
        if asset not in self.history:
            self.quotes[asset] = {}
            self.history[asset] = deque(maxlen=self.config.app.spot.history_seconds)
            self.bars[asset] = deque(maxlen=1500)

    async def start(self) -> None:
        for asset in self.assets:
            self._ensure(asset)
        venues = self.config.app.spot.venues
        poll = lambda: self.config.app.spot.rest_poll_seconds  # noqa: E731
        if "kraken" in venues:
            self._stream = KrakenTickerStream(self.assets, self.on_quote)
            self._tasks.append(asyncio.create_task(self._stream.run(), name="kraken-ws"))
            # REST fallback keeps Kraken in the median while the socket reconnects.
            self._spawn("kraken_rest", lambda: 5.0, self._poll_kraken_rest)
        if "coinbase" in venues:
            self._spawn("coinbase", poll, lambda: self._poll_each(self.data.coinbase_ticker))
        if "bitstamp" in venues:
            self._spawn("bitstamp", poll, lambda: self._poll_each(self.data.bitstamp_ticker))
        if "gemini" in venues:
            self._spawn("gemini", poll, lambda: self._poll_each(self.data.gemini_ticker))
        self._tasks.append(asyncio.create_task(self._seed_bars(), name="seed-bars"))
        self._tasks.append(asyncio.create_task(self._sampler(), name="spot-sampler"))

    def _spawn(self, name: str, interval: Callable[[], float], step: Callable) -> None:
        self.health[name] = LoopHealth(name)
        self._tasks.append(asyncio.create_task(periodic(self.health[name], interval, step), name=f"spot-{name}"))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    # ------------------------------------------------------------------ feeds

    def on_quote(self, quote: Quote) -> None:
        if quote.bid <= 0 or quote.ask <= 0 or quote.asset not in self.assets:
            return
        self._ensure(quote.asset)
        # Use our receive time for freshness: venue timestamps can lag or drift.
        self.quotes[quote.asset][quote.venue] = Quote(quote.venue, quote.asset, quote.bid, quote.ask, clock.now())

    async def _poll_kraken_rest(self) -> None:
        if self._stream is not None and self._stream.connected and (self._stream.last_message or 0) > clock.now() - 5:
            return
        for quote in await self.data.kraken_tickers(self.assets):
            self.on_quote(quote)

    async def _poll_each(self, fetch: Callable) -> None:
        results = await asyncio.gather(*(fetch(a) for a in self.assets), return_exceptions=True)
        errors = [r for r in results if isinstance(r, Exception)]
        for quote in results:
            if isinstance(quote, Quote):
                self.on_quote(quote)
        if errors and len(errors) == len(results):
            raise errors[0]

    async def _seed_bars(self) -> None:
        """Start with Kraken's last 12 hours of 1-minute bars so vol and charts are warm immediately."""
        for asset in self.assets:
            for attempt in range(4):
                try:
                    bars = await self.data.kraken_ohlc(asset, 1)
                    existing = {b.ts for b in self.bars[asset]}
                    merged = sorted([b for b in bars[:-1] if b.ts not in existing] + list(self.bars[asset]), key=lambda b: b.ts)
                    self.bars[asset].clear()
                    self.bars[asset].extend(merged)
                    for listener in self.bar_listeners:
                        listener(asset, merged[-1]) if merged else None
                    break
                except Exception as exc:  # noqa: BLE001
                    log.warning("spot.seed_failed", asset=asset, error=str(exc)[:120])
                    await asyncio.sleep(2 + 3 * attempt)

    # ------------------------------------------------------------------ proxy

    def fresh_quotes(self, asset: str) -> dict[str, Quote]:
        cutoff = clock.now() - self.config.app.spot.stale_seconds
        return {v: q for v, q in self.quotes.get(asset, {}).items() if q.ts >= cutoff}

    def price(self, asset: str) -> float | None:
        """Median mid across venues with a fresh quote. None when nothing is fresh."""
        fresh = self.fresh_quotes(asset)
        if not fresh:
            return None
        return statistics.median(q.mid for q in fresh.values())

    def age(self, asset: str) -> float | None:
        """Seconds since the newest quote feeding the proxy."""
        quotes = self.quotes.get(asset, {})
        if not quotes:
            return None
        return clock.now() - max(q.ts for q in quotes.values())

    def last_price(self, asset: str) -> float | None:
        """Latest sampled proxy price (may be slightly stale); for display, not for trading."""
        last = self._last_sample.get(asset)
        return last[1] if last else None

    def venues(self, asset: str) -> dict[str, dict[str, float]]:
        now = clock.now()
        return {v: {"mid": q.mid, "bid": q.bid, "ask": q.ask, "age": round(now - q.ts, 2)} for v, q in self.quotes.get(asset, {}).items()}

    async def _sampler(self) -> None:
        """Once per second: sample the proxy, update the forming bar, notify listeners."""
        while True:
            now = clock.now()
            await asyncio.sleep(1.0 - (now % 1.0) + 0.01)
            ts = int(clock.now())
            for asset in self.assets:
                price = self.price(asset)
                if price is None:
                    continue
                self.record_sample(asset, ts, price)

    def record_sample(self, asset: str, ts: int, price: float) -> None:
        """Append one 1-second sample (public so tests and the backtester can drive it)."""
        self._ensure(asset)
        hist = self.history[asset]
        if hist and hist[-1][0] >= ts:
            return
        hist.append((ts, price))
        self._last_sample[asset] = (ts, price)
        for listener in self.sample_listeners:
            listener(asset, ts, price)
        self._update_bar(asset, ts, price)
        self.bus.publish("spot", {"asset": asset, "price": price, "ts": ts, "venues": len(self.fresh_quotes(asset))})

    def _update_bar(self, asset: str, ts: int, price: float) -> None:
        start = ts - ts % 60
        bar = self._forming.get(asset)
        if bar is None or bar.ts != start:
            if bar is not None:
                self._close_bar(asset, bar)
            self._forming[asset] = Bar(start, price, price, price, price)
            return
        self._forming[asset] = Bar(bar.ts, bar.open, max(bar.high, price), min(bar.low, price), price)

    def _close_bar(self, asset: str, bar: Bar) -> None:
        bars = self.bars[asset]
        if bars and bars[-1].ts >= bar.ts:
            return
        bars.append(bar)
        for listener in self.bar_listeners:
            listener(asset, bar)
        if self.db is not None:
            try:
                with self.db.session() as s:
                    s.merge(SpotBar(asset=asset, ts=bar.ts, open=bar.open, high=bar.high, low=bar.low, close=bar.close))
                    s.commit()
            except Exception:  # noqa: BLE001
                log.exception("spot.bar_persist_failed")

    # ------------------------------------------------------------------ queries

    def window_mean(self, asset: str, start_ts: float, end_ts: float) -> tuple[float | None, int]:
        """Mean of the 1-second samples with start <= ts < end, and how many there were."""
        hist = self.history.get(asset)
        if not hist:
            return None, 0
        total = 0.0
        count = 0
        for ts, price in reversed(hist):
            if ts >= end_ts:
                continue
            if ts < start_ts:
                break
            total += price
            count += 1
        return (total / count if count else None), count

    def recent(self, asset: str, seconds: int) -> list[tuple[int, float]]:
        hist = self.history.get(asset) or ()
        cutoff = clock.now() - seconds
        return [(ts, p) for ts, p in hist if ts >= cutoff]

    def recent_bars(self, asset: str, n: int) -> list[Bar]:
        bars = list(self.bars.get(asset) or ())
        forming = self._forming.get(asset)
        if forming is not None and (not bars or bars[-1].ts < forming.ts):
            bars.append(forming)
        return bars[-n:]

    def closed_bars(self, asset: str, n: int) -> list[Bar]:
        return list(self.bars.get(asset) or ())[-n:]

    def status(self) -> dict:
        out = {}
        for asset in self.assets:
            age = self.age(asset)
            out[asset] = {
                "price": self.price(asset),
                "last": self.last_price(asset),
                "age": None if age is None else round(age, 2),
                "venues": self.venues(asset),
                "fresh_venues": len(self.fresh_quotes(asset)),
            }
        return out
