"""SQLite ledger (SQLModel, WAL mode).

Money that must be exact (Kalshi prices, quantities, fees, costs) is stored as
Decimal-in-TEXT; analytics columns (spot, vol, probabilities) are floats.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Column, Index, String, event
from sqlalchemy.types import TypeDecorator
from sqlmodel import Field, Session, SQLModel, create_engine

from . import clock


def _now() -> float:
    """Looked up at call time so tests (and anything else) can replace ``clock.now``."""
    return clock.now()


class DecimalText(TypeDecorator):
    """Exact Decimal stored as TEXT (SQLite has no decimal type)."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        return None if value is None else str(Decimal(str(value)))

    def process_result_value(self, value: Any, dialect: Any) -> Decimal | None:
        return None if value is None else Decimal(value)


class JSONText(TypeDecorator):
    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        return None if value is None else json.dumps(value, default=_json_default, separators=(",", ":"))

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return None if value is None else json.loads(value)


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "as_dict"):
        return value.as_dict()
    return str(value)


def dec(nullable: bool = False, default: Any = None) -> Any:
    return Field(default=default, sa_column=Column(DecimalText, nullable=nullable))


def js(default: Any = None) -> Any:
    return Field(default=default, sa_column=Column(JSONText, nullable=True))


# --------------------------------------------------------------------------- market data


class SpotBar(SQLModel, table=True):
    """1-minute bar of the BRTI proxy (median of venues)."""

    asset: str = Field(primary_key=True)
    ts: int = Field(primary_key=True)  # bar start, unix seconds
    open: float
    high: float
    low: float
    close: float


class VolPoint(SQLModel, table=True):
    asset: str = Field(primary_key=True)
    ts: int = Field(primary_key=True)
    dvol: float | None = None
    ewma_1s: float | None = None
    ewma_1m: float | None = None
    parkinson: float | None = None
    garman_klass: float | None = None
    realized: float | None = None


class KalshiMarket(SQLModel, table=True):
    ticker: str = Field(primary_key=True)
    series_ticker: str = Field(index=True)
    event_ticker: str = Field(index=True)
    asset: str
    kind: str  # above | range | updown
    strike_type: str
    floor_strike: float | None = None
    cap_strike: float | None = None
    open_ts: float | None = None
    close_ts: float = Field(index=True)
    title: str = ""
    subtitle: str = ""
    rules_primary: str = ""
    settlement_method: dict | None = js()
    price_ranges: list | None = js()
    status: str = "active"
    result: str = ""
    expiration_value: float | None = None
    settled_ts: float | None = None
    updated_ts: float = Field(default_factory=_now)


class Settlement(SQLModel, table=True):
    ticker: str = Field(primary_key=True)
    event_ticker: str = Field(index=True)
    series_ticker: str = Field(index=True)
    asset: str = ""
    result: str  # yes | no
    expiration_value: float | None = None  # Kalshi's official 60 s index average
    proxy_value: float | None = None  # our own average of the proxy over the same window
    basis: float | None = None  # proxy − official
    close_ts: float
    settled_ts: float = Field(default_factory=_now)


# --------------------------------------------------------------------------- evaluation


class Checkpoint(SQLModel, table=True):
    """Model vs market, logged at fixed times before expiry and scored after settlement."""

    __table_args__ = (Index("ix_checkpoint_unique", "ticker", "minutes", unique=True),)

    id: int | None = Field(default=None, primary_key=True)
    ticker: str = Field(index=True)
    series_ticker: str = Field(index=True)
    event_ticker: str = Field(index=True)
    asset: str = ""
    minutes: float  # T-minus label (50, 30, 15, 5, 1)
    ts: float
    tau_s: float
    spot: float
    sigma: float
    p_lognormal: float
    p_student_t: float
    p_market: float | None = None  # mid of yes bid/ask
    yes_bid: float | None = None
    yes_ask: float | None = None
    inputs: dict | None = js()
    outcome: int | None = Field(default=None, index=True)  # 1 = YES, 0 = NO, None = unsettled


# --------------------------------------------------------------------------- trading ledger


class Decision(SQLModel, table=True):
    """Every order intent, risk verdict, skip and settlement, with its full input snapshot."""

    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(default_factory=_now, index=True)
    strategy_id: str = Field(default="", index=True)
    venue: str = Field(default="", index=True)  # kalshi | kraken_spot | kraken_futures | system
    symbol: str = Field(default="", index=True)
    action: str = ""  # buy | sell | skip | settle | rebalance | kill | info
    side: str = ""  # yes | no | long | short | ""
    qty: Decimal | None = dec(nullable=True)
    price: Decimal | None = dec(nullable=True)
    status: str = Field(default="", index=True)  # filled | partial | placed | rejected | skipped | settled | info | error
    mode: str = ""  # shadow | demo | paper | sim | backtest
    why: str = ""  # one line, human readable
    snapshot: dict | None = js()
    risk: dict | None = js()


class Fill(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(default_factory=_now, index=True)
    venue: str = Field(index=True)
    mode: str = ""
    symbol: str = Field(index=True)
    side: str  # yes | no | buy | sell
    action: str = "buy"  # buy | sell
    qty: Decimal = dec()
    price: Decimal = dec()
    fee: Decimal = dec(default=Decimal(0))
    liquidity: str = "taker"
    strategy_id: str = Field(default="", index=True)
    decision_id: int | None = None
    order_id: str = ""
    raw: dict | None = js()


class Position(SQLModel, table=True):
    """Kalshi (shadow / demo) positions. Kraken positions live in the kraken-cli paper engine."""

    id: int | None = Field(default=None, primary_key=True)
    venue: str = Field(default="kalshi", index=True)
    mode: str = "shadow"
    symbol: str = Field(index=True)
    series_ticker: str = ""
    event_ticker: str = ""
    asset: str = ""
    side: str  # yes | no
    strategy_id: str = Field(default="", index=True)
    qty: Decimal = dec(default=Decimal(0))
    avg_price: Decimal = dec(default=Decimal(0))
    cost: Decimal = dec(default=Decimal(0))  # price × qty (excluding fees)
    fees: Decimal = dec(default=Decimal(0))
    realized_pnl: Decimal = dec(default=Decimal(0))
    payout: Decimal | None = dec(nullable=True)
    status: str = Field(default="open", index=True)  # open | closed | settled
    opened_ts: float = Field(default_factory=_now)
    closed_ts: float | None = Field(default=None, index=True)
    close_ts: float | None = None  # market expiry
    entry_edge: float | None = None
    entry_p_model: float | None = None
    meta: dict | None = js()


class RestingOrder(SQLModel, table=True):
    """Shadow maker orders waiting for a trade to print through their price."""

    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(default_factory=_now)
    venue: str = "kalshi"
    mode: str = "shadow"
    symbol: str = Field(index=True)
    side: str
    action: str = "buy"
    qty: Decimal = dec()
    price: Decimal = dec()
    strategy_id: str = ""
    decision_id: int | None = None
    status: str = Field(default="resting", index=True)  # resting | filled | cancelled | expired
    expires_ts: float | None = None
    external_id: str = ""
    meta: dict | None = js()


class EquityPoint(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(index=True)
    venue: str = Field(index=True)  # kalshi | kraken_spot | kraken_futures | total
    equity: float
    cash: float | None = None
    unrealized: float | None = None
    realized: float | None = None


class StrategyRow(SQLModel, table=True):
    id: str = Field(primary_key=True)
    type: str
    name: str
    params: dict | None = js()
    status: str = "stopped"  # running | paused | stopped
    state: dict | None = js()
    created_ts: float = Field(default_factory=_now)
    updated_ts: float = Field(default_factory=_now)


class SkipStat(SQLModel, table=True):
    """How often each strategy declined to trade, and why (per UTC day)."""

    strategy_id: str = Field(primary_key=True)
    day: str = Field(primary_key=True)
    reason: str = Field(primary_key=True)
    count: int = 0


class ReplicatorPoint(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    strategy_id: str = Field(index=True)
    ts: float = Field(index=True)
    spot: float
    sigma: float
    realized_sigma: float | None = None
    option_value: float
    replica_value: float
    hedge_error: float
    target_delta: float
    held: float
    gamma_pnl: float  # cumulative ½ Γ S² (σ_realized² − σ_implied²) dt
    theta_pnl: float = 0.0
    fees: float = 0.0


class NewsItem(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    norm_title: str = Field(index=True, unique=True)
    title: str
    source: str = Field(index=True)
    link: str
    published_ts: float = Field(index=True)
    fetched_ts: float = Field(default_factory=_now)
    tags: list | None = js()
    sentiment: str | None = None


class BacktestRun(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(default_factory=_now)
    params: dict | None = js()
    result: dict | None = js()


class KV(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: Any = js()


# --------------------------------------------------------------------------- engine


class Database:
    def __init__(self, path: Path | str | None) -> None:
        """``path=None`` gives an in-memory database (tests)."""
        if path is None:
            from sqlalchemy.pool import StaticPool

            self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        else:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.engine = create_engine(f"sqlite:///{Path(path).as_posix()}", connect_args={"check_same_thread": False, "timeout": 15})

        @event.listens_for(self.engine, "connect")
        def _pragmas(dbapi_conn: Any, _: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        SQLModel.metadata.create_all(self.engine)

    @contextmanager
    def session(self):
        with Session(self.engine, expire_on_commit=False) as s:
            yield s

    # tiny KV helpers ------------------------------------------------------------
    def get_kv(self, key: str, default: Any = None) -> Any:
        with self.session() as s:
            row = s.get(KV, key)
            return default if row is None else row.value

    def set_kv(self, key: str, value: Any) -> None:
        with self.session() as s:
            row = s.get(KV, key)
            if row is None:
                s.add(KV(key=key, value=value))
            else:
                row.value = value
                s.add(row)
            s.commit()

    def checkpoint_wal(self) -> None:
        """Flush the write-ahead log into the main file (called on graceful shutdown)."""
        with self.engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")

    def dispose(self) -> None:
        self.engine.dispose()
