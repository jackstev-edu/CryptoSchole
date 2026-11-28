"""Kalshi price ticks. Valid prices come from each market's ``price_ranges`` (start, end, step).

Hourly BTC markets are ``linear_cent`` (1¢ everywhere); 15-minute markets are
``tapered_deci_cent`` (0.1¢ below 10¢ and above 90¢). Never assume integer cents.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from typing import Any

from .fees import D

ZERO, ONE = Decimal(0), Decimal(1)
DEFAULT_RANGES = ((ZERO, ONE, Decimal("0.01")),)


@dataclass(frozen=True)
class PriceGrid:
    ranges: tuple[tuple[Decimal, Decimal, Decimal], ...] = DEFAULT_RANGES

    @classmethod
    def from_market(cls, market: dict[str, Any] | None) -> PriceGrid:
        raw = (market or {}).get("price_ranges") or []
        parsed = []
        for item in raw:
            try:
                start, end, step = D(item["start"]), D(item["end"]), D(item["step"])
            except (KeyError, ArithmeticError, TypeError):
                continue
            if step > 0 and end > start:
                parsed.append((start, end, step))
        return cls(tuple(sorted(parsed))) if parsed else cls()

    def step_at(self, price: Decimal) -> Decimal:
        for start, end, step in self.ranges:
            if start <= price < end:
                return step
        return self.ranges[-1][2] if price >= self.ranges[-1][1] else self.ranges[0][2]

    @property
    def min_step(self) -> Decimal:
        return min(step for _, _, step in self.ranges)

    def round(self, price: Decimal | str | float, mode: str = "nearest") -> Decimal:
        """Snap to the grid. mode: 'down' (never pay more), 'up', or 'nearest'."""
        p = min(max(D(price), ZERO), ONE)
        rounding = {"down": ROUND_FLOOR, "up": ROUND_CEILING}.get(mode, ROUND_HALF_EVEN)
        for start, end, step in self.ranges:
            if start <= p <= end:
                snapped = start + ((p - start) / step).to_integral_value(rounding=rounding) * step
                return min(max(snapped, ZERO), ONE)
        return p

    def is_valid(self, price: Decimal | str) -> bool:
        p = D(price)
        return ZERO <= p <= ONE and self.round(p) == p
