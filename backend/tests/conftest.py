"""Shared fixtures. No test touches the network: transports are mocked or services are stubbed."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cryptoschole import clock
from cryptoschole.bus import EventBus
from cryptoschole.db import Database
from cryptoschole.pricing.vol import VolBlend
from cryptoschole.settings import ConfigStore

T0 = 1_800_000_000.0  # a fixed "now" for deterministic tests

_SECRET_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "KALSHI_DEMO_API_KEY_ID", "KALSHI_DEMO_PRIVATE_KEY", "KALSHI_DEMO_PRIVATE_KEY_PATH")


@pytest.fixture(autouse=True)
def _isolate_from_real_credentials(monkeypatch):
    """Tests never see (or use) credentials that happen to be set on the developer's machine."""
    for name in _SECRET_ENV:
        monkeypatch.delenv(name, raising=False)


class FakeClock:
    def __init__(self, start: float = T0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> float:
        self.t += seconds
        return self.t


@pytest.fixture
def fake_clock(monkeypatch) -> FakeClock:
    fc = FakeClock()
    monkeypatch.setattr(clock, "now", fc)
    return fc


@pytest.fixture
def config(tmp_path: Path) -> ConfigStore:
    return ConfigStore(tmp_path / "config")  # empty dir → pure defaults


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def db() -> Database:
    return Database(None)


class StubSpot:
    """Spot service stand-in with settable prices and window means."""

    def __init__(self, prices: dict[str, float] | None = None) -> None:
        self.prices = prices or {"BTC": 59000.0, "ETH": 1650.0}
        self.ages: dict[str, float] = {}
        self.means: dict[tuple[str, float, float], tuple[float | None, int]] = {}
        self.default_mean: tuple[float | None, int] = (None, 0)

    def price(self, asset: str) -> float | None:
        return self.prices.get(asset)

    def last_price(self, asset: str) -> float | None:
        return self.prices.get(asset)

    def age(self, asset: str) -> float | None:
        return self.ages.get(asset, 0.5) if asset in self.prices else None

    def window_mean(self, asset: str, start: float, end: float) -> tuple[float | None, int]:
        return self.means.get((asset, start, end), self.default_mean)


class StubVol:
    def __init__(self, sigma: float = 0.6) -> None:
        self.value = sigma
        self.ages: dict[str, float] = {}

    def sigma(self, asset: str, tau_seconds: float) -> VolBlend:
        return VolBlend(self.value, "manual", self.value, self.value, 0.5, {"ewma_1m": self.value})

    def age(self, asset: str) -> float | None:
        return self.ages.get(asset, 1.0)


@pytest.fixture
def stub_spot() -> StubSpot:
    return StubSpot()


@pytest.fixture
def stub_vol() -> StubVol:
    return StubVol()


def kalshi_market(
    ticker: str = "KXBTCD-26NOV2808-T58999.99",
    *,
    event: str = "KXBTCD-26NOV2808",
    strike_type: str = "greater",
    floor: float | None = 58999.99,
    cap: float | None = None,
    close_time: str = "2027-01-15T08:00:00Z",
    open_time: str = "2027-01-15T07:00:00Z",
    yes_bid: str = "0.4000",
    yes_ask: str = "0.4100",
    status: str = "active",
    result: str = "",
    expiration_value: str = "",
    rules: str | None = None,
    price_ranges: list[dict[str, str]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """A Kalshi market object shaped like the real API response (Nov 2026)."""
    return {
        "ticker": ticker,
        "event_ticker": event,
        "market_type": "binary",
        "strike_type": strike_type,
        "floor_strike": floor,
        "cap_strike": cap,
        "open_time": open_time,
        "close_time": close_time,
        "expected_expiration_time": close_time,
        "title": "Bitcoin price on Jan 15, 2027?",
        "yes_sub_title": "$59,000 or above",
        "rules_primary": rules
        or "If the simple average of the sixty seconds of CF Benchmarks' Bitcoin Real-Time Index (BRTI) before 3 AM EST is above 58999.99 at 3 AM EST on Jan 15, 2027, then the market resolves to Yes.",
        "rules_secondary": "At the last minute before expiration, 60 RTI prices are collected. The official and final value is the average of these prices.",
        "price_level_structure": "linear_cent",
        "price_ranges": price_ranges or [{"start": "0.0000", "end": "1.0000", "step": "0.0100"}],
        "status": status,
        "result": result,
        "expiration_value": expiration_value,
        "yes_bid_dollars": yes_bid,
        "yes_ask_dollars": yes_ask,
        "yes_bid_size_fp": "853.23",
        "yes_ask_size_fp": "265.61",
        "last_price_dollars": "0.4000",
        "volume_fp": "86236.05",
        "open_interest_fp": "1200.00",
        **extra,
    }


# --------------------------------------------------------------------------- a small trading world


class World:
    """Engine wired to stubs: one BTC hourly event with strikes around spot, books we control."""

    def __init__(self, config, bus, db, fake_clock) -> None:
        import httpx

        from cryptoschole.clients.kalshi_http import PROD_BASE, KalshiHTTP
        from cryptoschole.engine.engine import Engine
        from cryptoschole.engine.portfolio import Portfolio
        from cryptoschole.engine.risk import RiskManager
        from cryptoschole.evaluation.checkpoints import CheckpointRecorder
        from cryptoschole.evaluation.settlement import SettlementProcessor
        from cryptoschole.execution.kalshi_shadow import KalshiShadowAdapter
        from cryptoschole.execution.sim_kraken import SimKraken
        from cryptoschole.services.kalshi_data import EventState, KalshiData
        from cryptoschole.services.kraken_account import KrakenAccount
        from cryptoschole.services.pricing import PricingService

        self.config, self.bus, self.db, self.clock = config, bus, db, fake_clock
        config.app.engine.autostart = True
        self.spot = StubSpot()
        self.vol = StubVol()
        self.trades: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/markets/trades"):
                return httpx.Response(200, json={"trades": self.trades, "cursor": ""})
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "stub"}})

        self.http = KalshiHTTP(PROD_BASE, transport=httpx.MockTransport(handler), max_retries=0)
        self.kalshi = KalshiData(config, bus, self.http, self.spot.price, lambda a, t: self.vol.sigma(a, t).sigma, db)
        self.pricing = PricingService(config, self.spot, self.vol)
        self.risk = RiskManager(config, db)
        self.portfolio = Portfolio(db, config.app.kalshi.bankroll_usd)
        self.adapter = KalshiShadowAdapter(db, self.portfolio, self.kalshi)
        self.sim = SimKraken(self.spot.last_price)
        self.kraken = KrakenAccount(config, bus, self.sim, db)
        self.checkpoints = CheckpointRecorder(config, db, self.kalshi, self.pricing)
        self.settlement = SettlementProcessor(db, bus, self.portfolio, self.checkpoints, self.risk, self.spot)
        self.kalshi.settlement_listeners.append(self.settlement.on_event_settled)
        self.kalshi.interest = lambda: self.portfolio.open_tickers() | self.checkpoints.open_tickers()
        self.engine = Engine(config=config, bus=bus, db=db, spot=self.spot, vol=self.vol, kalshi=self.kalshi, pricing=self.pricing,
                             portfolio=self.portfolio, risk=self.risk, kalshi_adapter=self.adapter, kraken=self.kraken,
                             checkpoints=self.checkpoints)
        self.close_ts = fake_clock() + 1800
        self.event = EventState("KXBTCD-E", "KXBTCD", "BTC", self.close_ts, "BTC price?")
        self.kalshi.events["KXBTCD-E"] = self.event

    def add_market(self, strike: float, yes_bid: str, yes_ask: str, *, size: str = "500.00", ticker: str | None = None, **kw):
        """Add an above-strike market with a one-level book on each side at the given quotes."""
        from decimal import Decimal

        from cryptoschole.execution.orderbook import OrderBook
        from cryptoschole.pricing.fees import FeeSchedule
        from cryptoschole.services.kalshi_data import parse_market

        ticker = ticker or f"KXBTCD-E-T{strike:.2f}"
        raw = kalshi_market(ticker, event="KXBTCD-E", floor=strike, yes_bid=yes_bid, yes_ask=yes_ask,
                            close_time=clock.iso(self.close_ts), open_time=clock.iso(self.close_ts - 3600), **kw)
        market = parse_market(raw, "KXBTCD", "BTC", FeeSchedule())
        market.tracked = True
        no_bid = Decimal(1) - Decimal(yes_ask)
        market.book = OrderBook.from_api({"yes_dollars": [[yes_bid, size]], "no_dollars": [[str(no_bid), size]]})
        self.event.markets[ticker] = market
        return market

    async def ready_kraken(self) -> None:
        await self.sim.ensure_ready()
        self.kraken.instruments = await self.sim.instruments()
        await self.kraken.refresh_spot()
        await self.kraken.refresh_futures()

    def decisions(self, **filters):
        from sqlmodel import select

        from cryptoschole.db import Decision

        with self.db.session() as s:
            rows = list(s.exec(select(Decision).order_by(Decision.id)).all())
        return [r for r in rows if all(getattr(r, k) == v for k, v in filters.items())]


@pytest.fixture
def world(config, bus, db, fake_clock) -> World:
    return World(config, bus, db, fake_clock)
