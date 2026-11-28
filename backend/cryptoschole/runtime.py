"""Runtime: owns every long-lived service and wires them together.

    feeds → spot / vol → Kalshi data → pricing → engine (strategies → risk → adapters) → ledger → API
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import structlog

from . import __version__, clock
from .bus import EventBus
from .clients.kalshi_auth import KalshiSigner
from .clients.kalshi_http import DEMO_BASE, PROD_BASE, KalshiHTTP
from .clients.kalshi_ws import KalshiOrderbookStream
from .clients.kraken_cli import KrakenCLI
from .clients.public_data import PublicData
from .db import Database
from .engine.engine import Engine
from .engine.portfolio import Portfolio
from .engine.risk import RiskManager
from .evaluation.checkpoints import CheckpointRecorder
from .evaluation.settlement import SettlementProcessor
from .execution.kalshi_demo import KalshiDemoAdapter
from .execution.kalshi_shadow import KalshiShadowAdapter
from .execution.kraken_paper import KrakenPaper
from .execution.orderbook import OrderBook
from .execution.sim_kraken import SimKraken
from .safety import assert_no_kraken_credentials
from .services.kalshi_data import KalshiData
from .services.kraken_account import KrakenAccount
from .services.news import NewsService
from .services.pricing import PricingService
from .services.spot import SpotService
from .services.vol import VolService
from .settings import ConfigStore, EnvSettings

log = structlog.get_logger(__name__)


class Runtime:
    def __init__(self, env: EnvSettings) -> None:
        assert_no_kraken_credentials(os.environ)
        self.env = env
        self.offline = env.cryptoschole_offline
        self.config = ConfigStore(env.cryptoschole_config_dir)
        self.bus = EventBus()
        self.started_at = clock.now()
        self.db = Database(None if self.offline and str(env.cryptoschole_data_dir) == ":memory:" else env.cryptoschole_data_dir / "cryptoschole.db")

        self.data = PublicData()
        self.kalshi_http = KalshiHTTP(PROD_BASE)  # production: GET only, never signed
        self.kalshi_demo_http: KalshiHTTP | None = None
        self.demo_error: str | None = None
        signer: KalshiSigner | None = None
        if env.kalshi_demo_configured():
            try:
                signer = KalshiSigner(env.kalshi_demo_api_key_id.get_secret_value(), env.kalshi_demo_pem())  # type: ignore[union-attr]
                self.kalshi_demo_http = KalshiHTTP(DEMO_BASE, signer=signer)
            except Exception as exc:  # noqa: BLE001 - a bad key must not stop the app
                self.demo_error = f"Kalshi demo key could not be loaded: {type(exc).__name__}"
                log.warning("kalshi_demo.key_invalid", error=type(exc).__name__)

        self.spot = SpotService(self.config, self.bus, self.data, self.db)
        self.vol = VolService(self.config, self.bus, self.data, self.spot, self.db)
        self.kalshi = KalshiData(self.config, self.bus, self.kalshi_http, self.spot.price, lambda a, t: self.vol.sigma(a, t).sigma, self.db)
        self.pricing = PricingService(self.config, self.spot, self.vol)
        self.risk = RiskManager(self.config, self.db)
        self.portfolio = Portfolio(self.db, self.config.app.kalshi.bankroll_usd)
        self.kalshi_adapter = self._make_kalshi_adapter()

        cfg = self.config.app.kraken
        cli = KrakenCLI(env.cryptoschole_kraken_bin, workspace=cfg.workspace, timeout=cfg.command_timeout_seconds)
        if cli.available() and not self.offline:
            venue: Any = KrakenPaper(cli, spot_capital=cfg.spot_capital_usd, futures_balance=cfg.futures_balance_usd, leverage=cfg.futures_leverage)
        else:
            # No kraken-cli on this machine (native Windows): same interface, built-in simulator.
            venue = SimKraken(self.spot.last_price, spot_capital=cfg.spot_capital_usd, futures_balance=cfg.futures_balance_usd, leverage=cfg.futures_leverage)
        self.kraken = KrakenAccount(self.config, self.bus, venue, self.db)

        self.checkpoints = CheckpointRecorder(self.config, self.db, self.kalshi, self.pricing)
        self.settlement = SettlementProcessor(self.db, self.bus, self.portfolio, self.checkpoints, self.risk, self.spot)
        self.kalshi.settlement_listeners.append(self.settlement.on_event_settled)
        self.kalshi.interest = lambda: self.portfolio.open_tickers() | self.checkpoints.open_tickers() | self.kalshi_adapter.resting_tickers()
        self.engine = Engine(config=self.config, bus=self.bus, db=self.db, spot=self.spot, vol=self.vol, kalshi=self.kalshi, pricing=self.pricing,
                             portfolio=self.portfolio, risk=self.risk, kalshi_adapter=self.kalshi_adapter, kraken=self.kraken,
                             checkpoints=self.checkpoints)
        self.news = NewsService(self.config, self.bus, self.data, self.db, env)
        self._health_task: asyncio.Task | None = None
        self._demo_stream_task: asyncio.Task | None = None
        self.demo_stream: KalshiOrderbookStream | None = None
        self._demo_signer = signer if self.kalshi_demo_http is not None else None

    def _make_kalshi_adapter(self) -> Any:
        """Shadow by default. Demo only when the config asks for it AND a demo key is present."""
        if self.config.app.kalshi.mode == "demo" and self.kalshi_demo_http is not None:
            return KalshiDemoAdapter(self.db, self.portfolio, self.kalshi, self.kalshi_demo_http)
        return KalshiShadowAdapter(self.db, self.portfolio, self.kalshi, max_book_age=self.config.risk.stale_data_seconds)

    def apply_kalshi_mode(self) -> str:
        """Re-pick the Kalshi adapter after a settings change. Returns the mode now in effect."""
        adapter = self._make_kalshi_adapter()
        if adapter.mode != self.kalshi_adapter.mode:
            self.kalshi_adapter = adapter
            self.engine.kalshi_adapter = adapter
            self.portfolio.mode = adapter.mode
            log.info("kalshi.mode_changed", mode=adapter.mode)
        self._sync_demo_stream()
        return self.kalshi_adapter.mode

    def _sync_demo_stream(self) -> None:
        """In demo mode, follow the DEMO exchange's books for markets we hold (WebSocket, gap-checked)."""
        wanted = self.kalshi_adapter.mode == "demo" and self._demo_signer is not None and self.kalshi_demo_http is not None and not self.offline
        if wanted and self._demo_stream_task is None:
            demo_http = self.kalshi_demo_http

            async def rest_snapshot(tickers: list[str]) -> dict[str, OrderBook]:
                entries = await demo_http.get_orderbooks(tickers)  # type: ignore[union-attr]
                return {e["ticker"]: OrderBook.from_api(e) for e in entries if e.get("ticker")}

            self.demo_stream = KalshiOrderbookStream(self._demo_signer, lambda: sorted(self.portfolio.open_tickers() | self.kalshi_adapter.resting_tickers()),
                                                     rest_snapshot=rest_snapshot)
            self._demo_stream_task = asyncio.create_task(self.demo_stream.run(), name="kalshi-demo-ws")
        elif not wanted and self._demo_stream_task is not None:
            self._demo_stream_task.cancel()
            self._demo_stream_task, self.demo_stream = None, None

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self.env.cryptoschole_data_dir.mkdir(parents=True, exist_ok=True)
        if not self.offline:
            await self.spot.start()
            await self.vol.start()
            await self.kalshi.start()
            await self.kraken.start()
            await self.news.start()
            await self.engine.start()
            self._sync_demo_stream()
        else:
            await self.kraken.venue.ensure_ready()
            self.engine.load_strategies()
        self._health_task = asyncio.create_task(self._health_loop(), name="health")
        log.info("runtime.started", kalshi_mode=self.kalshi_adapter.mode, kraken_engine=self.kraken.venue.name, offline=self.offline)

    async def stop(self) -> None:
        """Graceful shutdown: stop the loops, then flush the ledger."""
        for task in (self._health_task, self._demo_stream_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        for service in (self.engine, self.news, self.kraken, self.kalshi, self.vol, self.spot):
            try:
                await service.stop()
            except Exception:  # noqa: BLE001
                log.exception("runtime.stop_failed", service=type(service).__name__)
        self.engine.flush()
        for client in (self.data, self.kalshi_http, self.kalshi_demo_http):
            if client is not None:
                await client.aclose()
        try:
            self.db.checkpoint_wal()
        finally:
            self.db.dispose()
        log.info("runtime.stopped")

    async def _health_loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            self.bus.publish("health", self.health())

    # ------------------------------------------------------------------ health

    def venues(self) -> dict[str, dict[str, Any]]:
        """Green / amber / red per data source, with the age of its last update."""

        def level(age: float | None, warn: float, bad: float) -> str:
            if age is None:
                return "red"
            return "green" if age <= warn else "amber" if age <= bad else "red"

        stale = self.config.risk.stale_data_seconds
        spot_ages = [a for a in (self.spot.age(asset) for asset in self.config.app.assets) if a is not None]
        spot_age = max(spot_ages) if spot_ages else None
        kalshi_age = self.kalshi.age()
        kraken_age = self.kraken.age()
        dvol_ages = [clock.now() - ts for _, ts in self.vol.dvol.values()]
        dvol_age = max(dvol_ages) if dvol_ages else None
        news_age = self.news.age()
        return {
            "spot": {"label": "Spot prices", "status": level(spot_age, stale / 3, stale), "age": spot_age,
                     "detail": f"{min((self.spot.status()[a]['fresh_venues'] for a in self.config.app.assets), default=0)} venues fresh"},
            "kalshi": {"label": "Kalshi", "status": level(kalshi_age, 10, 30), "age": kalshi_age,
                       "detail": self.kalshi.http.last_error or f"{len(self.kalshi.tracked_markets())} markets · {self.kalshi_adapter.mode} mode"},
            "kraken": {"label": "Kraken paper", "status": "red" if not self.kraken.venue.ready else level(kraken_age, 15, 45), "age": kraken_age,
                       "detail": self.kraken.error or self.kraken.venue.name},
            "vol": {"label": "Deribit DVOL", "status": level(dvol_age, 90, 600), "age": dvol_age, "detail": self.vol.health.last_error or "implied vol index"},
            "news": {"label": "News", "status": "amber" if not self.config.news.enabled else level(news_age, 600, 1800), "age": news_age,
                     "detail": "disabled" if not self.config.news.enabled else f"{self.news.ok_feeds()} feeds ok"},
        }

    def health(self) -> dict[str, Any]:
        venues = {} if self.offline else self.venues()
        return {
            "status": "ok",
            "version": __version__,
            "paper_only": True,
            "uptime_seconds": round(clock.now() - self.started_at, 1),
            "config_errors": self.config.errors,
            "engine": self.engine.summary(),
            "venues": {k: {**v, "age": None if v["age"] is None else round(v["age"], 1)} for k, v in venues.items()},
            "ts": clock.now(),
        }
