"""Kalshi DEMO execution (optional): real orders on Kalshi's demo exchange, mock funds.

Only constructed when a demo API key is configured. Uses the V2 order endpoints
(``/portfolio/events/orders``); the legacy ``/portfolio/orders`` writes are gone (410).
The HTTP client refuses to send any of this to a production host.

    buy YES  → side "bid" at the YES price
    buy NO   → side "ask" (sell YES) at 1 − NO price
"""

from __future__ import annotations

import uuid
from decimal import ROUND_DOWN, Decimal
from typing import Any

import structlog

from .. import clock
from ..clients.kalshi_http import KalshiHTTP, KalshiHTTPError
from ..db import Database, Fill
from ..engine.portfolio import Portfolio
from ..engine.strategies.base import OrderIntent
from ..safety import LiveTradingForbidden
from ..services.kalshi_data import KalshiData
from .kalshi_shadow import ExecResult

log = structlog.get_logger(__name__)

ONE = Decimal(1)
HUNDREDTH = Decimal("0.01")


def build_order(intent: OrderIntent, limit: Decimal, client_order_id: str | None = None) -> dict[str, Any]:
    """V2 create-order body for an intent. ``limit`` is the price of the side being bought/sold."""
    buying_yes = (intent.side == "yes") == (intent.action == "buy")
    yes_price = limit if intent.side == "yes" else ONE - limit
    return {
        "ticker": intent.symbol,
        "client_order_id": client_order_id or str(uuid.uuid4()),
        "side": "bid" if buying_yes else "ask",
        "count": f"{intent.qty.quantize(HUNDREDTH, rounding=ROUND_DOWN):.2f}",
        "price": f"{yes_price:.4f}",
        "time_in_force": "good_till_canceled" if intent.post_only else "immediate_or_cancel",
        "self_trade_prevention_type": "taker_at_cross",
        "post_only": bool(intent.post_only),
    }


class KalshiDemoAdapter:
    mode = "demo"

    def __init__(self, db: Database, portfolio: Portfolio, kalshi: KalshiData, http: KalshiHTTP) -> None:
        if not http.is_demo:
            raise LiveTradingForbidden("KalshiDemoAdapter requires the demo client")
        self.db = db
        self.portfolio = portfolio
        self.kalshi = kalshi
        self.http = http
        self.open_orders: dict[str, str] = {}  # order_id -> ticker

    async def balance(self) -> dict[str, Any] | None:
        try:
            return await self.http.get("/portfolio/balance", auth=True)
        except KalshiHTTPError as exc:
            log.warning("kalshi_demo.balance_failed", error=str(exc)[:160])
            return None

    async def execute(self, intent: OrderIntent, decision_id: int | None = None) -> ExecResult:
        market = self.kalshi.find(intent.symbol)
        if market is None or not market.is_open:
            return ExecResult("rejected", message="market is not open")
        limit = intent.limit_price
        if limit is None:
            _, ask = market.best(intent.side)
            bid, _ = market.best(intent.side)
            limit = ask if intent.action == "buy" else bid
        if limit is None:
            return ExecResult("unfilled", message="no price to send")
        limit = market.grid.round(limit, "down" if intent.action == "buy" else "up")
        body = build_order(intent, limit)
        try:
            reply = await self.http.request("POST", "/portfolio/events/orders", json=body, auth=True)
        except KalshiHTTPError as exc:
            hint = " (the demo exchange lists different markets than production)" if exc.status == 404 else ""
            return ExecResult("rejected", message=f"demo exchange refused the order: {exc.code} {exc.message}{hint}"[:300])
        order_id = str(reply.get("order_id") or "")
        filled = Decimal(str(reply.get("fill_count") or "0"))
        remaining = Decimal(str(reply.get("remaining_count") or "0"))
        if remaining > 0 and order_id:
            self.open_orders[order_id] = intent.symbol
        if filled <= 0:
            return ExecResult("placed" if remaining > 0 else "unfilled", order_id=order_id, message="no immediate fill on the demo book")
        avg_yes = Decimal(str(reply.get("average_fill_price") or body["price"]))
        price = avg_yes if intent.side == "yes" else ONE - avg_yes
        fee = (Decimal(str(reply.get("average_fee_paid") or "0")) * filled).quantize(HUNDREDTH)
        fill = Fill(ts=clock.now(), venue="kalshi", mode=self.mode, symbol=intent.symbol, side=intent.side, action=intent.action,
                    qty=filled, price=price, fee=fee, liquidity="taker", strategy_id=intent.strategy_id, decision_id=decision_id,
                    order_id=order_id, raw={"request": body, "response": reply})
        with self.db.session() as s:
            s.add(fill)
            s.commit()
            s.refresh(fill)
        self.portfolio.apply_fill(fill, market=market, edge=intent.edge, p_model=intent.p_model)
        return ExecResult("filled" if remaining <= 0 else "partial", [fill], order_id=order_id)

    async def poll_resting(self) -> list[Fill]:
        return []

    def resting_tickers(self) -> set[str]:
        return set(self.open_orders.values())

    async def cancel_all(self) -> int:
        """Cancel everything resting on the DEMO exchange."""
        count = len(self.open_orders)
        try:
            await self.http.request("DELETE", "/portfolio/events/orders", auth=True)
            self.open_orders.clear()
        except KalshiHTTPError as exc:
            log.warning("kalshi_demo.cancel_all_failed", error=str(exc)[:160])
            for order_id, ticker in list(self.open_orders.items()):
                try:
                    await self.http.request("DELETE", f"/portfolio/events/orders/{order_id}", params={"market_ticker": ticker}, auth=True)
                    self.open_orders.pop(order_id, None)
                except KalshiHTTPError:
                    pass
        return count
