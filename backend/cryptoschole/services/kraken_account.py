"""Kraken paper account mirror.

Polls the paper engine every few seconds (which is also what makes resting paper limit
orders fill), caches balances / positions / equity for strategies and the UI, and turns
order results into ledger rows.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import structlog

from ..bus import EventBus
from ..db import Database, Fill
from ..execution.kraken_paper import KrakenFill, KrakenOrderResult
from ..settings import ConfigStore
from .loops import LoopHealth, periodic

log = structlog.get_logger(__name__)


class KrakenAccount:
    def __init__(self, config: ConfigStore, bus: EventBus, venue: Any, db: Database | None = None) -> None:
        self.config = config
        self.bus = bus
        self.venue = venue  # KrakenPaper or SimKraken
        self.db = db
        self.spot_status: dict[str, Any] = {}
        self.balances: dict[str, dict[str, float]] = {}
        self.open_orders: list[dict[str, Any]] = []
        self.futures_status: dict[str, Any] = {}
        self.positions: list[dict[str, Any]] = []
        self.instruments: dict[str, dict[str, float]] = {}
        self.error: str | None = None
        self.health = {"spot": LoopHealth("kraken_spot"), "futures": LoopHealth("kraken_futures")}
        self._known_spot_trades: set[str] | None = None
        self._tasks: list[asyncio.Task] = []

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self._tasks.append(asyncio.create_task(self._bootstrap(), name="kraken-bootstrap"))

    async def _bootstrap(self) -> None:
        attempt = 0
        while not self.venue.ready:
            try:
                await self.venue.ensure_ready()
                self.error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                attempt += 1
                self.error = f"{type(exc).__name__}: {exc}"[:240]
                log.warning("kraken.setup_failed", error=self.error, attempt=attempt)
                await asyncio.sleep(min(60, 3 * attempt))
        try:
            self.instruments = await self.venue.instruments()
        except Exception as exc:  # noqa: BLE001
            log.warning("kraken.instruments_failed", error=str(exc)[:160])
        interval = lambda: self.config.app.kraken.status_poll_seconds  # noqa: E731
        self._tasks.append(asyncio.create_task(periodic(self.health["spot"], interval, self.refresh_spot), name="kraken-spot"))
        self._tasks.append(asyncio.create_task(periodic(self.health["futures"], interval, self.refresh_futures), name="kraken-futures"))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    # ------------------------------------------------------------------ polling

    async def refresh_spot(self) -> None:
        status = await self.venue.spot_status()  # this call is what fills resting paper limits
        previous_trades = self.spot_status.get("total_trades")
        self.spot_status = status
        self.balances = await self.venue.spot_balances()
        if status.get("open_orders") or self.open_orders:
            self.open_orders = await self.venue.spot_orders()
        if self._known_spot_trades is None or status.get("total_trades") != previous_trades:
            await self._sync_spot_history()
        self.bus.publish("kraken", {"venue": "kraken_spot", "equity": status.get("current_value")})

    async def _sync_spot_history(self) -> None:
        """Ledger any spot trades we did not record at order time (i.e. resting limits that filled)."""
        trades = await self.venue.spot_history()
        ids = {str(t.get("id")) for t in trades}
        if self._known_spot_trades is None:
            self._known_spot_trades = ids
            return
        for trade in trades:
            trade_id = str(trade.get("id"))
            if trade_id in self._known_spot_trades:
                continue
            self._known_spot_trades.add(trade_id)
            fill = KrakenFill("kraken_spot", str(trade.get("pair")), str(trade.get("side")), float(trade.get("volume") or 0),
                              float(trade.get("price") or 0), float(trade.get("fee") or 0), order_id=str(trade.get("order_id") or ""),
                              trade_id=trade_id, raw=trade)
            self.record_fill(fill, strategy_id="", liquidity="maker")

    async def refresh_futures(self) -> None:
        self.futures_status = await self.venue.futures_status()
        self.positions = await self.venue.futures_positions() if self.futures_status.get("positions") or self.positions else []
        self.bus.publish("kraken", {"venue": "kraken_futures", "equity": self.futures_status.get("equity")})

    # ------------------------------------------------------------------ orders

    async def spot_order(self, pair: str, action: str, volume: float, *, strategy_id: str = "", decision_id: int | None = None,
                         order_type: str = "market", price: float | None = None) -> KrakenOrderResult:
        result = await self.venue.spot_order(pair, action, volume, order_type, price)
        for fill in result.fills:
            if self._known_spot_trades is not None and fill.trade_id:
                self._known_spot_trades.add(fill.trade_id)
            self.record_fill(fill, strategy_id=strategy_id, decision_id=decision_id)
        if result.fills or result.status == "placed":
            try:
                await self.refresh_spot()
            except Exception as exc:  # noqa: BLE001
                log.warning("kraken.refresh_failed", error=str(exc)[:120])
        return result

    async def futures_order(self, symbol: str, action: str, size: float, *, strategy_id: str = "", decision_id: int | None = None,
                            order_type: str = "market", price: float | None = None, reduce_only: bool = False) -> KrakenOrderResult:
        result = await self.venue.futures_order(symbol, action, size, order_type, price, reduce_only)
        for fill in result.fills:
            self.record_fill(fill, strategy_id=strategy_id, decision_id=decision_id)
        if result.fills:
            # update the cached position immediately so the next tick does not re-hedge
            self._apply_futures_fill(symbol, action, sum(f.qty for f in result.fills), result.fills[-1].price)
            try:
                await self.refresh_futures()
            except Exception as exc:  # noqa: BLE001
                log.warning("kraken.refresh_failed", error=str(exc)[:120])
        return result

    def _apply_futures_fill(self, symbol: str, action: str, size: float, price: float) -> None:
        signed = self.futures_position(symbol) + (size if action == "buy" else -size)
        self.positions = [p for p in self.positions if p.get("symbol") != symbol]
        if abs(signed) > 1e-9:
            self.positions.append({"symbol": symbol, "side": "long" if signed > 0 else "short", "size": abs(signed),
                                   "entry_price": price, "mark_price": price, "unrealized_pnl": 0.0})

    def record_fill(self, fill: KrakenFill, *, strategy_id: str = "", decision_id: int | None = None, liquidity: str = "taker") -> None:
        if self.db is not None:
            row = Fill(ts=fill.ts, venue=fill.venue, mode="sim" if self.venue.name == "simulator" else "paper", symbol=fill.symbol,
                       side=fill.action, action=fill.action, qty=Decimal(str(fill.qty)), price=Decimal(str(fill.price)),
                       fee=Decimal(str(round(fill.fee, 8))), liquidity=liquidity, strategy_id=strategy_id, decision_id=decision_id,
                       order_id=fill.order_id, raw=fill.raw)
            with self.db.session() as s:
                s.add(row)
                s.commit()
        self.bus.publish("fill", {"venue": fill.venue, "symbol": fill.symbol, "action": fill.action, "side": fill.action, "qty": fill.qty,
                                  "price": fill.price, "fee": fill.fee, "strategy_id": strategy_id, "ts": fill.ts})

    async def cancel_all(self) -> int:
        """Cancel every resting paper order on both paper engines."""
        count = 0
        for cancel in (self.venue.spot_cancel_all, self.venue.futures_cancel_all):
            try:
                count += await cancel()
            except Exception as exc:  # noqa: BLE001
                log.warning("kraken.cancel_failed", error=str(exc)[:160])
        self.open_orders = []
        return count

    async def reset(self, which: str) -> None:
        if which in ("spot", "all"):
            await self.venue.reset_spot()
            self._known_spot_trades = None
            await self.refresh_spot()
        if which in ("futures", "all"):
            await self.venue.reset_futures()
            self.positions = []
            await self.refresh_futures()

    # ------------------------------------------------------------------ queries

    def spot_balance(self, asset: str) -> float:
        return float((self.balances.get(asset) or {}).get("total") or 0.0)

    def spot_available(self, asset: str) -> float:
        return float((self.balances.get(asset) or {}).get("available") or 0.0)

    def futures_position(self, symbol: str) -> float:
        """Signed size: positive long, negative short."""
        for pos in self.positions:
            if pos.get("symbol") == symbol:
                size = float(pos.get("size") or 0)
                return size if pos.get("side") == "long" else -size
        return 0.0

    def min_size(self, symbol: str) -> float:
        return float((self.instruments.get(symbol) or {}).get("min_size") or 0.0001)

    def spot_equity(self) -> float | None:
        return self.spot_status.get("current_value")

    def futures_equity(self) -> float | None:
        return self.futures_status.get("equity")

    def age(self) -> float | None:
        ages = [h.age() for h in self.health.values() if h.age() is not None]
        return max(ages) if ages else None

    def status(self) -> dict[str, Any]:
        return {
            "engine": self.venue.name,
            "version": getattr(self.venue, "version", None),
            "ready": self.venue.ready,
            "error": self.error or next((h.last_error for h in self.health.values() if h.consecutive_errors), None),
            "age": None if self.age() is None else round(self.age(), 1),
            "spot": {**self.spot_status, "balances": self.balances, "open_orders": self.open_orders},
            "futures": {**self.futures_status, "positions": self.positions},
            "instruments": self.instruments,
        }
