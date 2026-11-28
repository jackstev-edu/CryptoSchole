"""Cash-or-nothing binaries on an AVERAGED settlement price (Kalshi crypto contracts).

Kalshi settles BTC/ETH contracts on the average of the 60 one-second index values in
the final minute, not on the last print. Averaging removes variance.

Textbook (continuous) form, as in the original brief:

* tau >= w   the average of a Brownian path over its last ``w`` seconds has variance
             ``sigma^2 (tau - 2w/3)``: the window contributes ``w/3`` instead of ``w``.
* 0 < tau < w   part of the window is already observed (running mean ``A_obs``). The
             final average is modelled as Normal with
                 mean = ((w - tau)·A_obs + tau·S) / w
                 sd   = (tau / w) · S · sigma_s · sqrt(tau / 3)
             where sigma_s is the per-second vol.

What is actually averaged is ``n`` discrete prints, one per second, so the model uses
the exact discrete sums (``averaging_terms``). With ``k`` prints still to come, the
first of them ``d`` seconds away and ``dt`` between prints:

    Var(sum of the remaining prints) = d·k² + dt·(k−1)·k·(2k−1)/6     (in seconds of sigma_s²)
    weight of the unobserved part    = k / n

When the next print is one full second away this is the familiar k(k+1)(2k+1)/6. The
continuous formulas are the dt → 0 limit and remain available (``sample_seconds=0``).
Which second the LAST print falls on matters by up to ±5% of variance inside the final
minute: Kalshi's rules say "the sixty seconds ... before" the close, so the default puts
the last print one second before it (``last_print_offset_seconds=1``; 0 puts it on the
close). All times in this module are in SECONDS; sigma is annualized. Probabilities are
for the *real* settlement value landing in ``[lo, hi)``.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Literal

from scipy import special

from ..clock import SECONDS_PER_YEAR
from .bs import cdf, pdf

Model = Literal["lognormal", "student_t"]

INF = math.inf


@dataclass(frozen=True)
class AveragingSpec:
    """How the settlement value is formed."""

    window_seconds: float = 60.0
    trimmed: bool = False  # approximate 20% trimmed mean as a small extra variance reduction
    trimmed_variance_factor: float = 0.92
    sample_seconds: float = 1.0  # spacing of the averaged index prints; 0 = continuous (textbook) limit
    last_print_offset_seconds: float = 1.0  # the last averaged print is this long before the close

    @property
    def prints(self) -> int:
        """How many prints are averaged."""
        if self.window_seconds <= 0 or self.sample_seconds <= 0:
            return 1
        return max(1, round(self.window_seconds / self.sample_seconds))

    @property
    def first_print_before_close(self) -> float:
        """Seconds before the close at which the first averaged print is taken."""
        if self.window_seconds <= 0:
            return 0.0
        if self.sample_seconds <= 0:
            return self.window_seconds
        return self.last_print_offset_seconds + (self.prints - 1) * self.sample_seconds


def averaging_terms(tau_s: float, spec: AveragingSpec = AveragingSpec()) -> tuple[float, float]:
    """(variance_seconds, weight) of the settlement average, seen ``tau_s`` before the close.

    ``variance_seconds`` is the variance of the final average in units of one second of
    Brownian motion (multiply by sigma_s² for log-return variance, or by (S·sigma_s)² for
    price variance). ``weight`` is the share of the average that is still unobserved:
    1.0 before the first print, k/n once n−k prints are in, 0.0 when all are.
    """
    w = spec.window_seconds
    if w <= 0:
        return max(tau_s, 0.0), 1.0
    dt = spec.sample_seconds
    if dt <= 0:  # continuous limit
        if tau_s >= w:
            return tau_s - 2.0 * w / 3.0, 1.0
        t = max(tau_s, 0.0)
        return t**3 / (3.0 * w * w), t / w
    n = spec.prints
    ahead = tau_s - spec.last_print_offset_seconds  # time until the last print
    if ahead <= 0:
        return 0.0, 0.0
    k = min(n, math.ceil(ahead / dt - 1e-9))  # prints still to come
    first = ahead - (k - 1) * dt  # time until the first of them: in (0, dt] once the window has opened
    total = first * k * k + dt * (k - 1) * k * (2 * k - 1) / 6.0
    return total / (n * n), k / n


def window_open(tau_s: float, spec: AveragingSpec = AveragingSpec()) -> bool:
    """True once at least one averaged print has been observed (the Normal regime)."""
    return averaging_terms(tau_s, spec)[1] < 1.0


def effective_variance(sigma: float, tau_s: float, spec: AveragingSpec = AveragingSpec()) -> float:
    """Total variance of ln(settlement / S), in years, while no print has been observed yet.

    Continuous limit: sigma² (tau − 2w/3). Discrete prints: sigma² (tau − c) with c ≈ 2w/3
    (39.5 s for 60 one-second prints ending on the close, 40.5 s when they end a second before).
    """
    seconds, weight = averaging_terms(tau_s, spec)
    if weight < 1.0:
        raise ValueError("effective_variance applies before the averaging window; use averaged_normal inside it")
    variance = sigma * sigma * seconds / SECONDS_PER_YEAR
    if spec.trimmed and spec.window_seconds > 0:
        # Only the final-window part (about w/3) is affected by trimming. Documented approximation.
        window_part = max(seconds - (tau_s - spec.window_seconds), 0.0)
        variance -= sigma * sigma * window_part / SECONDS_PER_YEAR * (1.0 - spec.trimmed_variance_factor)
    return variance


def averaged_normal(S: float, sigma: float, tau_s: float, obs_mean: float | None, spec: AveragingSpec = AveragingSpec()) -> tuple[float, float]:
    """(mean, sd) of the final average once part of the window is observed. ``obs_mean`` is that part's mean."""
    seconds, weight = averaging_terms(tau_s, spec)
    if tau_s <= 0 or weight >= 1.0:
        raise ValueError("averaged_normal applies inside the averaging window")
    a_obs = S if obs_mean is None else obs_mean
    mean = (1.0 - weight) * a_obs + weight * S
    sigma_s = sigma / math.sqrt(SECONDS_PER_YEAR)
    sd = S * sigma_s * math.sqrt(seconds)
    if spec.trimmed:
        sd *= math.sqrt(spec.trimmed_variance_factor)
    return mean, sd


def _upper_tail(z: float, model: Model, nu: float) -> float:
    """P(X > z) for a unit-variance X: Normal, or Student-t rescaled to unit variance."""
    if model == "lognormal":
        return cdf(-z)
    if nu <= 2:
        raise ValueError("Student-t needs nu > 2 for a finite variance")
    scale = math.sqrt((nu - 2.0) / nu)  # sd of a standard t is sqrt(nu/(nu-2))
    return float(special.stdtr(nu, -z / scale))


def prob_above(
    S: float,
    K: float,
    sigma: float,
    tau_s: float,
    *,
    r: float = 0.0,
    obs_mean: float | None = None,
    spec: AveragingSpec = AveragingSpec(),
    model: Model = "lognormal",
    nu: float = 4.0,
) -> float:
    """P(settlement average >= K), undiscounted.

    Lognormal: Phi(d2) with the effective (averaged) variance. Student-t: the same
    location and variance, but fat-tailed log-returns with ``nu`` degrees of freedom.
    """
    if K <= 0:
        return 1.0
    if K == INF:
        return 0.0
    if S <= 0:
        raise ValueError("S must be positive")
    if tau_s <= 0:
        value = S if obs_mean is None else obs_mean
        return 1.0 if value >= K else 0.0
    if not window_open(tau_s, spec):  # no print observed yet: lognormal with the averaged variance
        variance = effective_variance(sigma, tau_s, spec) if sigma > 0 else 0.0
        if variance <= 0:
            return 1.0 if S >= K else 0.0
        root = math.sqrt(variance)
        # z = -d2 : standardized distance from the (drift-adjusted) log-forward to the strike
        z = (math.log(K / S) - (r * tau_s / SECONDS_PER_YEAR - 0.5 * variance)) / root
        return _upper_tail(z, model, nu)
    mean, sd = averaged_normal(S, max(sigma, 0.0), tau_s, obs_mean, spec)
    if sd <= 0:
        return 1.0 if mean >= K else 0.0
    return _upper_tail((K - mean) / sd, model, nu)


def prob_between(S: float, lo: float, hi: float, sigma: float, tau_s: float, **kwargs) -> float:
    """P(lo <= settlement < hi) = P(>= lo) − P(>= hi)."""
    upper = 0.0 if hi == INF else prob_above(S, hi, sigma, tau_s, **kwargs)
    lower = 1.0 if lo <= 0 else prob_above(S, lo, sigma, tau_s, **kwargs)
    return max(0.0, min(1.0, lower - upper))


def fair_price(probability: float, tau_s: float, r: float = 0.0) -> float:
    """Discounted value of a $1 binary: e^{-r tau} · p."""
    return math.exp(-r * max(tau_s, 0.0) / SECONDS_PER_YEAR) * probability


# --------------------------------------------------------------------------- contract terms


def yes_interval(strike_type: str, floor_strike: float | None, cap_strike: float | None, tick: float = 0.01) -> tuple[float, float]:
    """Real-valued interval ``[lo, hi)`` of the settlement value for which YES pays.

    Kalshi rounds the settlement value to cents, so "above 59199.99" means the rounded
    value is >= 59200.00, i.e. the raw average is >= 59199.995. Half-tick shifts make
    every strike type exact rather than approximately right.
    """
    half = tick / 2.0
    kind = (strike_type or "").lower()
    if kind == "greater":
        if floor_strike is None:
            raise ValueError("greater needs floor_strike")
        return floor_strike + half, INF
    if kind == "greater_or_equal":
        if floor_strike is None:
            raise ValueError("greater_or_equal needs floor_strike")
        return floor_strike - half, INF
    if kind == "less":
        if cap_strike is None:
            raise ValueError("less needs cap_strike")
        return 0.0, cap_strike - half
    if kind == "less_or_equal":
        if cap_strike is None:
            raise ValueError("less_or_equal needs cap_strike")
        return 0.0, cap_strike + half
    if kind == "between":
        if floor_strike is None or cap_strike is None:
            raise ValueError("between needs floor_strike and cap_strike")
        return floor_strike - half, cap_strike + half
    raise ValueError(f"unsupported strike_type {strike_type!r}")


# --------------------------------------------------------------------------- Greeks


@dataclass(frozen=True)
class BinaryGreeks:
    """Sensitivities of the YES probability (per $1 of payout)."""

    prob: float
    delta: float  # d p / d S           (per $1 move in the underlying)
    gamma: float  # d² p / d S²
    vega: float  # d p / d sigma       (per 1.00 of annualized vol)
    theta: float  # d p / d t           (per SECOND of calendar time passing)
    clamped: bool  # True when tau was floored to keep the Greeks finite

    def as_dict(self) -> dict[str, float | bool]:
        return asdict(self)


def digital_greeks_analytic(S: float, K: float, sigma: float, tau_s: float, *, r: float = 0.0,
                            spec: AveragingSpec = AveragingSpec()) -> tuple[float, float, float]:
    """Analytic (delta, gamma, vega) of P(>= K) in the lognormal regime (before the averaging window).

        delta = e^{-r tau} · phi(d2) / (S · sqrt(v))                with v = sigma² tau_eff
        gamma = −e^{-r tau} · phi(d2) · d1 / (S² · v)
        vega  = −e^{-r tau} · phi(d2) · d1 / sigma

    (d1 = d2 + sqrt(v).) These follow from differentiating Phi(d2).
    """
    variance = effective_variance(sigma, tau_s, spec)
    root = math.sqrt(variance)
    d2 = (math.log(S / K) + r * tau_s / SECONDS_PER_YEAR - 0.5 * variance) / root
    d1 = d2 + root
    disc = math.exp(-r * tau_s / SECONDS_PER_YEAR)
    density = disc * pdf(d2)
    return density / (S * root), -density * d1 / (S * S * variance), -density * d1 / sigma


def interval_greeks(
    S: float,
    lo: float,
    hi: float,
    sigma: float,
    tau_s: float,
    *,
    r: float = 0.0,
    obs_mean: float | None = None,
    spec: AveragingSpec = AveragingSpec(),
    model: Model = "lognormal",
    nu: float = 4.0,
    min_tau_s: float = 30.0,
) -> BinaryGreeks:
    """Greeks of P(lo <= settlement < hi).

    Near expiry a binary's Greeks blow up (delta → a spike at the strike). ``tau`` is
    floored at ``min_tau_s`` for the Greeks only; the probability itself is not clamped.
    Analytic in the lognormal regime before the averaging window, central finite differences otherwise.
    """
    kwargs = {"r": r, "obs_mean": obs_mean, "spec": spec, "model": model, "nu": nu}
    prob = prob_between(S, lo, hi, sigma, tau_s, **kwargs)
    clamped = tau_s < min_tau_s
    tau = max(tau_s, min_tau_s)
    if sigma <= 0:
        return BinaryGreeks(prob, 0.0, 0.0, 0.0, 0.0, clamped)

    def p(s: float = S, vol: float = sigma, t: float = tau) -> float:
        return prob_between(s, lo, hi, vol, t, **kwargs)

    if model == "lognormal" and not window_open(tau, spec):
        delta = gamma = vega = 0.0
        for strike, sign in ((lo, 1.0), (hi, -1.0)):
            if strike <= 0 or strike == INF:
                continue
            d, g, v = digital_greeks_analytic(S, strike, sigma, tau, r=r, spec=spec)
            delta += sign * d
            gamma += sign * g
            vega += sign * v
    else:
        h = S * 1e-4
        up, mid, down = p(s=S + h), p(), p(s=S - h)
        delta = (up - down) / (2 * h)
        gamma = (up - 2 * mid + down) / (h * h)
        dv = max(sigma * 1e-3, 1e-5)
        vega = (p(vol=sigma + dv) - p(vol=sigma - dv)) / (2 * dv)
    dt = min(1.0, tau / 4.0)
    theta = (p(t=tau - dt) - p(t=tau + dt)) / (2 * dt)  # time passing = tau shrinking
    return BinaryGreeks(prob, delta, gamma, vega, theta, clamped)


# --------------------------------------------------------------------------- 15-minute up/down


@dataclass(frozen=True)
class UpDownEstimate:
    prob: float
    strike: float | None
    state: Literal["known", "estimated", "forming", "future"]


def prob_up_down(
    S: float,
    sigma: float,
    *,
    now: float,
    open_ts: float,
    close_ts: float,
    strike: float | None = None,
    start_window_mean: float | None = None,
    start_window_observed_s: float = 0.0,
    end_window_mean: float | None = None,
    r: float = 0.0,
    spec: AveragingSpec = AveragingSpec(),
    model: Model = "lognormal",
    nu: float = 4.0,
) -> UpDownEstimate:
    """"Up in the next 15 minutes?"  YES if avg(last 60 s before close) >= avg(last 60 s before open).

    The strike is itself an average. Four states:

    known      Kalshi has published the strike → an ordinary averaged binary.
    estimated  the starting window is over but no strike is published yet → use our own
               average of that window as the strike.
    forming    we are inside the starting window: the strike is partly observed.
    future     the starting window has not begun: both averages are random; only the
               time between them matters, variance sigma² (D − w/3).

    The last two states use the continuous-time expressions: for a difference of two
    averages the discrete correction is under 0.01 s of variance, and nothing trades there.
    """
    w = spec.window_seconds
    tau = close_ts - now
    kwargs = {"r": r, "spec": spec, "model": model, "nu": nu}
    if strike is not None and strike > 0:
        return UpDownEstimate(prob_above(S, strike, sigma, tau, obs_mean=end_window_mean, **kwargs), strike, "known")
    if now >= open_ts:
        estimate = start_window_mean if start_window_mean is not None else S
        return UpDownEstimate(prob_above(S, estimate, sigma, tau, obs_mean=end_window_mean, **kwargs), estimate, "estimated")

    sigma_s = sigma / math.sqrt(SECONDS_PER_YEAR)
    remaining = open_ts - now  # seconds of the starting window still to come
    if remaining < w and start_window_mean is not None and start_window_observed_s > 0:
        elapsed = min(w - remaining, start_window_observed_s)
        s = w - elapsed
        # D = A_end − K with K = (elapsed·A_obs + s·Y)/w, Y the mean of the remaining s seconds.
        mean = (elapsed / w) * (S - start_window_mean)
        var = (tau - 2 * w / 3) + (s / w) ** 2 * s / 3 - (s / w) * s
        sd = S * sigma_s * math.sqrt(max(var, 1e-9))
        partial_strike = (elapsed * start_window_mean + s * S) / w
        return UpDownEstimate(_upper_tail(-mean / sd, model, nu), partial_strike, "forming")

    gap = close_ts - open_ts
    variance = sigma_s * sigma_s * max(gap - w / 3.0, 1e-9)
    z = 0.5 * math.sqrt(variance)  # −E[ln ratio]/sd with the −v/2 drift
    return UpDownEstimate(_upper_tail(z, model, nu), None, "future")
