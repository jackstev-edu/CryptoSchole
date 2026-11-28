"""Kalshi order book: bids only on both sides; asks are derived.

    YES ask = 1 − best NO bid          NO ask = 1 − best YES bid

A resting NO bid at 0.67 is someone willing to SELL YES at 0.33. Prices and sizes are
fixed-point strings from the API and are kept as Decimal throughout.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .. import clock

ZERO, ONE = Decimal(0), Decimal(1)
Level = tuple[Decimal, Decimal]  # (price, quantity)


@dataclass(frozen=True)
class WalkFill:
    price: Decimal
    qty: Decimal


@dataclass
class OrderBook:
    """Bids sorted best (highest) first."""

    yes_bids: list[Level] = field(default_factory=list)
    no_bids: list[Level] = field(default_factory=list)
    ts: float = field(default_factory=lambda: clock.now())

    @classmethod
    def from_api(cls, payload: dict[str, Any] | None, ts: float | None = None) -> OrderBook:
        """Parse ``orderbook_fp`` (``yes_dollars`` / ``no_dollars`` lists of [price, qty] strings)."""
        payload = payload or {}
        if "orderbook_fp" in payload:
            payload = payload["orderbook_fp"] or {}

        def side(key: str) -> list[Level]:
            levels = []
            for row in payload.get(key) or []:
                try:
                    price, qty = Decimal(str(row[0])), Decimal(str(row[1]))
                except (ArithmeticError, IndexError, TypeError):
                    continue
                if qty > 0 and ZERO < price < ONE:
                    levels.append((price, qty))
            return sorted(levels, key=lambda lv: lv[0], reverse=True)

        return cls(side("yes_dollars"), side("no_dollars"), clock.now() if ts is None else ts)

    # ---- top of book ------------------------------------------------------------

    def bids(self, side: str) -> list[Level]:
        return self.yes_bids if side == "yes" else self.no_bids

    def asks(self, side: str) -> list[Level]:
        """Ask levels for ``side``, best (lowest) first, derived from the opposite side's bids."""
        opposite = self.no_bids if side == "yes" else self.yes_bids
        return [(ONE - price, qty) for price, qty in opposite]

    def best_bid(self, side: str) -> Decimal | None:
        levels = self.bids(side)
        return levels[0][0] if levels else None

    def best_ask(self, side: str) -> Decimal | None:
        levels = self.asks(side)
        return levels[0][0] if levels else None

    def best_ask_size(self, side: str) -> Decimal:
        levels = self.asks(side)
        return levels[0][1] if levels else ZERO

    def best_bid_size(self, side: str) -> Decimal:
        levels = self.bids(side)
        return levels[0][1] if levels else ZERO

    def mid(self) -> Decimal | None:
        bid, ask = self.best_bid("yes"), self.best_ask("yes")
        if bid is None or ask is None:
            return None
        return (bid + ask) / 2

    def spread(self) -> Decimal | None:
        bid, ask = self.best_bid("yes"), self.best_ask("yes")
        return None if bid is None or ask is None else ask - bid

    def depth(self, side: str, levels: int = 5) -> Decimal:
        """Contracts available to BUY ``side`` within the first ``levels`` ask levels."""
        return sum((qty for _, qty in self.asks(side)[:levels]), ZERO)

    # ---- walking ------------------------------------------------------------------

    def walk_buy(self, side: str, qty: Decimal, limit: Decimal | None = None) -> list[WalkFill]:
        """Fills for a taker BUY of ``side``: consume ask levels from the best, never above ``limit``."""
        return _walk(self.asks(side), qty, lambda price: limit is None or price <= limit)

    def walk_sell(self, side: str, qty: Decimal, limit: Decimal | None = None) -> list[WalkFill]:
        """Fills for a taker SELL of ``side``: hit bid levels from the best, never below ``limit``."""
        return _walk(self.bids(side), qty, lambda price: limit is None or price >= limit)

    def consume(self, side: str, action: str, fills: list[WalkFill]) -> None:
        """Remove what we just took, so a second order in the same snapshot cannot reuse it."""
        if action == "buy":
            target = self.no_bids if side == "yes" else self.yes_bids
            convert = lambda p: ONE - p  # noqa: E731 - ask price back to the opposite side's bid price
        else:
            target = self.yes_bids if side == "yes" else self.no_bids
            convert = lambda p: p  # noqa: E731
        for fill in fills:
            key = convert(fill.price)
            for i, (price, qty) in enumerate(target):
                if price == key:
                    left = qty - fill.qty
                    if left > 0:
                        target[i] = (price, left)
                    else:
                        del target[i]
                    break

    def summary(self, levels: int = 5) -> dict[str, Any]:
        def fmt(rows: list[Level]) -> list[list[str]]:
            return [[str(p), str(q)] for p, q in rows[:levels]]

        return {
            "yes_bids": fmt(self.yes_bids),
            "yes_asks": fmt(self.asks("yes")),
            "no_bids": fmt(self.no_bids),
            "no_asks": fmt(self.asks("no")),
            "ts": self.ts,
        }


def _walk(levels: list[Level], qty: Decimal, acceptable) -> list[WalkFill]:
    fills: list[WalkFill] = []
    remaining = qty
    for price, available in levels:
        if remaining <= 0 or not acceptable(price):
            break
        take = min(available, remaining)
        if take > 0:
            fills.append(WalkFill(price, take))
            remaining -= take
    return fills


def vwap(fills: list[WalkFill]) -> Decimal | None:
    total = sum((f.qty for f in fills), ZERO)
    if total <= 0:
        return None
    return sum((f.price * f.qty for f in fills), ZERO) / total


def filled_qty(fills: list[WalkFill]) -> Decimal:
    return sum((f.qty for f in fills), ZERO)
