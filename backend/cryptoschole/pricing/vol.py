"""Volatility estimators and the implied/realized blend. All outputs are ANNUALIZED.

* EWMA on log returns (RiskMetrics style, lambda default 0.94), on 1-second and 1-minute grids.
* Parkinson (high–low) and Garman–Klass (OHLC) range estimators on 1-minute bars.
* Blend: sigma = w·implied + (1 − w)·realized, with w fading linearly to 0 as expiry nears.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from ..clock import SECONDS_PER_YEAR

LN2 = math.log(2.0)


class EWMAVol:
    """Exponentially weighted variance *rate* of log returns.

    Each update takes a log return observed over ``dt`` seconds. Dividing r² by dt makes
    irregularly spaced samples comparable; the state is a variance per second.
    """

    def __init__(self, lam: float = 0.94) -> None:
        if not 0 < lam < 1:
            raise ValueError("lambda must be in (0, 1)")
        self.lam = lam
        self.rate: float | None = None  # variance per second
        self.count = 0

    def update(self, log_return: float, dt_seconds: float) -> None:
        if dt_seconds <= 0 or not math.isfinite(log_return):
            return
        sample = log_return * log_return / dt_seconds
        self.rate = sample if self.rate is None else self.lam * self.rate + (1.0 - self.lam) * sample
        self.count += 1

    @property
    def value(self) -> float | None:
        """Annualized vol, or None before the first sample."""
        return None if self.rate is None else math.sqrt(self.rate * SECONDS_PER_YEAR)


def close_to_close(closes: Sequence[float], bar_seconds: float) -> float | None:
    """Plain realized vol from consecutive closes (sample second moment about zero)."""
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:], strict=False) if a > 0 and b > 0]
    if len(rets) < 2:
        return None
    return math.sqrt(sum(r * r for r in rets) / len(rets) / bar_seconds * SECONDS_PER_YEAR)


def parkinson(highs: Sequence[float], lows: Sequence[float], bar_seconds: float) -> float | None:
    """Parkinson (1980):  sigma² = mean( ln(H/L)² ) / (4 ln 2)  per bar."""
    terms = [math.log(h / low) ** 2 for h, low in zip(highs, lows, strict=False) if h > 0 and low > 0 and h >= low]
    if len(terms) < 2:
        return None
    return math.sqrt(sum(terms) / len(terms) / (4.0 * LN2) / bar_seconds * SECONDS_PER_YEAR)


def garman_klass(opens: Sequence[float], highs: Sequence[float], lows: Sequence[float], closes: Sequence[float],
                 bar_seconds: float) -> float | None:
    """Garman–Klass (1980):  sigma² = mean( ½ ln(H/L)² − (2 ln2 − 1) ln(C/O)² )  per bar."""
    terms = []
    for o, h, low, c in zip(opens, highs, lows, closes, strict=False):
        if min(o, h, low, c) <= 0 or h < low:
            continue
        terms.append(0.5 * math.log(h / low) ** 2 - (2.0 * LN2 - 1.0) * math.log(c / o) ** 2)
    if len(terms) < 2:
        return None
    mean = sum(terms) / len(terms)
    return math.sqrt(max(mean, 0.0) / bar_seconds * SECONDS_PER_YEAR)


@dataclass(frozen=True)
class VolBlend:
    sigma: float  # the number models actually use
    source: str  # "blend" | "implied" | "realized" | "manual" | "floor"
    implied: float | None
    realized: float | None
    implied_weight: float  # effective weight on implied after the tau fade
    components: dict[str, float | None]

    def as_dict(self) -> dict:
        return asdict(self)


def implied_weight_for_tau(base_weight: float, tau_seconds: float, full_weight_tau_seconds: float) -> float:
    """w(tau) = base · min(1, tau / tau_full): linear fade toward realized as expiry approaches."""
    if full_weight_tau_seconds <= 0:
        return base_weight
    return base_weight * max(0.0, min(1.0, tau_seconds / full_weight_tau_seconds))


def blend(
    *,
    implied: float | None,
    components: dict[str, float | None],
    weights: dict[str, float],
    tau_seconds: float,
    base_implied_weight: float = 0.5,
    full_weight_tau_seconds: float = 4 * 3600.0,
    floor: float = 0.05,
    cap: float = 3.0,
    manual: float | None = None,
) -> VolBlend:
    """Combine DVOL with the realized estimators. Missing inputs are dropped and weights renormalized."""
    if manual is not None:
        return VolBlend(manual, "manual", implied, None, 0.0, dict(components))

    num = den = 0.0
    for name, value in components.items():
        weight = weights.get(name, 0.0)
        if value is not None and value > 0 and weight > 0:
            num += weight * value
            den += weight
    realized = num / den if den > 0 else None

    w = implied_weight_for_tau(base_implied_weight, tau_seconds, full_weight_tau_seconds)
    if implied is not None and realized is not None:
        sigma, source = w * implied + (1.0 - w) * realized, "blend"
    elif realized is not None:
        sigma, source, w = realized, "realized", 0.0
    elif implied is not None:
        sigma, source, w = implied, "implied", 1.0
    else:
        return VolBlend(floor, "floor", None, None, 0.0, dict(components))
    return VolBlend(min(max(sigma, floor), cap), source, implied, realized, w, dict(components))
