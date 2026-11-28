"""Kalshi market data over public REST (production, GET-only, no keys).

Discovers BTC/ETH hourly and 15-minute series, tracks the next expiry of each,
keeps order books for near-the-money strikes, and watches closed events until
Kalshi publishes their results.
"""

from __future__ import annotations

import asyncio
import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import structlog

from .. import clock
from ..bus import EventBus
from ..clients.kalshi_http import KalshiHTTP
from ..db import Database, KalshiMarket
from ..execution.orderbook import OrderBook
from ..pricing.binary import INF, yes_interval
from ..pricing.fees import FeeSchedule
from ..pricing.ticks import PriceGrid
from ..settings import ConfigStore
from .loops import LoopHealth, periodic

log = structlog.get_logger(__name__)

_ASSET_PATTERNS = (("BTC", re.compile(r"\b(bitcoin|btc)\b", re.I)), ("ETH", re.compile(r"\b(ethereum|eth)\b", re.I)))
_SHORT_FREQUENCIES = {"hourly", "fifteen_min"}


def asset_of(text: str) -> str | None:
    if re.search(r"bitcoin cash|\bbch\b", text, re.I):
        return None
    for asset, pattern in _ASSET_PATTERNS:
        if pattern.search(text):
            return asset
    return None


def parse_settlement_method(rules_primary: str, rules_secondary: str = "") -> dict[str, Any]:
    """Read the settlement method out of the contract's rules text.

    Typical text: "the simple average of the sixty seconds of CF Benchmarks' Bitcoin
    Real-Time Index (BRTI) before 8 AM EST". Some terms trim the top and bottom 20%.
    """
    text = f"{rules_primary} {rules_secondary}"
    lowered = text.lower()
    window = 60.0
    match = re.search(r"(\d+|sixty|thirty)\s+(?:seconds|rti prices|one-second)", lowered)
    if match:
        word = match.group(1)
        window = {"sixty": 60.0, "thirty": 30.0}.get(word, float(word) if word.isdigit() else 60.0)
    trimmed = bool(re.search(r"trimm|top and bottom|highest and lowest \d+%|20%", lowered))
    index = "BRTI" if "brti" in lowered or "bitcoin" in lowered else "ETHUSD_RTI" if "eth" in lowered else "RTI"
    averaged = "average" in lowered
    return {
        "method": ("trimmed_mean" if trimmed else "mean") if averaged else "last",
        "window_seconds": window if averaged else 0.0,
        "trimmed": trimmed,
        "index": index,
        "relative_strike": bool(re.search(r"is at least the simple average|at least the .* average", lowered)),
    }


@dataclass
class MarketState:
    ticker: str
    series_ticker: str
    event_ticker: str
    asset: str
    kind: str  # above | range | updown
    strike_type: str
    floor_strike: float | None
    cap_strike: float | None
    open_ts: float | None
    close_ts: float
    title: str = ""
    subtitle: str = ""
    rules_primary: str = ""
    settlement: dict[str, Any] = field(default_factory=dict)
    grid: PriceGrid = field(default_factory=PriceGrid)
    fees: FeeSchedule = field(default_factory=FeeSchedule)
    status: str = "active"
    result: str = ""
    expiration_value: float | None = None
    # top of book from the listing endpoint (cached a few seconds by Kalshi)
    yes_bid: Decimal | None = None
    yes_ask: Decimal | None = None
    yes_bid_size: Decimal = Decimal(0)
    yes_ask_size: Decimal = Decimal(0)
    last_price: Decimal | None = None
    volume: float = 0.0
    open_interest: float = 0.0
    listing_ts: float = 0.0
    book: OrderBook | None = None
    tracked: bool = False

    @property
    def strike(self) -> float | None:
        """A single number to sort and chart by."""
        if self.kind == "range" and self.floor_strike is not None and self.cap_strike is not None:
            return 0.5 * (self.floor_strike + self.cap_strike)
        return self.floor_strike if self.floor_strike is not None else self.cap_strike

    @property
    def strike_known(self) -> bool:
        return self.kind != "updown" or (self.floor_strike is not None and self.floor_strike > 0)

    def interval(self) -> tuple[float, float] | None:
        """[lo, hi) of the settlement value for which YES pays, or None if the strike is not set yet."""
        if not self.strike_known:
            return None
        try:
            return yes_interval(self.strike_type, self.floor_strike, self.cap_strike)
        except ValueError:
            return None

    @property
    def is_open(self) -> bool:
        return self.status in ("active", "open") and clock.now() < self.close_ts

    def best(self, side: str) -> tuple[Decimal | None, Decimal | None]:
        """(bid, ask) for ``side`` from the freshest source: order book if we have one, else the listing."""
        if self.book is not None and self.book.ts >= self.listing_ts - 1:
            return self.book.best_bid(side), self.book.best_ask(side)
        one = Decimal(1)
        if side == "yes":
            return self.yes_bid, self.yes_ask
        return (None if self.yes_ask is None else one - self.yes_ask), (None if self.yes_bid is None else one - self.yes_bid)

    def quote_ts(self) -> float:
        return max(self.listing_ts, self.book.ts if self.book else 0.0)

    def mid(self) -> float | None:
        bid, ask = self.best("yes")
        if bid is None or ask is None or ask <= 0 or bid >= 1 or ask < bid:
            return None
        return float((bid + ask) / 2)


def _dec(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return None


def parse_market(raw: dict[str, Any], series_ticker: str, asset: str, fees: FeeSchedule) -> MarketState | None:
    """Build a MarketState from a Kalshi market object. Unsupported shapes return None."""
    strike_type = str(raw.get("strike_type") or "")
    floor = raw.get("floor_strike")
    cap = raw.get("cap_strike")
    close_ts = clock.to_ts(raw.get("close_time"))
    if close_ts is None or raw.get("market_type", "binary") != "binary":
        return None
    settlement = parse_settlement_method(raw.get("rules_primary") or "", raw.get("rules_secondary") or "")
    if settlement["relative_strike"] or "15M" in series_ticker.upper():
        kind = "updown"
    elif strike_type == "between":
        kind = "range"
    elif strike_type in ("greater", "greater_or_equal", "less", "less_or_equal"):
        kind = "above" if strike_type.startswith("greater") else "range"
    else:
        return None
    state = MarketState(
        ticker=raw["ticker"],
        series_ticker=series_ticker,
        event_ticker=raw.get("event_ticker") or "",
        asset=asset,
        kind=kind,
        strike_type=strike_type or "greater_or_equal",
        floor_strike=float(floor) if floor not in (None, "") else None,
        cap_strike=float(cap) if cap not in (None, "") else None,
        open_ts=clock.to_ts(raw.get("open_time")),
        close_ts=close_ts,
        title=raw.get("title") or "",
        subtitle=raw.get("yes_sub_title") or raw.get("subtitle") or "",
        rules_primary=raw.get("rules_primary") or "",
        settlement=settlement,
        grid=PriceGrid.from_market(raw),
        fees=fees,
    )
    update_listing(state, raw)
    return state


def update_listing(state: MarketState, raw: dict[str, Any], ts: float | None = None) -> None:
    """Refresh status, result and top-of-book from a market object."""
    state.status = str(raw.get("status") or state.status)
    state.result = str(raw.get("result") or "")
    value = raw.get("expiration_value")
    if value not in (None, ""):
        try:
            state.expiration_value = float(value)
        except (TypeError, ValueError):
            pass
    floor = raw.get("floor_strike")
    if floor not in (None, ""):
        state.floor_strike = float(floor)
    bid, ask = _dec(raw.get("yes_bid_dollars")), _dec(raw.get("yes_ask_dollars"))
    state.yes_bid = bid if bid is not None and bid > 0 else None
    state.yes_ask = ask if ask is not None and 0 < ask <= 1 else None
    state.yes_bid_size = _dec(raw.get("yes_bid_size_fp")) or Decimal(0)
    state.yes_ask_size = _dec(raw.get("yes_ask_size_fp")) or Decimal(0)
    last = _dec(raw.get("last_price_dollars"))
    state.last_price = last if last and last > 0 else None
    state.volume = float(raw.get("volume_fp") or 0)
    state.open_interest = float(raw.get("open_interest_fp") or 0)
    state.listing_ts = clock.now() if ts is None else ts


@dataclass
class EventState:
    event_ticker: str
    series_ticker: str
    asset: str
    close_ts: float
    title: str = ""
    markets: dict[str, MarketState] = field(default_factory=dict)
    refreshed_ts: float = 0.0
    settled: bool = False

    @property
    def kind(self) -> str:
        return next(iter(self.markets.values())).kind if self.markets else "above"


class KalshiData:
    def __init__(self, config: ConfigStore, bus: EventBus, http: KalshiHTTP, spot_price, sigma_for, db: Database | None = None) -> None:
        """``spot_price(asset)`` and ``sigma_for(asset, tau)`` are callables so tests can stub them."""
        self.config = config
        self.bus = bus
        self.http = http
        self.spot_price = spot_price
        self.sigma_for = sigma_for
        self.db = db
        self.series: dict[str, dict[str, Any]] = {}  # ticker -> {asset, fees, title, frequency}
        self.events: dict[str, EventState] = {}  # live (not yet expired) events we track
        self.closed: dict[str, EventState] = {}  # expired, waiting for results
        self.health = {name: LoopHealth(f"kalshi_{name}") for name in ("discovery", "markets", "books", "settlements")}
        self.settlement_listeners: list = []
        self.interest: callable = lambda: set()  # tickers that must stay tracked (open positions / checkpoints)
        self._recover_failures: dict[str, int] = {}
        self._unrecoverable: set[str] = set()
        self._tasks: list[asyncio.Task] = []

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        poll = self.config.app.kalshi.poll
        self._tasks = [
            asyncio.create_task(periodic(self.health["discovery"], lambda: poll.discovery_seconds, self.discover), name="kalshi-discovery"),
            asyncio.create_task(periodic(self.health["markets"], lambda: 5.0, self._refresh_due_events, initial_delay=3), name="kalshi-markets"),
            asyncio.create_task(periodic(self.health["books"], lambda: self.config.app.kalshi.poll.books_seconds, self.refresh_books, initial_delay=5), name="kalshi-books"),
            asyncio.create_task(periodic(self.health["settlements"], lambda: self.config.app.kalshi.poll.settlements_seconds, self.check_settlements, initial_delay=8), name="kalshi-settlements"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    # ------------------------------------------------------------------ discovery

    async def _load_series(self) -> None:
        cfg = self.config.app.kalshi
        wanted = [s for s in cfg.series_seeds if s not in self.series]
        if cfg.discover_series and not getattr(self, "_discovered", False):
            try:
                for item in await self.http.list_series("Crypto"):
                    ticker = item.get("ticker") or ""
                    if item.get("frequency") in _SHORT_FREQUENCIES and asset_of(item.get("title") or "") and ticker not in self.series:
                        if ticker not in wanted:
                            wanted.append(ticker)
                        self.series[ticker] = self._series_entry(item)
                self._discovered = True
            except Exception as exc:  # noqa: BLE001 - seeds still work without discovery
                log.warning("kalshi.series_discovery_failed", error=str(exc)[:160])
        for ticker in wanted:
            if ticker in self.series:
                continue
            try:
                self.series[ticker] = self._series_entry(await self.http.get_series(ticker))
            except Exception as exc:  # noqa: BLE001
                log.warning("kalshi.series_failed", series=ticker, error=str(exc)[:160])

    @staticmethod
    def _series_entry(item: dict[str, Any]) -> dict[str, Any]:
        title = item.get("title") or ""
        return {
            "ticker": item.get("ticker"),
            "title": title,
            "frequency": item.get("frequency") or "",
            "asset": asset_of(title) or asset_of(item.get("ticker") or ""),
            "fees": FeeSchedule.from_series(item),
            "fee_type": item.get("fee_type"),
            "fee_multiplier": item.get("fee_multiplier"),
        }

    async def discover(self) -> None:
        """Find the next expiries of every series and retire events that have closed."""
        await self._load_series()
        cfg = self.config.app.kalshi
        now = clock.now()
        horizon = now + cfg.max_event_horizon_hours * 3600

        for ticker, event in list(self.events.items()):
            if now >= event.close_ts:
                self.closed[ticker] = self.events.pop(ticker)
                self.bus.publish("ladder", {"event": ticker, "closed": True})

        for series_ticker, info in list(self.series.items()):
            asset = info.get("asset")
            if asset not in self.config.app.assets:
                continue
            try:
                page = await self.http.get("/events", params={"series_ticker": series_ticker, "status": "open", "limit": 50})
            except Exception as exc:  # noqa: BLE001
                log.warning("kalshi.events_failed", series=series_ticker, error=str(exc)[:160])
                continue
            candidates = []
            for item in page.get("events") or []:
                close_ts = clock.to_ts(item.get("strike_date"))
                if close_ts is None:
                    continue
                if now < close_ts <= horizon:
                    candidates.append((close_ts, item))
            candidates.sort(key=lambda pair: pair[0])
            for close_ts, item in candidates[: cfg.events_per_series]:
                ticker = item["event_ticker"]
                if ticker not in self.events and ticker not in self.closed:
                    self.events[ticker] = EventState(ticker, series_ticker, asset, close_ts, item.get("title") or "")
                    log.info("kalshi.event_tracked", event_ticker=ticker, closes=clock.iso(close_ts))
        # 15-minute events carry strike_date too, but be safe: refresh anything new right away.
        for event in self.events.values():
            if not event.markets:
                try:
                    await self.refresh_event(event)
                except Exception as exc:  # noqa: BLE001
                    log.warning("kalshi.event_refresh_failed", event_ticker=event.event_ticker, error=str(exc)[:160])

    # ------------------------------------------------------------------ strike lists

    async def _refresh_due_events(self) -> None:
        interval = self.config.app.kalshi.poll.markets_seconds
        now = clock.now()
        for event in list(self.events.values()):
            if now - event.refreshed_ts >= interval:
                await self.refresh_event(event)

    async def refresh_event(self, event: EventState) -> None:
        """Fetch every market of the event (one request) and re-select the tracked strikes."""
        info = self.series.get(event.series_ticker) or {}
        fees = info.get("fees") or FeeSchedule()
        raws = await self.http.list_markets(event_ticker=event.event_ticker)
        now = clock.now()
        for raw in raws:
            ticker = raw.get("ticker")
            if not ticker:
                continue
            existing = event.markets.get(ticker)
            if existing is None:
                state = parse_market(raw, event.series_ticker, event.asset, fees)
                if state is not None:
                    event.markets[ticker] = state
                    event.close_ts = state.close_ts
            else:
                update_listing(existing, raw, now)
        event.refreshed_ts = now
        self.select_tracked(event)
        self._persist(event)
        self.bus.publish("ladder", {"event": event.event_ticker})

    def select_tracked(self, event: EventState) -> None:
        """Track strikes within ±k·sigma of spot (plus anything we hold or have checkpoints for)."""
        cfg = self.config.app.kalshi
        spot = self.spot_price(event.asset)
        must_keep = self.interest()
        markets = list(event.markets.values())
        if spot is None or not markets:
            for m in markets:
                m.tracked = m.tracked or m.ticker in must_keep or m.kind == "updown"
            return
        tau = max(event.close_ts - clock.now(), 60.0)
        sigma = self.sigma_for(event.asset, tau)
        width = max(cfg.strike_window_sigmas * spot * sigma * math.sqrt(tau / clock.SECONDS_PER_YEAR), spot * 0.0015)

        def distance(m: MarketState) -> float:
            if m.kind == "updown":
                return 0.0
            lo = m.floor_strike if m.floor_strike is not None else -INF
            hi = m.cap_strike if m.cap_strike is not None else INF
            if lo <= spot <= hi and m.kind == "range":
                return 0.0
            edges = [x for x in (m.floor_strike, m.cap_strike) if x is not None]
            return min(abs(x - spot) for x in edges) if edges else INF

        ranked = sorted(markets, key=distance)
        chosen = {m.ticker for m in ranked[: cfg.max_strikes_per_event] if distance(m) <= width}
        chosen |= {m.ticker for m in ranked[: min(cfg.min_strikes_per_event, cfg.max_strikes_per_event)]}
        for m in markets:
            m.tracked = m.ticker in chosen or m.ticker in must_keep
            if not m.tracked:
                m.book = None

    def tracked_markets(self) -> list[MarketState]:
        return [m for e in self.events.values() for m in e.markets.values() if m.tracked]

    def find(self, ticker: str) -> MarketState | None:
        for pool in (self.events, self.closed):
            for event in pool.values():
                market = event.markets.get(ticker)
                if market is not None:
                    return market
        return None

    # ------------------------------------------------------------------ order books

    async def refresh_books(self) -> None:
        tickers = [m.ticker for m in self.tracked_markets() if m.is_open]
        if not tickers:
            return
        entries = await self.http.get_orderbooks(tickers)
        now = clock.now()
        by_ticker: dict[str, dict] = {}
        for i, entry in enumerate(entries):
            key = entry.get("ticker") or entry.get("market_ticker") or (tickers[i] if i < len(tickers) else None)
            if key:
                by_ticker[key] = entry
        for ticker in tickers:
            market = self.find(ticker)
            entry = by_ticker.get(ticker)
            if market is not None and entry is not None:
                market.book = OrderBook.from_api(entry, now)
        self.bus.publish("books", {"ts": now, "count": len(by_ticker)})

    # ------------------------------------------------------------------ settlement

    async def recover_orphans(self, limit: int = 40) -> int:
        """Re-attach markets we still care about but no longer track.

        After a restart, an event that expired while the app was down is not "open" any
        more, so discovery never sees it. Its positions and unscored checkpoints would
        wait for a settlement that is never fetched. Look those markets up directly.
        """
        missing = [t for t in sorted(self.interest()) if self.find(t) is None and t not in self._unrecoverable][:limit]
        recovered = 0
        for ticker in missing:
            try:
                raw = await self.http.get_market(ticker)
            except Exception as exc:  # noqa: BLE001
                self._recover_failures[ticker] = self._recover_failures.get(ticker, 0) + 1
                if self._recover_failures[ticker] >= 5:
                    self._unrecoverable.add(ticker)
                    log.warning("kalshi.orphan_unrecoverable", ticker=ticker, error=str(exc)[:120])
                continue
            event_ticker = raw.get("event_ticker") or ""
            series_ticker = event_ticker.split("-")[0]
            if series_ticker not in self.series:
                try:
                    self.series[series_ticker] = self._series_entry(await self.http.get_series(series_ticker))
                except Exception:  # noqa: BLE001
                    self.series[series_ticker] = {"ticker": series_ticker, "asset": asset_of(series_ticker), "fees": FeeSchedule()}
            info = self.series[series_ticker]
            asset = info.get("asset") or asset_of(raw.get("title") or "") or "BTC"
            market = parse_market(raw, series_ticker, asset, info.get("fees") or FeeSchedule())
            if market is None:
                self._unrecoverable.add(ticker)
                continue
            market.tracked = True
            pool = self.events if clock.now() < market.close_ts else self.closed
            event = self.events.get(event_ticker) or self.closed.get(event_ticker)
            if event is None:
                event = pool[event_ticker] = EventState(event_ticker, series_ticker, asset, market.close_ts, raw.get("title") or "")
            event.markets[market.ticker] = market
            event.settled = False
            recovered += 1
        if recovered:
            log.info("kalshi.orphans_recovered", count=recovered)
        return recovered

    async def check_settlements(self) -> None:
        """Ask Kalshi for results of expired events. Results usually land 1–3 minutes after close."""
        await self.recover_orphans()
        now = clock.now()
        for ticker, event in list(self.events.items()):
            if now >= event.close_ts:
                self.closed[ticker] = self.events.pop(ticker)
        for ticker, event in list(self.closed.items()):
            if event.settled or now < event.close_ts + 20:
                continue
            if now - event.close_ts > 14 * 86400:
                log.warning("kalshi.settlement_timeout", event_ticker=ticker)
                self._unrecoverable.update(event.markets)
                self.closed.pop(ticker, None)
                continue
            raws = await self.http.list_markets(event_ticker=ticker)
            results = []
            for raw in raws:
                market = event.markets.get(raw.get("ticker") or "")
                if market is None:
                    continue
                update_listing(market, raw, now)
                if market.result in ("yes", "no"):
                    results.append(market)
            relevant = [m for m in event.markets.values() if m.tracked or m.ticker in self.interest()]
            if results and all(m.result in ("yes", "no") for m in relevant):
                event.settled = True
                self._unrecoverable.update(m.ticker for m in results)  # settled: never look these up again
                self._persist(event)
                # Only the markets we priced, hold or logged checkpoints for are passed on (and
                # stored): an hourly event has ~190 strikes and nearly all of them are far from spot.
                wanted = {m.ticker for m in relevant}
                results = [m for m in results if m.ticker in wanted] or results[:1]
                for listener in self.settlement_listeners:
                    try:
                        outcome = listener(event, results)
                        if asyncio.iscoroutine(outcome):
                            await outcome
                    except Exception:  # noqa: BLE001
                        log.exception("kalshi.settlement_listener_failed", event_ticker=ticker)
                self.bus.publish("settlement", {"event": ticker, "markets": len(results)})
                self.closed.pop(ticker, None)

    # ------------------------------------------------------------------ persistence + status

    def _persist(self, event: EventState) -> None:
        if self.db is None:
            return
        try:
            with self.db.session() as s:
                for m in event.markets.values():
                    if not (m.tracked or m.result):
                        continue
                    s.merge(KalshiMarket(
                        ticker=m.ticker, series_ticker=m.series_ticker, event_ticker=m.event_ticker, asset=m.asset, kind=m.kind,
                        strike_type=m.strike_type, floor_strike=m.floor_strike, cap_strike=m.cap_strike, open_ts=m.open_ts,
                        close_ts=m.close_ts, title=m.title, subtitle=m.subtitle, rules_primary=m.rules_primary,
                        settlement_method=m.settlement, price_ranges=[[str(a), str(b), str(c)] for a, b, c in m.grid.ranges],
                        status=m.status, result=m.result, expiration_value=m.expiration_value, updated_ts=clock.now(),
                    ))
                s.commit()
        except Exception:  # noqa: BLE001
            log.exception("kalshi.persist_failed")

    def age(self) -> float | None:
        """Age of the freshest Kalshi quote data."""
        stamps = [m.quote_ts() for m in self.tracked_markets()]
        return clock.now() - max(stamps) if stamps else None

    def status(self) -> dict[str, Any]:
        return {
            "series": {k: {"asset": v.get("asset"), "title": v.get("title"), "frequency": v.get("frequency"),
                           "fee_type": v.get("fee_type"), "fee_multiplier": v.get("fee_multiplier")} for k, v in self.series.items()},
            "events": len(self.events),
            "tracked_markets": len(self.tracked_markets()),
            "awaiting_settlement": len(self.closed),
            "age": None if self.age() is None else round(self.age(), 1),
            "clock_skew": self.http.clock_skew,
            "last_error": self.http.last_error,
            "loops": {k: v.as_dict() for k, v in self.health.items()},
        }
