"""Pricing service: turns (spot, vol, contract terms, time) into model probabilities.

Every quote carries the full set of inputs it was computed from, so a decision made
on it can be explained and replayed later.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .. import clock
from ..pricing import binary
from ..pricing.binary import AveragingSpec, BinaryGreeks
from ..pricing.vol import VolBlend
from ..settings import ConfigStore
from .kalshi_data import MarketState

MODELS = ("lognormal", "student_t", "market")


@dataclass
class ModelQuote:
    ticker: str
    asset: str
    kind: str
    ts: float
    spot: float
    spot_age: float | None
    tau_s: float
    vol: VolBlend
    lo: float | None
    hi: float | None
    strike_state: str  # known | estimated | forming | future
    obs_mean: float | None
    obs_seconds: int
    window_s: float
    probs: dict[str, float | None] = field(default_factory=dict)
    greeks: BinaryGreeks | None = None
    yes_bid: Decimal | None = None
    yes_ask: Decimal | None = None
    no_bid: Decimal | None = None
    no_ask: Decimal | None = None
    quote_age: float | None = None
    r: float = 0.0

    @property
    def sigma(self) -> float:
        return self.vol.sigma

    def p(self, model: str) -> float | None:
        return self.probs.get(model)

    def snapshot(self, model: str | None = None) -> dict[str, Any]:
        """Everything needed to reproduce this number."""

        def f(x: Decimal | None) -> str | None:
            return None if x is None else str(x)

        return {
            "ticker": self.ticker,
            "asset": self.asset,
            "ts": self.ts,
            "S": self.spot,
            "spot_age_s": None if self.spot_age is None else round(self.spot_age, 2),
            "K_lo": None if self.lo in (None, 0.0) else self.lo,
            "K_hi": None if self.hi in (None, binary.INF) else self.hi,
            "strike_state": self.strike_state,
            "tau_s": round(self.tau_s, 2),
            "sigma": self.vol.sigma,
            "sigma_source": self.vol.source,
            "sigma_implied": self.vol.implied,
            "sigma_realized": self.vol.realized,
            "sigma_implied_weight": self.vol.implied_weight,
            "sigma_components": self.vol.components,
            "averaging_window_s": self.window_s,
            "obs_mean": self.obs_mean,
            "obs_seconds": self.obs_seconds,
            "r": self.r,
            "model": model,
            "p_model": self.probs.get(model) if model else None,
            "p_lognormal": self.probs.get("lognormal"),
            "p_student_t": self.probs.get("student_t"),
            "p_market_mid": self.probs.get("market"),
            "yes_bid": f(self.yes_bid),
            "yes_ask": f(self.yes_ask),
            "no_bid": f(self.no_bid),
            "no_ask": f(self.no_ask),
            "quote_age_s": None if self.quote_age is None else round(self.quote_age, 2),
            "delta": self.greeks.delta if self.greeks else None,
            "gamma": self.greeks.gamma if self.greeks else None,
            "vega": self.greeks.vega if self.greeks else None,
        }


class PricingService:
    def __init__(self, config: ConfigStore, spot, vol) -> None:
        """``spot`` needs price/age/window_mean; ``vol`` needs sigma(asset, tau)."""
        self.config = config
        self.spot = spot
        self.vol = vol

    def spec_for(self, market: MarketState) -> AveragingSpec:
        cfg = self.config.app.pricing
        window = market.settlement.get("window_seconds")
        if window is None:
            window = cfg.averaging_window_seconds
        trimmed = bool(cfg.trimmed_mean_adjustment and market.settlement.get("trimmed"))
        return AveragingSpec(float(window), trimmed, cfg.trimmed_mean_variance_factor,
                             cfg.averaging_sample_seconds, cfg.averaging_last_print_offset_seconds)

    def quote(self, market: MarketState, now: float | None = None) -> ModelQuote | None:
        """Model probabilities for one market, or None when there is no fresh spot price."""
        now = clock.now() if now is None else now
        spot = self.spot.price(market.asset)
        if spot is None or spot <= 0:
            return None
        cfg = self.config.app.pricing
        tau = market.close_ts - now
        blend = self.vol.sigma(market.asset, max(tau, 0.0))
        spec = self.spec_for(market)
        w = spec.window_seconds

        obs_mean, obs_n = (None, 0)
        if 0 < w and binary.window_open(tau, spec):
            obs_mean, obs_n = self.spot.window_mean(market.asset, market.close_ts - spec.first_print_before_close, now)

        probs: dict[str, float | None] = {}
        interval = market.interval()
        state = "known"
        lo = hi = None
        if interval is not None:
            lo, hi = interval
            for model in ("lognormal", "student_t"):
                probs[model] = binary.prob_between(
                    spot, lo, hi, blend.sigma, tau, r=cfg.r, obs_mean=obs_mean, spec=spec, model=model, nu=cfg.student_t_nu)
        else:
            # 15-minute up/down whose strike Kalshi has not published yet.
            open_ts = market.open_ts or (market.close_ts - 900)
            start_mean, start_n = self.spot.window_mean(market.asset, open_ts - w, min(open_ts, now))
            estimate = None
            for model in ("lognormal", "student_t"):
                estimate = binary.prob_up_down(
                    spot, blend.sigma, now=now, open_ts=open_ts, close_ts=market.close_ts, strike=None,
                    start_window_mean=start_mean, start_window_observed_s=float(start_n), end_window_mean=obs_mean,
                    r=cfg.r, spec=spec, model=model, nu=cfg.student_t_nu)
                probs[model] = estimate.prob
            state = estimate.state if estimate else "future"
            if estimate and estimate.strike:
                lo, hi = estimate.strike, binary.INF

        probs["market"] = market.mid()
        greeks = None
        if lo is not None and hi is not None and tau > 0:
            model = cfg.model if cfg.model in ("lognormal", "student_t") else "lognormal"
            greeks = binary.interval_greeks(
                spot, lo, hi, blend.sigma, tau, r=cfg.r, obs_mean=obs_mean, spec=spec, model=model,
                nu=cfg.student_t_nu, min_tau_s=cfg.greeks_min_tau_seconds)

        yes_bid, yes_ask = market.best("yes")
        no_bid, no_ask = market.best("no")
        quote_ts = market.quote_ts()
        return ModelQuote(
            ticker=market.ticker, asset=market.asset, kind=market.kind, ts=now, spot=spot, spot_age=self.spot.age(market.asset),
            tau_s=tau, vol=blend, lo=lo, hi=hi, strike_state=state, obs_mean=obs_mean, obs_seconds=obs_n, window_s=w,
            probs=probs, greeks=greeks, yes_bid=yes_bid, yes_ask=yes_ask, no_bid=no_bid, no_ask=no_ask,
            quote_age=(now - quote_ts) if quote_ts else None, r=cfg.r,
        )
