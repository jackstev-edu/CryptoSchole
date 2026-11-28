"""Strategy plugin interface.

A strategy sees the world only through ``Context`` and returns ``OrderIntent`` objects;
it never talks to a venue. The live engine and the backtester supply different Context
implementations, so the same strategy class runs unchanged in both (the NautilusTrader
principle).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar, Protocol

from pydantic import BaseModel, ConfigDict

from ...clients.public_data import Bar
from ...pricing.vol import VolBlend
from ...services.kalshi_data import MarketState
from ...services.pricing import ModelQuote

KALSHI = "kalshi"
KRAKEN_SPOT = "kraken_spot"
KRAKEN_FUTURES = "kraken_futures"
VENUES = (KALSHI, KRAKEN_SPOT, KRAKEN_FUTURES)


def event_key(asset: str, close_ts: float | None) -> str | None:
    """Names "one coin settling at one time", e.g. ``BTC 2026-11-28 22:00Z``.

    Every Kalshi contract on the same coin that settles at the same moment pays off on the
    same number: all the above/below strikes, and the range buckets listed as a separate
    Kalshi event. They are close to one bet, so risk is capped on this key rather than on
    Kalshi's event ticker.
    """
    if not asset or not close_ts:
        return None
    return f"{asset} {datetime.fromtimestamp(round(close_ts / 60) * 60, tz=UTC):%Y-%m-%d %H:%M}Z"


@dataclass
class OrderIntent:
    """What a strategy wants to do. The risk manager decides whether it happens."""

    strategy_id: str
    venue: str
    symbol: str
    action: str  # buy | sell
    qty: Decimal
    side: str = ""  # yes | no for Kalshi
    order_type: str = "market"  # market | limit
    limit_price: Decimal | None = None
    post_only: bool = False  # rest as a maker order instead of taking
    reduce_only: bool = False  # only ever closes exposure; exempt from exposure limits
    ttl_seconds: float | None = None  # lifetime of a resting order
    why: str = ""
    snapshot: dict[str, Any] = field(default_factory=dict)
    asset: str = ""
    ref_price: float | None = None  # price used to size the order's notional for risk checks
    edge: float | None = None
    p_model: float | None = None
    ages: dict[str, float | None] = field(default_factory=dict)  # input freshness, seconds
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def notional(self) -> float:
        price = self.ref_price if self.ref_price is not None else float(self.limit_price or 0)
        return float(self.qty) * price


@dataclass
class FillEvent:
    """A fill, as reported back to the strategy that asked for it."""

    strategy_id: str
    venue: str
    symbol: str
    action: str
    side: str
    qty: Decimal
    price: Decimal
    fee: Decimal
    ts: float
    liquidity: str = "taker"
    meta: dict[str, Any] = field(default_factory=dict)


class Context(Protocol):
    """Everything a strategy may read."""

    def now(self) -> float: ...
    def spot(self, asset: str) -> float | None: ...
    def spot_age(self, asset: str) -> float | None: ...
    def sigma(self, asset: str, tau_seconds: float) -> VolBlend: ...
    def implied_vol(self, asset: str) -> float | None: ...
    def vol_age(self, asset: str) -> float | None: ...
    def markets(self) -> list[MarketState]: ...
    def quote(self, market: MarketState) -> ModelQuote | None: ...
    def kalshi_positions(self, strategy_id: str | None = None) -> list[Any]: ...
    def kalshi_cash(self) -> float: ...
    def kalshi_event_headroom(self, market: MarketState) -> float: ...
    def kalshi_delta(self, asset: str, ignore_last_seconds: float = 0.0, max_gamma_usd_per_pct: float | None = None) -> float: ...
    def futures_position(self, symbol: str) -> float: ...
    def futures_min_size(self, symbol: str) -> float: ...
    def kraken_pair(self, asset: str) -> str: ...
    def futures_symbol(self, asset: str) -> str: ...
    def spot_fee_rate(self) -> float: ...
    def skip(self, strategy_id: str, reason: str, key: str = "") -> None: ...


class StrategyParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Strategy:
    """Base class. Override the hooks you need; each returns a list of order intents."""

    type: ClassVar[str] = ""
    label: ClassVar[str] = ""
    description: ClassVar[str] = ""
    venue: ClassVar[str] = ""
    Params: ClassVar[type[StrategyParams]] = StrategyParams
    presets: ClassVar[dict[str, dict[str, Any]]] = {}

    def __init__(self, strategy_id: str, name: str, params: StrategyParams) -> None:
        self.id = strategy_id
        self.name = name
        self.params = params

    # ---- hooks -------------------------------------------------------------------

    def on_tick(self, ctx: Context) -> list[OrderIntent]:
        """Called every engine tick (a couple of seconds) with fresh prices and models."""
        return []

    def on_bar(self, ctx: Context, asset: str, bar: Bar) -> list[OrderIntent]:
        """Called when a 1-minute bar closes."""
        return []

    def on_fill(self, ctx: Context, fill: FillEvent) -> list[OrderIntent]:
        """Called after one of this strategy's orders fills."""
        return []

    def on_timer(self, ctx: Context) -> list[OrderIntent]:
        """Called about once a minute for housekeeping."""
        return []

    def on_start(self, ctx: Context) -> None:
        """Called when the strategy is started (or resumed after a restart)."""

    def on_stop(self, ctx: Context) -> list[OrderIntent]:
        """Called when the strategy is stopped; may return orders that flatten its exposure."""
        return []

    # ---- state -------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        """JSON-serializable state: shown in the UI and persisted across restarts."""
        return {}

    def restore(self, state: dict[str, Any]) -> None:
        """Inverse of ``state``."""

    @classmethod
    def schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type,
            "label": cls.label,
            "description": cls.description,
            "venue": cls.venue,
            "schema": cls.Params.model_json_schema(),
            "defaults": cls.Params().model_dump(mode="json"),
            "presets": cls.presets,
        }
