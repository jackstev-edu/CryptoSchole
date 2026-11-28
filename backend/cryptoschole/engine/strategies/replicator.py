"""Synthetic option replicator: the Black–Scholes hedging argument, run live on Kraken spot paper.

Pick a virtual option (a call, or a protective put on Q BTC — the same delta by put–call
parity). The engine holds Q·N(d1) of the coin and rebalances whenever the held amount
drifts outside a band around that target. If Black–Scholes holds and hedging were
continuous and free, the replicating portfolio (cash + coin) would track the option's
value exactly. Live, it does not, and the gap is the lesson:

    hedging error  ≈  −Σ ½ Γ S² (σ_realized² − σ_implied²) dt  −  transaction costs
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any, ClassVar, Literal

from pydantic import Field

from ...clock import SECONDS_PER_YEAR
from ...pricing import bs
from .base import KRAKEN_SPOT, Context, FillEvent, OrderIntent, Strategy, StrategyParams


class ReplicatorParams(StrategyParams):
    asset: Literal["BTC", "ETH"] = Field("BTC", description="Underlying coin.")
    option_type: Literal["call", "protective_put"] = Field(
        "call", description="call = a call on Q coins. protective_put = Q coins plus a put (same delta as the call, by put–call parity).")
    quantity: float = Field(0.05, gt=0, description="Q: how many coins the virtual option is written on.")
    strike: float | None = Field(None, gt=0, description="Strike price. Leave empty to use at-the-money at start.")
    strike_offset_pct: float = Field(0.0, ge=-50, le=50, description="If no strike is given: this many percent above (+) or below (−) spot.")
    expiry_hours: float = Field(24.0, gt=0, le=24 * 60, description="Time to expiry of the virtual option when it starts.")
    sigma_source: Literal["dvol", "blend", "manual"] = Field("dvol", description="Implied vol used to price and hedge: Deribit DVOL, the engine's blend, or a fixed number.")
    manual_sigma: float = Field(0.55, gt=0, le=5, description="Annualized vol when sigma_source is manual.")
    r: float = Field(0.0, ge=-0.1, le=0.5, description="Risk-free rate.")
    band_type: Literal["fixed", "whalley_wilmott"] = Field("fixed", description="Rebalance band: a fixed coin threshold, or the Whalley–Wilmott cost-aware band.")
    band: float = Field(0.002, gt=0, description="Fixed band: rebalance when held and target differ by more than this many coins.")
    risk_aversion: float = Field(1.0, gt=0, description="Whalley–Wilmott risk aversion λ (per dollar). Smaller = wider band = fewer, cheaper trades.")
    min_trade_usd: float = Field(10.0, ge=1, description="Never send an order smaller than this.")
    min_rebalance_seconds: float = Field(10.0, ge=0)
    roll_on_expiry: bool = Field(False, description="Start a fresh option when this one expires.")


class ReplicatorStrategy(Strategy):
    type: ClassVar[str] = "replicator"
    label: ClassVar[str] = "Synthetic option replicator (delta hedging)"
    description: ClassVar[str] = (
        "Replicates a virtual option by holding Q·N(d1) of the coin on Kraken spot paper and rebalancing. "
        "Shows hedging error, gamma P&L attribution and the Black–Scholes PDE terms live.")
    venue: ClassVar[str] = KRAKEN_SPOT
    Params: ClassVar[type[StrategyParams]] = ReplicatorParams
    presets: ClassVar[dict[str, dict[str, Any]]] = {
        "24 h ATM call on 0.05 BTC": {},
        "4 h ATM call (fast gamma)": {"expiry_hours": 4, "band": 0.001},
        "Protective put, 5% out of the money": {"option_type": "protective_put", "strike_offset_pct": -5, "expiry_hours": 72},
        "Whalley–Wilmott band": {"band_type": "whalley_wilmott"},
        "ETH call": {"asset": "ETH", "quantity": 1.0, "band": 0.05},
    }

    def __init__(self, strategy_id: str, name: str, params: StrategyParams) -> None:
        super().__init__(strategy_id, name, params)
        self.p: ReplicatorParams = params  # type: ignore[assignment]
        self.s: dict[str, Any] = {}
        self._pending_since = 0.0

    # ------------------------------------------------------------------ helpers

    def _sigma(self, ctx: Context, tau_s: float) -> float:
        p = self.p
        if p.sigma_source == "manual":
            return p.manual_sigma
        if p.sigma_source == "dvol":
            implied = ctx.implied_vol(p.asset)
            if implied:
                return implied
        return ctx.sigma(p.asset, tau_s).sigma

    def _begin(self, ctx: Context, spot: float) -> None:
        p = self.p
        step = 100.0 if p.asset == "BTC" else 5.0
        strike = p.strike or round(spot * (1 + p.strike_offset_pct / 100.0) / step) * step
        now = ctx.now()
        tau = p.expiry_hours * 3600.0
        sigma = self._sigma(ctx, tau)
        premium = p.quantity * bs.price(spot, strike, sigma, tau / SECONDS_PER_YEAR, p.r, "call")
        self.s = {
            "started_ts": now, "expiry_ts": now + tau, "strike": strike, "spot_at_start": spot, "sigma_at_start": sigma,
            "premium": premium, "cash": premium, "held": 0.0, "fees": 0.0, "trades": 0, "gamma_pnl": 0.0, "theta_pnl": 0.0,
            "realized_var": 0.0, "implied_var": 0.0, "elapsed_years": 0.0, "last_spot": None, "last_ts": None, "last_gamma": 0.0, "last_theta": 0.0,
            "last_sigma": sigma, "last_rebalance_ts": 0.0, "done": False, "payoff": None,
        }

    def _bond(self, tau_years: float) -> float:
        """Extra cash leg for the protective put: Q·K·e^{-rτ} (put–call parity)."""
        if self.p.option_type != "protective_put":
            return 0.0
        return self.p.quantity * self.s["strike"] * math.exp(-self.p.r * max(tau_years, 0.0))

    # ------------------------------------------------------------------ hooks

    def on_tick(self, ctx: Context) -> list[OrderIntent]:
        p = self.p
        spot = ctx.spot(p.asset)
        if spot is None:
            return []
        if not self.s:
            self._begin(ctx, spot)
        s = self.s
        now = ctx.now()
        if s["done"]:
            if p.roll_on_expiry and abs(s["held"]) * spot < p.min_trade_usd:
                self._begin(ctx, spot)
                s = self.s
            else:
                return self._flatten(ctx, spot, "option expired") if abs(s["held"]) * spot >= p.min_trade_usd else []

        tau_s = s["expiry_ts"] - now
        tau = tau_s / SECONDS_PER_YEAR
        sigma = self._sigma(ctx, max(tau_s, 1.0))

        # ---- P&L attribution over the step just finished (uses last step's Greeks) ----
        if s["last_spot"] and s["last_ts"] and now > s["last_ts"]:
            dt = (now - s["last_ts"]) / SECONDS_PER_YEAR
            ret = spot / s["last_spot"] - 1.0
            s["gamma_pnl"] += 0.5 * s["last_gamma"] * s["last_spot"] ** 2 * (ret * ret - s["last_sigma"] ** 2 * dt)
            s["theta_pnl"] += s["last_theta"] * dt
            s["realized_var"] += ret * ret
            s["implied_var"] += s["last_sigma"] ** 2 * dt
            s["elapsed_years"] = s.get("elapsed_years", 0.0) + dt

        if tau_s <= 0:
            s["done"] = True
            s["payoff"] = p.quantity * max(spot - s["strike"], 0.0)
            s.update(last_spot=spot, last_ts=now, last_gamma=0.0, last_theta=0.0, option_value=s["payoff"], target=0.0,
                     replica_value=s["cash"] + s["held"] * spot, tau_s=0.0, sigma=sigma)
            s["hedge_error"] = s["replica_value"] - s["option_value"]
            return self._flatten(ctx, spot, "option expired")

        g = bs.greeks(spot, s["strike"], sigma, tau, p.r, "call")
        terms = bs.pde_terms(spot, s["strike"], sigma, tau, p.r, "call")
        q = p.quantity
        target = q * g.delta
        if p.band_type == "whalley_wilmott":
            # the band is for the whole position, so it uses the position's gamma (Q·Γ)
            band = bs.whalley_wilmott_band(spot, q * g.gamma, ctx.spot_fee_rate(), p.risk_aversion, tau, p.r)
        else:
            band = p.band
        bond = self._bond(tau)
        option_value = q * g.price + bond
        replica_value = s["cash"] + s["held"] * spot + bond
        s.update(
            last_spot=spot, last_ts=now, last_gamma=q * g.gamma, last_theta=q * g.theta, last_sigma=sigma, sigma=sigma, tau_s=tau_s,
            target=target, band=band, option_value=option_value, replica_value=replica_value, hedge_error=replica_value - option_value,
            delta=g.delta, gamma=g.gamma, vega=g.vega, theta=g.theta, spot=spot,
            pde={"theta": q * terms.theta, "carry": q * terms.carry, "gamma_term": q * terms.gamma_term, "discount": q * terms.discount,
                 "residual": q * terms.residual},
        )

        diff = target - s["held"]
        if abs(diff) <= band or abs(diff) * spot < p.min_trade_usd:
            return []
        if now - s["last_rebalance_ts"] < p.min_rebalance_seconds or now - self._pending_since < 20:
            return []
        action = "buy" if diff > 0 else "sell"
        qty = Decimal(str(round(abs(diff), 8)))
        self._pending_since = now
        tail = (f"target Δ·Q = {target:.5f}, held {s['held']:.5f}, drift {abs(diff):.5f} > band {band:.5f} "
                f"(S ${spot:,.0f}, K ${s['strike']:,.0f}, σ {sigma:.2f})")
        return [OrderIntent(
            strategy_id=self.id, venue=KRAKEN_SPOT, symbol=ctx.kraken_pair(p.asset), action=action, qty=qty, order_type="market",
            reduce_only=action == "sell", why=f"{action.capitalize()} {qty} {p.asset}: {tail}", asset=p.asset, ref_price=spot,
            snapshot={"S": spot, "K": s["strike"], "sigma": sigma, "sigma_source": p.sigma_source, "tau_s": tau_s, "r": p.r, "Q": q,
                      "d1_delta": g.delta, "gamma": g.gamma, "target": target, "held": s["held"], "band": band, "band_type": p.band_type,
                      "option_value": option_value, "replica_value": replica_value, "hedge_error": s["hedge_error"]},
            ages={"spot": ctx.spot_age(p.asset)}, meta={"why_tail": tail},
        )]

    def _flatten(self, ctx: Context, spot: float, reason: str) -> list[OrderIntent]:
        held = self.s.get("held", 0.0)
        now = ctx.now()
        if held * spot < self.p.min_trade_usd or now - self._pending_since < 20:
            return []
        self._pending_since = now
        qty = Decimal(str(round(held, 8)))
        return [OrderIntent(
            strategy_id=self.id, venue=KRAKEN_SPOT, symbol=ctx.kraken_pair(self.p.asset), action="sell", qty=qty, order_type="market",
            reduce_only=True, why=f"Sell {qty} {self.p.asset}: {reason}, closing the hedge", asset=self.p.asset, ref_price=spot,
            snapshot={"S": spot, "held": held, "reason": reason}, ages={"spot": ctx.spot_age(self.p.asset)}, meta={"why_tail": f"{reason}, closing the hedge"},
        )]

    def on_fill(self, ctx: Context, fill: FillEvent) -> list[OrderIntent]:
        if not self.s:
            return []
        qty, price, fee = float(fill.qty), float(fill.price), float(fill.fee)
        sign = 1.0 if fill.action == "buy" else -1.0
        self.s["held"] += sign * qty
        self.s["cash"] -= sign * qty * price + fee
        self.s["fees"] += fee
        self.s["trades"] += 1
        self.s["last_rebalance_ts"] = fill.ts
        self._pending_since = 0.0
        if abs(self.s["held"]) < 1e-9:
            self.s["held"] = 0.0
        if self.s.get("done") and self.s.get("payoff") is not None:
            # the option has expired: closing the hedge is part of the replication's cost
            self.s["replica_value"] = self.s["cash"] + self.s["held"] * (self.s.get("last_spot") or price)
            self.s["hedge_error"] = self.s["replica_value"] - self.s["payoff"]
        return []

    def on_stop(self, ctx: Context) -> list[OrderIntent]:
        spot = ctx.spot(self.p.asset)
        if not self.s or spot is None:
            return []
        self._pending_since = 0.0
        return self._flatten(ctx, spot, "strategy stopped")

    # ------------------------------------------------------------------ state

    def state(self) -> dict[str, Any]:
        s = dict(self.s)
        if s:
            years = s.get("elapsed_years") or 0.0
            # realized vol over the option's life so far, and the average implied vol it was hedged at
            s["realized_sigma"] = math.sqrt(s["realized_var"] / years) if years > 0 else None
            s["implied_sigma_avg"] = math.sqrt(s["implied_var"] / years) if years > 0 else None
            s["option_type"] = self.p.option_type
            s["quantity"] = self.p.quantity
            s["asset"] = self.p.asset
        return s

    def restore(self, state: dict[str, Any]) -> None:
        if state and "expiry_ts" in state and "held" in state:
            self.s = {k: v for k, v in state.items() if k not in ("realized_sigma", "implied_sigma_avg", "option_type", "quantity", "asset")}

    def telemetry(self) -> dict[str, Any] | None:
        """One row for the replicator time series (persisted by the engine)."""
        s = self.s
        if not s or s.get("option_value") is None:
            return None
        return {
            "spot": s["spot"] if "spot" in s else s["last_spot"], "sigma": s.get("sigma", 0.0), "realized_sigma": self.state().get("realized_sigma"),
            "option_value": s["option_value"], "replica_value": s["replica_value"], "hedge_error": s["hedge_error"],
            "target_delta": s.get("target", 0.0), "held": s["held"], "gamma_pnl": s["gamma_pnl"], "theta_pnl": s["theta_pnl"], "fees": s["fees"],
        }
