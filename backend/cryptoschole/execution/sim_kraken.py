"""In-process Kraken simulator with the same interface as ``KrakenPaper``.

Used by the backtester, and as the fallback on machines without kraken-cli (native
Windows development). Same default fees as kraken-cli paper: 0.26% spot, 0.05% futures.
Market orders fill at the supplied price; resting limits fill when the price crosses.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .. import clock
from .kraken_paper import KrakenFill, KrakenOrderResult

_SPOT_BASE = {"BTCUSD": "BTC", "XBTUSD": "BTC", "ETHUSD": "ETH"}
_FUT_BASE = {"PF_XBTUSD": "BTC", "PF_ETHUSD": "ETH"}


class SimKraken:
    name = "simulator"

    def __init__(self, price: Callable[[str], float | None], *, spot_capital: float = 10000.0, futures_balance: float = 10000.0,
                 spot_fee_rate: float = 0.0026, futures_fee_rate: float = 0.0005, leverage: float = 5.0) -> None:
        self.price = price  # asset -> price
        self.spot_capital = spot_capital
        self.futures_balance = futures_balance
        self.spot_fee_rate = spot_fee_rate
        self.futures_fee_rate = futures_fee_rate
        self.leverage = leverage
        self.ready = False
        self.version = "built-in"
        self._seq = 0
        self.reset_state()

    def reset_state(self) -> None:
        self.balances: dict[str, float] = {"USD": self.spot_capital}
        self.spot_trades: list[dict[str, Any]] = []
        self.spot_open: list[dict[str, Any]] = []
        self.collateral = self.futures_balance
        self.fut_positions: dict[str, dict[str, float]] = {}  # symbol -> {size (signed), entry}
        self.fut_fills: list[dict[str, Any]] = []

    def _id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:05d}"

    async def ensure_ready(self) -> None:
        self.ready = True

    async def instruments(self) -> dict[str, dict[str, float]]:
        return {"PF_XBTUSD": {"tick": 1.0, "min_size": 0.0001, "contract_size": 1.0},
                "PF_ETHUSD": {"tick": 0.1, "min_size": 0.001, "contract_size": 1.0}}

    # ------------------------------------------------------------------ spot

    def _spot_fill(self, pair: str, action: str, volume: float, price: float, order_id: str) -> KrakenOrderResult:
        base = _SPOT_BASE.get(pair.upper().replace("/", ""))
        if base is None:
            return KrakenOrderResult("rejected", message="EQuery:Unknown asset pair")
        cost = volume * price
        fee = cost * self.spot_fee_rate
        if action == "buy":
            if self.balances.get("USD", 0.0) < cost + fee - 1e-9:
                return KrakenOrderResult("rejected", message=f"Insufficient USD balance. Available: {self.balances.get('USD', 0):.2f}, Required: {cost + fee:.2f}")
            self.balances["USD"] -= cost + fee
            self.balances[base] = self.balances.get(base, 0.0) + volume
        else:
            if self.balances.get(base, 0.0) < volume - 1e-12:
                return KrakenOrderResult("rejected", message=f"Insufficient {base} balance. Available: {self.balances.get(base, 0):.8f}")
            self.balances[base] -= volume
            self.balances["USD"] = self.balances.get("USD", 0.0) + cost - fee
        trade_id = self._id("SIM")
        trade = {"id": trade_id, "order_id": order_id, "status": "filled", "pair": pair, "side": action, "volume": volume,
                 "price": price, "fee": fee, "cost": cost, "time": clock.iso(clock.now())}
        self.spot_trades.append(trade)
        return KrakenOrderResult("filled", [KrakenFill("kraken_spot", pair, action, volume, price, fee, order_id=order_id, trade_id=trade_id, raw=trade)], order_id)

    async def spot_order(self, pair: str, action: str, volume: float, order_type: str = "market", price: float | None = None) -> KrakenOrderResult:
        base = _SPOT_BASE.get(pair.upper().replace("/", ""))
        if base is None or action not in ("buy", "sell") or volume <= 0:
            return KrakenOrderResult("rejected", message="bad order")
        order_id = self._id("SIM")
        if order_type == "limit":
            if price is None:
                return KrakenOrderResult("rejected", message="limit order needs a price")
            self.spot_open.append({"id": order_id, "pair": pair, "side": action, "type": "limit", "volume": volume, "price": price,
                                   "created_at": clock.iso(clock.now())})
            return KrakenOrderResult("placed", order_id=order_id, message="limit_order_placed")
        market = self.price(base)
        if market is None:
            return KrakenOrderResult("error", message="no price available")
        return self._spot_fill(pair, action, volume, market, order_id)

    def _check_resting(self) -> list[KrakenFill]:
        fills = []
        for order in list(self.spot_open):
            base = _SPOT_BASE.get(order["pair"].upper().replace("/", ""))
            market = self.price(base) if base else None
            if market is None:
                continue
            crossed = market <= order["price"] if order["side"] == "buy" else market >= order["price"]
            if crossed:
                result = self._spot_fill(order["pair"], order["side"], order["volume"], order["price"], order["id"])
                self.spot_open.remove(order)
                fills.extend(result.fills)
        return fills

    def _spot_value(self) -> float:
        total = self.balances.get("USD", 0.0)
        for asset, amount in self.balances.items():
            if asset != "USD" and amount:
                total += amount * (self.price(asset) or 0.0)
        return total

    async def spot_status(self) -> dict[str, Any]:
        self._check_resting()
        value = self._spot_value()
        return {"starting_balance": self.spot_capital, "starting_currency": "USD", "current_value": value,
                "unrealized_pnl": value - self.spot_capital, "unrealized_pnl_pct": (value / self.spot_capital - 1) * 100,
                "fee_rate": self.spot_fee_rate, "total_trades": len(self.spot_trades), "open_orders": len(self.spot_open), "mode": "paper"}

    async def spot_balances(self) -> dict[str, dict[str, float]]:
        return {a: {"total": v, "reserved": 0.0, "available": v} for a, v in self.balances.items() if abs(v) > 1e-12 or a == "USD"}

    async def spot_orders(self) -> list[dict[str, Any]]:
        self._check_resting()
        return list(self.spot_open)

    async def spot_history(self) -> list[dict[str, Any]]:
        return list(self.spot_trades)

    async def spot_cancel_all(self) -> int:
        count = len(self.spot_open)
        self.spot_open.clear()
        return count

    async def reset_spot(self) -> None:
        self.balances = {"USD": self.spot_capital}
        self.spot_trades.clear()
        self.spot_open.clear()

    # ------------------------------------------------------------------ futures

    async def futures_order(self, symbol: str, action: str, size: float, order_type: str = "market", price: float | None = None,
                            reduce_only: bool = False) -> KrakenOrderResult:
        base = _FUT_BASE.get(symbol)
        if base is None or action not in ("buy", "sell") or size <= 0:
            return KrakenOrderResult("rejected", message="bad order")
        market = self.price(base)
        if market is None:
            return KrakenOrderResult("error", message="no price available")
        signed = size if action == "buy" else -size
        pos = self.fut_positions.get(symbol, {"size": 0.0, "entry": 0.0})
        if reduce_only and (pos["size"] == 0 or (pos["size"] > 0) == (signed > 0)):
            return KrakenOrderResult("rejected", message="reduce-only order would increase the position")
        fee = size * market * self.futures_fee_rate
        realized = 0.0
        new_size = pos["size"] + signed
        if pos["size"] != 0 and (pos["size"] > 0) != (signed > 0):  # closing (part of) the position
            closed = min(abs(signed), abs(pos["size"]))
            realized = closed * (market - pos["entry"]) * (1 if pos["size"] > 0 else -1)
            entry = pos["entry"] if abs(new_size) > 1e-12 and (new_size > 0) == (pos["size"] > 0) else market
        else:
            entry = (pos["entry"] * abs(pos["size"]) + market * size) / (abs(pos["size"]) + size)
        self.collateral += realized - fee
        if abs(new_size) < 1e-12:
            self.fut_positions.pop(symbol, None)
        else:
            self.fut_positions[symbol] = {"size": new_size, "entry": entry}
        order_id, fill_id = self._id("SIMF"), self._id("SIMF")
        row = {"id": fill_id, "order_id": order_id, "symbol": symbol, "side": "long" if action == "buy" else "short", "size": size,
               "price": market, "fee": fee, "realized_pnl": realized or None, "fill_type": "market", "filled_at": clock.iso(clock.now())}
        self.fut_fills.append(row)
        fill = KrakenFill("kraken_futures", symbol, action, size, market, fee, order_id=order_id, trade_id=fill_id, realized_pnl=realized or None, raw=row)
        return KrakenOrderResult("filled", [fill], order_id)

    def _unrealized(self) -> float:
        total = 0.0
        for symbol, pos in self.fut_positions.items():
            market = self.price(_FUT_BASE[symbol])
            if market is not None:
                total += pos["size"] * (market - pos["entry"])
        return total

    async def futures_status(self) -> dict[str, Any]:
        unrealized = self._unrealized()
        equity = self.collateral + unrealized
        return {"starting_collateral": self.futures_balance, "collateral": self.collateral, "equity": equity, "unrealized_pnl": unrealized,
                "pnl": equity - self.futures_balance, "currency": "USD", "total_fills": len(self.fut_fills), "open_orders": 0,
                "positions": len(self.fut_positions), "mode": "futures_paper"}

    async def futures_positions(self) -> list[dict[str, Any]]:
        out = []
        for symbol, pos in self.fut_positions.items():
            market = self.price(_FUT_BASE[symbol]) or pos["entry"]
            out.append({"symbol": symbol, "side": "long" if pos["size"] > 0 else "short", "size": abs(pos["size"]), "entry_price": pos["entry"],
                        "mark_price": market, "unrealized_pnl": pos["size"] * (market - pos["entry"]), "leverage": self.leverage})
        return out

    async def futures_fills(self) -> list[dict[str, Any]]:
        return list(self.fut_fills)

    async def futures_cancel_all(self) -> int:
        return 0

    async def reset_futures(self) -> None:
        self.collateral = self.futures_balance
        self.fut_positions.clear()
        self.fut_fills.clear()
