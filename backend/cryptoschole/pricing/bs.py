"""Black–Scholes for vanilla options: prices, Greeks, and the PDE term decomposition.

Notation: S spot, K strike, sigma annualized vol, tau time to expiry in YEARS, r rate.

    d1 = [ln(S/K) + (r + sigma^2/2) tau] / (sigma sqrt(tau))
    d2 = d1 - sigma sqrt(tau)
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Literal

SQRT_2PI = math.sqrt(2.0 * math.pi)
OptionKind = Literal["call", "put"]


def pdf(x: float) -> float:
    """Standard normal density."""
    return math.exp(-0.5 * x * x) / SQRT_2PI


def cdf(x: float) -> float:
    """Standard normal distribution function (accurate in both tails)."""
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def d1_d2(S: float, K: float, sigma: float, tau: float, r: float = 0.0) -> tuple[float, float]:
    if S <= 0 or K <= 0:
        raise ValueError("S and K must be positive")
    if sigma <= 0 or tau <= 0:
        raise ValueError("sigma and tau must be positive")
    vol = sigma * math.sqrt(tau)
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * tau) / vol
    return d1, d1 - vol


def price(S: float, K: float, sigma: float, tau: float, r: float = 0.0, kind: OptionKind = "call") -> float:
    """Black–Scholes price. At or past expiry (or with zero vol) returns intrinsic value."""
    if tau <= 0 or sigma <= 0:
        fwd = S - K * math.exp(-r * max(tau, 0.0))
        return max(fwd, 0.0) if kind == "call" else max(-fwd, 0.0)
    d1, d2 = d1_d2(S, K, sigma, tau, r)
    disc = math.exp(-r * tau)
    if kind == "call":
        return S * cdf(d1) - K * disc * cdf(d2)
    return K * disc * cdf(-d2) - S * cdf(-d1)


@dataclass(frozen=True)
class Greeks:
    price: float
    delta: float
    gamma: float
    vega: float  # per 1.00 change in sigma (i.e. per 100 vol points)
    theta: float  # per YEAR (calendar decay); divide by 365 for per-day
    rho: float  # per 1.00 change in r

    def as_dict(self) -> dict[str, float]:
        return asdict(self)


def greeks(S: float, K: float, sigma: float, tau: float, r: float = 0.0, kind: OptionKind = "call") -> Greeks:
    """Analytic Greeks. ``theta`` is dV/dt (negative for long options), per year."""
    if tau <= 0 or sigma <= 0:
        itm = (S > K) if kind == "call" else (S < K)
        delta = (1.0 if kind == "call" else -1.0) if itm else 0.0
        return Greeks(price(S, K, sigma, tau, r, kind), delta, 0.0, 0.0, 0.0, 0.0)
    d1, d2 = d1_d2(S, K, sigma, tau, r)
    disc = math.exp(-r * tau)
    root = math.sqrt(tau)
    gamma = pdf(d1) / (S * sigma * root)
    vega = S * pdf(d1) * root
    decay = -S * pdf(d1) * sigma / (2.0 * root)
    if kind == "call":
        delta = cdf(d1)
        theta = decay - r * K * disc * cdf(d2)
        rho = K * tau * disc * cdf(d2)
    else:
        delta = cdf(d1) - 1.0
        theta = decay + r * K * disc * cdf(-d2)
        rho = -K * tau * disc * cdf(-d2)
    return Greeks(price(S, K, sigma, tau, r, kind), delta, gamma, vega, theta, rho)


@dataclass(frozen=True)
class PDETerms:
    """The four terms of the Black–Scholes PDE.  theta + rS*delta + ½σ²S²*gamma − rV = 0."""

    theta: float
    carry: float  # r * S * delta
    gamma_term: float  # ½ σ² S² Γ
    discount: float  # −r V
    residual: float  # sum of the four; ≈ 0 when V solves the PDE

    def as_dict(self) -> dict[str, float]:
        return asdict(self)


def pde_terms(S: float, K: float, sigma: float, tau: float, r: float = 0.0, kind: OptionKind = "call") -> PDETerms:
    g = greeks(S, K, sigma, tau, r, kind)
    carry = r * S * g.delta
    gamma_term = 0.5 * sigma * sigma * S * S * g.gamma
    discount = -r * g.price
    return PDETerms(g.theta, carry, gamma_term, discount, g.theta + carry + gamma_term + discount)


def whalley_wilmott_band(S: float, gamma: float, cost_rate: float, risk_aversion: float, tau: float, r: float = 0.0) -> float:
    """Half-width of the no-trade band around the BS delta (Whalley & Wilmott 1997).

        band = ( 3/2 · e^{-r τ} · k · S · Γ² / λ )^{1/3}

    k is the proportional transaction cost and λ the hedger's risk aversion. A wider
    band means fewer, cheaper rebalances at the price of more hedging error.
    """
    if risk_aversion <= 0:
        raise ValueError("risk_aversion must be positive")
    return (1.5 * math.exp(-r * max(tau, 0.0)) * cost_rate * S * gamma * gamma / risk_aversion) ** (1.0 / 3.0)


def implied_vol(target: float, S: float, K: float, tau: float, r: float = 0.0, kind: OptionKind = "call",
                lo: float = 1e-4, hi: float = 10.0, tol: float = 1e-8) -> float | None:
    """Implied vol by bisection (price is monotone in sigma). None if the price is unattainable."""
    if tau <= 0 or target < price(S, K, lo, tau, r, kind) - 1e-12 or target > price(S, K, hi, tau, r, kind) + 1e-12:
        return None
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if price(S, K, mid, tau, r, kind) < target:
            lo = mid
        else:
            hi = mid
        if hi - lo < tol:
            break
    return 0.5 * (lo + hi)
