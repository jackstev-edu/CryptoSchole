"""Kalshi delta hedge: offset the Kalshi book's exposure to the coin with Kraken futures paper.

Each binary has a delta (dollars of value per $1 move in the coin). Summed over the open
Kalshi positions, that is a position in the coin we did not ask for. This strategy holds
the opposite amount of PF_XBTUSD / PF_ETHUSD so the combined book is roughly delta-neutral.

A binary's delta grows without limit as expiry approaches (a $25 near-the-money position
is about $4k of coin at 50 minutes, $9k at 10 minutes, $23k at 2 minutes), so the hedge is
gated: a position is only hedged while it has more than ``ignore_last_seconds`` to run AND
its delta would move by less than ``max_gamma_usd_per_pct`` dollars on a 1% move in the
coin. Positions outside the gate are left unhedged, and any hedge held for them is unwound.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any, ClassVar, Literal

from pydantic import Field

from .base import KRAKEN_FUTURES, Context, FillEvent, OrderIntent, Strategy, StrategyParams


class DeltaHedgeParams(StrategyParams):
    assets: list[Literal["BTC", "ETH"]] = Field(["BTC", "ETH"], description="Which underlyings to hedge.")
    hedge_ratio: float = Field(1.0, ge=0.0, le=2.0, description="1.0 = fully hedge the Kalshi delta; 0.5 = hedge half.")
    band_usd: float = Field(250.0, ge=0.0, description="Hysteresis: only rebalance when the hedge is off by more than this many dollars of notional.")
    ignore_last_seconds: float = Field(1800.0, ge=0.0, description="Only hedge contracts with more than this long to expiry (default 30 minutes). Closer in, the delta spikes and reverses too fast to hedge.")
    max_gamma_usd_per_pct: float | None = Field(
        2500.0, gt=0.0, description="Leave out positions whose delta would change by more than this many dollars if the coin moved 1%. "
        "The default equals one $250 band per 0.1% move: beyond that the hedge would trade on every wiggle. Empty = no gamma gate.")
    max_notional_usd: float = Field(5000.0, gt=0.0, description="Never hold more futures notional than this per coin.")
    min_rebalance_seconds: float = Field(20.0, ge=0.0, description="Minimum time between hedge orders per coin (stops churn).")


def round_to_step(value: float, step: float) -> float:
    """Round toward zero to a multiple of ``step``."""
    if step <= 0:
        return value
    return math.copysign(math.floor(abs(value) / step + 1e-9) * step, value)


class DeltaHedgeStrategy(Strategy):
    type: ClassVar[str] = "kalshi_delta_hedge"
    label: ClassVar[str] = "Kalshi delta hedge (Kraken futures)"
    description: ClassVar[str] = (
        "Sums the delta of every open Kalshi position and holds the opposite amount of perpetual futures "
        "on Kraken's futures paper engine, with a hysteresis band so it does not churn. Only positions with more than "
        "30 minutes to run and a modest gamma are hedged. Worth knowing: a short-dated binary has a large delta, so "
        "hedging a $25 position can take thousands of dollars of futures and the fees can exceed the trade's edge.")
    venue: ClassVar[str] = KRAKEN_FUTURES
    Params: ClassVar[type[StrategyParams]] = DeltaHedgeParams
    presets: ClassVar[dict[str, dict[str, Any]]] = {
        "Full hedge": {},
        "Half hedge": {"hedge_ratio": 0.5},
        "Tight band": {"band_usd": 50, "min_rebalance_seconds": 10},
        "Ungated (hedge to the last 5 minutes)": {"ignore_last_seconds": 300, "max_gamma_usd_per_pct": None},
        "BTC only": {"assets": ["BTC"]},
    }

    def __init__(self, strategy_id: str, name: str, params: StrategyParams) -> None:
        super().__init__(strategy_id, name, params)
        self.p: DeltaHedgeParams = params  # type: ignore[assignment]
        self.view: dict[str, dict[str, Any]] = {}
        self.last_order_ts: dict[str, float] = {}
        self.pending: dict[str, float] = {}

    def _target(self, ctx: Context, asset: str, spot: float) -> tuple[float, float, str, float]:
        symbol = ctx.futures_symbol(asset)
        step = ctx.futures_min_size(symbol)
        net = ctx.kalshi_delta(asset, self.p.ignore_last_seconds, self.p.max_gamma_usd_per_pct)
        cap = self.p.max_notional_usd / spot
        target = round_to_step(max(-cap, min(cap, -net * self.p.hedge_ratio)), step)
        return net, target, symbol, step

    def on_tick(self, ctx: Context) -> list[OrderIntent]:
        return self._rebalance(ctx, flatten=False)

    def on_stop(self, ctx: Context) -> list[OrderIntent]:
        self.pending.clear()
        self.last_order_ts.clear()
        return self._rebalance(ctx, flatten=True)

    def _rebalance(self, ctx: Context, *, flatten: bool) -> list[OrderIntent]:
        intents: list[OrderIntent] = []
        now = ctx.now()
        for asset in self.p.assets:
            spot = ctx.spot(asset)
            if spot is None:
                continue
            net, target, symbol, step = self._target(ctx, asset, spot)
            if flatten:
                target = 0.0
            current = ctx.futures_position(symbol)
            diff = round_to_step(target - current, step)
            threshold = max(self.p.band_usd / spot, step) if not flatten else step
            self.view[asset] = {"symbol": symbol, "kalshi_delta": net, "target": target, "current": current, "diff": diff,
                                "band": threshold, "spot": spot, "notional": abs(current) * spot, "ts": now}
            if abs(diff) < threshold - 1e-12 or abs(diff) < step:
                continue
            if now - self.last_order_ts.get(asset, 0.0) < self.p.min_rebalance_seconds or now - self.pending.get(asset, 0.0) < 20:
                continue
            action = "buy" if diff > 0 else "sell"
            reducing = abs(target) < abs(current) and target * current >= 0
            self.pending[asset] = now
            decimals = max(0, round(-math.log10(step))) if step < 1 else 0
            qty = Decimal(f"{abs(diff):.{decimals}f}")
            tail = (f"Kalshi {asset} delta {net:+.4f}, hedge target {target:+.4f}, holding {current:+.4f} "
                    f"(off by ${abs(diff) * spot:,.0f} > band ${threshold * spot:,.0f})")
            intents.append(OrderIntent(
                strategy_id=self.id, venue=KRAKEN_FUTURES, symbol=symbol, action=action, qty=qty, order_type="market",
                reduce_only=reducing or flatten, why=f"{action.capitalize()} {qty} {symbol}: {tail}", asset=asset, ref_price=spot,
                snapshot={"S": spot, "kalshi_delta": net, "hedge_ratio": self.p.hedge_ratio, "target": target, "current": current,
                          "diff": diff, "band": threshold, "min_size": step, "max_notional_usd": self.p.max_notional_usd},
                ages={"spot": ctx.spot_age(asset)}, meta={"why_tail": tail},
            ))
        return intents

    def on_fill(self, ctx: Context, fill: FillEvent) -> list[OrderIntent]:
        asset = fill.meta.get("asset") or next((a for a in self.p.assets if ctx.futures_symbol(a) == fill.symbol), "")
        self.last_order_ts[asset] = fill.ts
        self.pending.pop(asset, None)
        return []

    def state(self) -> dict[str, Any]:
        return {"view": self.view, "last_order_ts": self.last_order_ts}
