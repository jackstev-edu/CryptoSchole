"""Edge after costs and fractional-Kelly sizing for binary contracts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import ROUND_DOWN, Decimal

from .fees import FeeSchedule

HUNDREDTH = Decimal("0.01")


def kelly_fraction(p: float, cost: float) -> float:
    """Kelly-optimal fraction of bankroll for a $1 binary bought at all-in ``cost``.

    Win (prob p) pays 1 − cost per dollar-of-payout; lose (1 − p) forfeits cost.
        f* = (p − c) / (1 − c)         (0 when there is no edge)
    """
    if not 0 < cost < 1:
        return 0.0
    return max(0.0, (p - cost) / (1.0 - cost))


@dataclass(frozen=True)
class Edge:
    side: str  # "yes" | "no"
    p_model: float  # model probability that THIS side pays
    price: float  # ask we would pay
    fee_per_contract: float
    slippage: float
    edge: float  # p − price − fee − slippage

    @property
    def all_in_cost(self) -> float:
        return self.price + self.fee_per_contract

    def as_dict(self) -> dict[str, float | str]:
        return asdict(self)


def edge_after_costs(
    side: str,
    p_yes: float,
    ask: Decimal,
    *,
    fees: FeeSchedule,
    count: Decimal | int = 1,
    slippage_buffer: float = 0.0,
    maker: bool = False,
) -> Edge:
    """Edge for buying ``side`` at ``ask``.

        buy YES:  edge = p_model − yes_ask − fee_per_contract(yes_ask) − slippage_buffer
        buy NO:   edge = (1 − p_model) − no_ask − fee_per_contract(no_ask) − slippage_buffer
    """
    p_side = p_yes if side == "yes" else 1.0 - p_yes
    fee = float(fees.fee_per_contract(count, ask, maker=maker))
    price = float(ask)
    return Edge(side, p_side, price, fee, slippage_buffer, p_side - price - fee - slippage_buffer)


def kelly_contracts(
    p_side: float,
    all_in_cost: float,
    bankroll: float,
    *,
    kelly_scale: float = 0.25,
    max_cost: float | None = None,
    max_contracts: Decimal | int | None = None,
) -> Decimal:
    """Contracts to buy: fractional Kelly on ``bankroll``, capped by cost and count limits.

    Kalshi trades in hundredths of a contract, so the result is floored to 0.01.
    """
    if bankroll <= 0 or not 0 < all_in_cost < 1:
        return Decimal(0)
    stake = kelly_fraction(p_side, all_in_cost) * kelly_scale * bankroll
    if max_cost is not None:
        stake = min(stake, max_cost)
    if stake <= 0:
        return Decimal(0)
    # round away float noise (99.999999 → 100) before flooring to the 0.01-contract grid
    contracts = Decimal(str(round(stake / all_in_cost, 6))).quantize(HUNDREDTH, rounding=ROUND_DOWN)
    if max_contracts is not None:
        contracts = min(contracts, Decimal(str(max_contracts)))
    return max(contracts, Decimal(0))
