"""Kalshi SHADOW execution: would-be trades filled against the real production order book.

Nothing is sent anywhere. Fills are simulated honestly:

* Taker orders walk the actual ask (or bid) levels captured at decision time and
  consume them, so two orders cannot use the same resting liquidity.
* Maker orders rest in our own table and fill only when a later public trade prints
  THROUGH their price (strictly better for the taker than our limit). That is the
  pessimistic queue assumption: we were last in line at our price level.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from typing import Any

import structlog
from sqlmodel import select

from .. import clock
from ..db import Database, Fill, RestingOrder
from ..engine.portfolio import Portfolio
from ..engine.strategies.base import OrderIntent
from ..services.kalshi_data import KalshiData, MarketState
from .orderbook import filled_qty, vwap

log = structlog.get_logger(__name__)

HUNDREDTH = Decimal("0.01")
MICRO = Decimal("0.000001")
ZERO = Decimal(0)


@dataclass
class ExecResult:
    status: str  # filled | partial | unfilled | placed | rejected | error
    fills: list[Fill] = field(default_factory=list)
    message: str = ""
    order_id: str = ""

    @property
    def filled(self) -> Decimal:
        return sum((f.qty for f in self.fills), ZERO)


class KalshiShadowAdapter:
    mode = "shadow"

    def __init__(self, db: Database, portfolio: Portfolio, kalshi: KalshiData, max_book_age: float = 15.0) -> None:
        self.db = db
        self.portfolio = portfolio
        self.kalshi = kalshi
        self.max_book_age = max_book_age

    # ------------------------------------------------------------------ orders

    async def execute(self, intent: OrderIntent, decision_id: int | None = None) -> ExecResult:
        market = self.kalshi.find(intent.symbol)
        if market is None:
            return ExecResult("rejected", message=f"unknown market {intent.symbol}")
        if not market.is_open:
            return ExecResult("rejected", message="market is closed")
        if intent.side not in ("yes", "no") or intent.action not in ("buy", "sell"):
            return ExecResult("rejected", message=f"unsupported order {intent.action} {intent.side}")
        qty = intent.qty.quantize(HUNDREDTH, rounding=ROUND_DOWN)
        if qty <= 0:
            return ExecResult("rejected", message="quantity rounds to zero")
        if intent.post_only:
            return self._rest(intent, market, qty, decision_id)
        return self._take(intent, market, qty, decision_id)

    def _take(self, intent: OrderIntent, market: MarketState, qty: Decimal, decision_id: int | None) -> ExecResult:
        book = market.book
        if book is None or clock.now() - book.ts > self.max_book_age:
            return ExecResult("unfilled", message="no fresh order book to fill against")
        if intent.action == "buy":
            levels = book.walk_buy(intent.side, qty, intent.limit_price)
        else:
            held = sum((p.qty for p in self.portfolio.positions(strategy_id=intent.strategy_id) if p.symbol == intent.symbol and p.side == intent.side), ZERO)
            qty = min(qty, held)
            if qty <= 0:
                return ExecResult("rejected", message="nothing to sell")
            levels = book.walk_sell(intent.side, qty, intent.limit_price)
        if not levels:
            return ExecResult("unfilled", message="no liquidity at or better than the limit price")

        total = filled_qty(levels)
        price = vwap(levels).quantize(MICRO)
        fee = market.fees.order_fee([(lv.price, lv.qty) for lv in levels])
        book.consume(intent.side, intent.action, levels)
        fill = self._record(intent, market, total, price, fee, "taker", decision_id,
                            raw={"levels": [[str(lv.price), str(lv.qty)] for lv in levels], "requested": str(qty)})
        return ExecResult("filled" if total >= qty else "partial", [fill])

    def _rest(self, intent: OrderIntent, market: MarketState, qty: Decimal, decision_id: int | None) -> ExecResult:
        if intent.action != "buy" or intent.limit_price is None:
            return ExecResult("rejected", message="maker orders must be limit buys")
        price = market.grid.round(intent.limit_price, "down")
        _, ask = market.best(intent.side)
        if ask is not None and price >= ask:
            return ExecResult("rejected", message=f"post-only order at {price} would cross the ask {ask}")
        if price <= 0:
            return ExecResult("rejected", message="limit price rounds to zero")
        order = RestingOrder(
            ts=clock.now(), symbol=intent.symbol, side=intent.side, action="buy", qty=qty, price=price, strategy_id=intent.strategy_id,
            decision_id=decision_id, mode=self.mode,
            expires_ts=min(market.close_ts, clock.now() + intent.ttl_seconds) if intent.ttl_seconds else market.close_ts,
            meta={"seen_trades": [], "edge": intent.edge, "p_model": intent.p_model},
        )
        with self.db.session() as s:
            s.add(order)
            s.commit()
            s.refresh(order)
        return ExecResult("placed", order_id=f"SHADOW-{order.id}", message=f"resting {qty} @ ${float(price):.3f}")

    def _record(self, intent_or_order: Any, market: MarketState, qty: Decimal, price: Decimal, fee: Decimal, liquidity: str,
                decision_id: int | None, raw: dict[str, Any]) -> Fill:
        fill = Fill(
            ts=clock.now(), venue="kalshi", mode=self.mode, symbol=market.ticker, side=intent_or_order.side,
            action=intent_or_order.action, qty=qty, price=price, fee=fee, liquidity=liquidity,
            strategy_id=intent_or_order.strategy_id, decision_id=decision_id, raw=raw,
        )
        with self.db.session() as s:
            s.add(fill)
            s.commit()
            s.refresh(fill)
        edge = getattr(intent_or_order, "edge", None)
        p_model = getattr(intent_or_order, "p_model", None)
        if isinstance(intent_or_order, RestingOrder):
            edge, p_model = (intent_or_order.meta or {}).get("edge"), (intent_or_order.meta or {}).get("p_model")
        self.portfolio.apply_fill(fill, market=market, edge=edge, p_model=p_model)
        return fill

    # ------------------------------------------------------------------ maker fills

    def resting(self) -> list[RestingOrder]:
        with self.db.session() as s:
            return list(s.exec(select(RestingOrder).where(RestingOrder.status == "resting", RestingOrder.mode == self.mode)).all())

    def resting_tickers(self) -> set[str]:
        return {o.symbol for o in self.resting()}

    async def poll_resting(self) -> list[Fill]:
        """Check public trade prints against resting orders. Returns new fills."""
        orders = self.resting()
        if not orders:
            return []
        now = clock.now()
        fills: list[Fill] = []
        trades_cache: dict[str, list[dict[str, Any]]] = {}
        for order in orders:
            market = self.kalshi.find(order.symbol)
            if market is None or now >= (order.expires_ts or market.close_ts) or not market.is_open:
                self._close_order(order, "expired")
                continue
            if order.symbol not in trades_cache:
                oldest = min(o.ts for o in orders if o.symbol == order.symbol)
                try:
                    trades_cache[order.symbol] = await self.kalshi.http.get_trades(order.symbol, min_ts=int(oldest))
                except Exception as exc:  # noqa: BLE001
                    log.warning("shadow.trades_failed", ticker=order.symbol, error=str(exc)[:120])
                    trades_cache[order.symbol] = []
            fill = self.match_trades(order, market, trades_cache[order.symbol])
            if fill is not None:
                fills.append(fill)
        return fills

    def match_trades(self, order: RestingOrder, market: MarketState, trades: list[dict[str, Any]]) -> Fill | None:
        """Fill ``order`` from trades that printed strictly through its price after it was placed."""
        meta = dict(order.meta or {})
        seen = set(meta.get("seen_trades") or [])
        key = "yes_price_dollars" if order.side == "yes" else "no_price_dollars"
        remaining = order.qty
        taken = ZERO
        for trade in sorted(trades, key=lambda t: t.get("created_time") or ""):
            trade_id = trade.get("trade_id")
            created = clock.to_ts(trade.get("created_time")) or 0.0
            if not trade_id or trade_id in seen or created <= order.ts:
                continue
            seen.add(trade_id)
            try:
                price, count = Decimal(str(trade[key])), Decimal(str(trade["count_fp"]))
            except (KeyError, ArithmeticError):
                continue
            # Strictly through: someone sold our side BELOW our bid, so every bid at our
            # price (including ours, last in the queue) must have been filled first.
            if price < order.price and remaining > 0:
                take = min(remaining, count)
                taken += take
                remaining -= take
        meta["seen_trades"] = sorted(seen)[-500:]
        fill = None
        with self.db.session() as s:
            row = s.get(RestingOrder, order.id)
            if row is None:
                return None
            row.meta = meta
            if taken > 0:
                row.qty = remaining
                if remaining <= 0:
                    row.status = "filled"
            s.add(row)
            s.commit()
        if taken > 0:
            fee = market.fees.order_fee([(order.price, taken)], maker=True)
            fill = self._record(order, market, taken, order.price, fee, "maker", order.decision_id,
                                raw={"resting_order": order.id, "rule": "trade printed through the limit price"})
        return fill

    def _close_order(self, order: RestingOrder, status: str) -> None:
        with self.db.session() as s:
            row = s.get(RestingOrder, order.id)
            if row is not None and row.status == "resting":
                row.status = status
                s.add(row)
                s.commit()

    async def cancel_all(self) -> int:
        orders = self.resting()
        for order in orders:
            self._close_order(order, "cancelled")
        return len(orders)
