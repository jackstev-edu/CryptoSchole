"""Kalshi trading fees, in exact Decimal arithmetic.

    taker fee = ceil_to_cent( 0.07   × multiplier × C × P × (1 − P) )
    maker fee = ceil_to_cent( 0.0175 × multiplier × C × P × (1 − P) )   on maker-fee series only

Kalshi's own engine rounds the trade fee up to $0.000001 and then charges a "rounding
fee" that aligns the balance to the member's precision ($0.01 for ordinary members),
with a per-order accumulator. Charging ceil-to-cent on each order's total equals that
for a single-fill order and is an upper bound otherwise, which is the conservative
choice for a paper engine (see DECISIONS.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

CENT = Decimal("0.01")
TAKER_RATE = Decimal("0.07")
MAKER_RATE = Decimal("0.0175")


def D(value: Decimal | str | int | float) -> Decimal:
    """Decimal from anything, without binary-float artefacts."""
    return value if isinstance(value, Decimal) else Decimal(str(value))


def ceil_to_cent(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_CEILING)


@dataclass(frozen=True)
class FeeSchedule:
    """Fee terms for one series, read from Kalshi series metadata."""

    fee_type: str = "quadratic"
    multiplier: Decimal = Decimal(1)

    @classmethod
    def from_series(cls, series: dict | None) -> FeeSchedule:
        if not series:
            return cls()
        return cls(str(series.get("fee_type") or "quadratic"), D(series.get("fee_multiplier", 1) or 1))

    @property
    def taker_rate(self) -> Decimal:
        return TAKER_RATE * self.multiplier

    @property
    def maker_rate(self) -> Decimal:
        if self.fee_type == "quadratic_with_maker_fees":
            return MAKER_RATE * self.multiplier
        if self.fee_type == "quadratic_with_combo_maker_fees":
            return MAKER_RATE * 2 * self.multiplier
        return Decimal(0)

    def fee(self, count: Decimal | int | str, price: Decimal | str, *, maker: bool = False) -> Decimal:
        """Total fee in dollars for ``count`` contracts at ``price`` (a 0..1 dollar price)."""
        c, p = D(count), D(price)
        if c <= 0 or p <= 0 or p >= 1:
            return Decimal(0)
        rate = self.maker_rate if maker else self.taker_rate
        if rate == 0:
            return Decimal(0)
        if self.fee_type == "flat":
            return ceil_to_cent(rate * c)
        return ceil_to_cent(rate * c * p * (1 - p))

    def order_fee(self, levels: list[tuple[Decimal, Decimal]], *, maker: bool = False) -> Decimal:
        """Fee for one order filled at several (price, count) levels: summed exactly, rounded up once.

        Kalshi's per-order accumulator makes the total converge to this.
        """
        rate = self.maker_rate if maker else self.taker_rate
        if rate == 0:
            return Decimal(0)
        raw = Decimal(0)
        for price, count in levels:
            p, c = D(price), D(count)
            if c > 0 and 0 < p < 1:
                raw += rate * c if self.fee_type == "flat" else rate * c * p * (1 - p)
        return ceil_to_cent(raw) if raw > 0 else Decimal(0)

    def fee_per_contract(self, count: Decimal | int | str, price: Decimal | str, *, maker: bool = False) -> Decimal:
        c = D(count)
        return self.fee(c, price, maker=maker) / c if c > 0 else Decimal(0)


def taker_fee(count: Decimal | int | str, price: Decimal | str, multiplier: Decimal | int | str = 1) -> Decimal:
    return FeeSchedule("quadratic", D(multiplier)).fee(count, price)


def maker_fee(count: Decimal | int | str, price: Decimal | str, multiplier: Decimal | int | str = 1) -> Decimal:
    return FeeSchedule("quadratic_with_maker_fees", D(multiplier)).fee(count, price, maker=True)
