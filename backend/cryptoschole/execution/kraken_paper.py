"""Kraken PAPER execution through the official kraken-cli (spot workspace + futures paper).

Every command goes through the guarded ``KrakenCLI`` wrapper. Spot commands run inside
our paper workspace; futures paper state is global, so those run with no workspace.
Resting paper limit orders only fill when a later paper command runs, which is why the
account poller calls ``paper status`` every few seconds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import structlog

from .. import clock
from ..clients.kraken_cli import KrakenCLI, KrakenCLIError
from ..safety import SafetyViolation

log = structlog.get_logger(__name__)


@dataclass
class KrakenFill:
    venue: str  # kraken_spot | kraken_futures
    symbol: str
    action: str  # buy | sell
    qty: float
    price: float
    fee: float
    ts: float = field(default_factory=lambda: clock.now())
    order_id: str = ""
    trade_id: str = ""
    realized_pnl: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class KrakenOrderResult:
    status: str  # filled | placed | rejected | error
    fills: list[KrakenFill] = field(default_factory=list)
    order_id: str = ""
    message: str = ""


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def fmt_qty(value: float, decimals: int = 8) -> str:
    """Plain decimal string (no exponent) for CLI arguments."""
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return text or "0"


class KrakenPaper:
    """The real kraken-cli paper engine."""

    name = "kraken-cli"

    def __init__(self, cli: KrakenCLI, *, spot_capital: float = 10000.0, futures_balance: float = 10000.0, leverage: float = 5.0) -> None:
        self.cli = cli
        self.spot_capital = spot_capital
        self.futures_balance = futures_balance
        self.leverage = leverage
        self.ready = False
        self.version: str | None = None
        self._instruments: dict[str, dict[str, float]] = {}

    # ------------------------------------------------------------------ setup

    async def ensure_ready(self) -> None:
        """Create the paper workspace and futures paper account if missing; verify both are paper."""
        self.version = await self.cli.run("--version")
        try:
            await self.cli.run("workspace", "create", self.cli.workspace, "--capital", fmt_qty(self.spot_capital, 2), "--mode", "paper")
        except KrakenCLIError as exc:
            if "already exists" not in exc.message:
                raise
        status = await self.cli.run("workspace", "status")
        if not isinstance(status, dict) or status.get("mode") != "paper":
            raise SafetyViolation(f"workspace {self.cli.workspace!r} is not a paper workspace: mode={status.get('mode') if isinstance(status, dict) else status!r}")
        try:
            await self.cli.run("futures", "paper", "init", "--balance", fmt_qty(self.futures_balance, 2))
        except KrakenCLIError as exc:
            if "already initialized" not in exc.message:
                raise
        futures = await self.cli.run("futures", "paper", "status")
        if not isinstance(futures, dict) or futures.get("mode") != "futures_paper":
            raise SafetyViolation("futures account is not the paper account")
        self.ready = True

    async def instruments(self) -> dict[str, dict[str, float]]:
        """Tick size and minimum order size per futures symbol, from the public instruments list."""
        if not self._instruments:
            data = await self.cli.run("futures", "instruments")
            for item in (data or {}).get("instruments") or []:
                symbol = item.get("symbol")
                if not symbol:
                    continue
                precision = item.get("contractValueTradePrecision")
                self._instruments[symbol] = {
                    "tick": _num(item.get("tickSize"), 1.0),
                    "min_size": 10.0 ** (-int(precision)) if precision is not None else 0.0001,
                    "contract_size": _num(item.get("contractSize"), 1.0),
                }
        return self._instruments

    # ------------------------------------------------------------------ spot

    async def spot_order(self, pair: str, action: str, volume: float, order_type: str = "market", price: float | None = None) -> KrakenOrderResult:
        if action not in ("buy", "sell"):
            return KrakenOrderResult("rejected", message=f"bad action {action}")
        args = ["paper", action, pair, fmt_qty(volume)]
        if order_type == "limit":
            if price is None:
                return KrakenOrderResult("rejected", message="limit order needs a price")
            args += ["--type", "limit", "--price", fmt_qty(price, 2)]
        try:
            reply = await self.cli.run(*args)
        except KrakenCLIError as exc:
            return KrakenOrderResult("rejected" if exc.category in ("validation", "api") else "error", message=exc.message)
        order_id = str(reply.get("order_id") or "")
        if reply.get("action") == "market_order_filled":
            fill = KrakenFill("kraken_spot", pair, action, _num(reply.get("volume")), _num(reply.get("price")), _num(reply.get("fee")),
                              order_id=order_id, trade_id=str(reply.get("trade_id") or ""), raw=reply)
            return KrakenOrderResult("filled", [fill], order_id)
        return KrakenOrderResult("placed", order_id=order_id, message=str(reply.get("action") or ""))

    async def spot_status(self) -> dict[str, Any]:
        return await self.cli.run("paper", "status")

    async def spot_balances(self) -> dict[str, dict[str, float]]:
        reply = await self.cli.run("paper", "balance")
        return {asset: {k: _num(v) for k, v in row.items()} for asset, row in (reply.get("balances") or {}).items()}

    async def spot_orders(self) -> list[dict[str, Any]]:
        return (await self.cli.run("paper", "orders")).get("open_orders") or []

    async def spot_history(self) -> list[dict[str, Any]]:
        return (await self.cli.run("paper", "history")).get("trades") or []

    async def spot_cancel_all(self) -> int:
        return int((await self.cli.run("paper", "cancel-all")).get("cancelled_count") or 0)

    async def reset_spot(self) -> None:
        await self.cli.run("workspace", "reset", "--yes")

    # ------------------------------------------------------------------ futures

    async def futures_order(self, symbol: str, action: str, size: float, order_type: str = "market", price: float | None = None,
                            reduce_only: bool = False) -> KrakenOrderResult:
        if action not in ("buy", "sell"):
            return KrakenOrderResult("rejected", message=f"bad action {action}")
        args = ["futures", "paper", action, symbol, fmt_qty(size), "--leverage", fmt_qty(self.leverage, 1), "--type", order_type]
        if price is not None:
            args += ["--price", fmt_qty(price, 2)]
        if reduce_only:
            args.append("--reduce-only")
        try:
            reply = await self.cli.run(*args)
        except KrakenCLIError as exc:
            return KrakenOrderResult("rejected" if exc.category in ("validation", "api") else "error", message=exc.message)
        order_id = str(reply.get("order_id") or "")
        fills = [
            KrakenFill("kraken_futures", symbol, action, _num(f.get("size")), _num(f.get("price")), _num(f.get("fee")), order_id=order_id,
                       trade_id=str(f.get("fill_id") or ""), realized_pnl=None if f.get("realized_pnl") is None else _num(f.get("realized_pnl")), raw=f)
            for f in reply.get("fills") or []
        ]
        status = "filled" if fills and reply.get("status") == "filled" else ("placed" if not fills else "filled")
        if reply.get("status") in ("cancelled", "rejected") and not fills:
            status = "rejected"
        return KrakenOrderResult(status, fills, order_id, str(reply.get("message") or ""))

    async def futures_status(self) -> dict[str, Any]:
        return await self.cli.run("futures", "paper", "status")

    async def futures_positions(self) -> list[dict[str, Any]]:
        return (await self.cli.run("futures", "paper", "positions")).get("positions") or []

    async def futures_fills(self) -> list[dict[str, Any]]:
        return (await self.cli.run("futures", "paper", "fills")).get("fills") or []

    async def futures_cancel_all(self) -> int:
        return int((await self.cli.run("futures", "paper", "cancel-all")).get("cancelled_count") or 0)

    async def reset_futures(self) -> None:
        await self.cli.run("futures", "paper", "reset", "--balance", fmt_qty(self.futures_balance, 2))
