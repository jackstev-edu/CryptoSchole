"""Kalshi paper portfolio: positions, cash, marks, P&L. Exact Decimal accounting.

Kraken balances live inside the kraken-cli paper engine; this module only mirrors
their latest reported equity for the combined view.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlmodel import select

from .. import clock
from ..db import Database, EquityPoint, Fill, Position

ZERO = Decimal(0)
ONE = Decimal(1)


@dataclass
class KalshiSummary:
    bankroll: float
    cash: float
    exposure: float  # cost basis of open positions
    market_value: float
    equity: float
    realized: float
    unrealized: float
    fees: float
    open_positions: int
    day_pnl: float


def day_start(ts: float | None = None) -> float:
    d = datetime.fromtimestamp(clock.now() if ts is None else ts, tz=UTC)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class Portfolio:
    def __init__(self, db: Database, bankroll: float, mode: str = "shadow") -> None:
        self.db = db
        self.bankroll = Decimal(str(bankroll))
        self.mode = mode
        self.kraken: dict[str, dict[str, float]] = {}  # venue -> {equity, start, ...}

    # ------------------------------------------------------------------ fills

    def apply_fill(self, fill: Fill, *, market: Any = None, edge: float | None = None, p_model: float | None = None) -> Position:
        """Fold a Kalshi fill into its position row. Buys add; sells reduce and realize P&L."""
        with self.db.session() as s:
            pos = s.exec(
                select(Position).where(
                    Position.venue == "kalshi", Position.symbol == fill.symbol, Position.side == fill.side,
                    Position.strategy_id == fill.strategy_id, Position.status == "open", Position.mode == fill.mode)
            ).first()
            if fill.action == "buy":
                if pos is None:
                    pos = Position(
                        venue="kalshi", mode=fill.mode, symbol=fill.symbol, side=fill.side, strategy_id=fill.strategy_id,
                        series_ticker=getattr(market, "series_ticker", ""), event_ticker=getattr(market, "event_ticker", ""),
                        asset=getattr(market, "asset", ""), close_ts=getattr(market, "close_ts", None),
                        opened_ts=fill.ts, entry_edge=edge, entry_p_model=p_model, meta={})
                pos.qty = (pos.qty or ZERO) + fill.qty
                pos.cost = (pos.cost or ZERO) + fill.qty * fill.price
                pos.fees = (pos.fees or ZERO) + fill.fee
                # Fees are charged to realized P&L the moment they are paid, so
                # cash = bankroll + realized − cost of open positions, always.
                pos.realized_pnl = (pos.realized_pnl or ZERO) - fill.fee
                pos.avg_price = pos.cost / pos.qty if pos.qty > 0 else ZERO
            else:
                if pos is None or pos.qty <= 0:
                    raise ValueError(f"sell fill for {fill.symbol} without an open position")
                qty = min(fill.qty, pos.qty)
                basis = pos.avg_price * qty
                pos.realized_pnl = (pos.realized_pnl or ZERO) + qty * fill.price - basis - fill.fee
                pos.fees = (pos.fees or ZERO) + fill.fee
                pos.qty -= qty
                pos.cost -= basis
                if pos.qty <= 0:
                    pos.qty, pos.cost = ZERO, ZERO
                    pos.status, pos.closed_ts = "closed", fill.ts
            s.add(pos)
            s.commit()
            s.refresh(pos)
            return pos

    def settle(self, symbol: str, result: str, ts: float | None = None) -> list[Position]:
        """Pay out open positions in ``symbol``: $1 per contract on the winning side."""
        ts = clock.now() if ts is None else ts
        settled = []
        with self.db.session() as s:
            rows = s.exec(select(Position).where(Position.venue == "kalshi", Position.symbol == symbol, Position.status == "open")).all()
            for pos in rows:
                won = pos.side == result
                pos.payout = pos.qty * (ONE if won else ZERO)
                pos.realized_pnl = (pos.realized_pnl or ZERO) + pos.payout - pos.cost
                pos.status, pos.closed_ts = "settled", ts
                pos.meta = {**(pos.meta or {}), "result": result, "won": won, "settled_qty": str(pos.qty)}
                s.add(pos)
                settled.append(pos)
            s.commit()
        return settled

    # ------------------------------------------------------------------ queries

    def positions(self, *, status: str | None = "open", strategy_id: str | None = None, limit: int | None = None) -> list[Position]:
        with self.db.session() as s:
            query = select(Position).where(Position.venue == "kalshi")
            if status:
                query = query.where(Position.status == status)
            if strategy_id:
                query = query.where(Position.strategy_id == strategy_id)
            query = query.order_by(Position.opened_ts.desc())
            if limit:
                query = query.limit(limit)
            return list(s.exec(query).all())

    def open_tickers(self) -> set[str]:
        return {p.symbol for p in self.positions()}

    def exposure(self, symbol: str | None = None) -> Decimal:
        """Cost basis (price × qty) of open positions, optionally for one market."""
        total = ZERO
        for pos in self.positions():
            if symbol is None or pos.symbol == symbol:
                total += pos.cost
        return total

    def cash(self) -> Decimal:
        """Bankroll + everything realized − what is tied up in open positions."""
        realized = ZERO
        tied = ZERO
        with self.db.session() as s:
            for pos in s.exec(select(Position).where(Position.venue == "kalshi")).all():
                realized += pos.realized_pnl or ZERO
                if pos.status == "open":
                    tied += pos.cost
        return self.bankroll + realized - tied

    def summary(self, mark) -> KalshiSummary:
        """``mark(position) -> Decimal | None``: current value per contract (None → carry at cost)."""
        realized = fees = tied = value = ZERO
        day_realized = ZERO
        opened = 0
        start = day_start()
        with self.db.session() as s:
            rows = s.exec(select(Position).where(Position.venue == "kalshi")).all()
        for pos in rows:
            realized += pos.realized_pnl or ZERO
            fees += pos.fees or ZERO
            if pos.status != "open" and (pos.closed_ts or 0) >= start:
                day_realized += pos.realized_pnl or ZERO
            if pos.status == "open":
                opened += 1
                tied += pos.cost
                price = mark(pos)
                value += pos.qty * price if price is not None else pos.cost
        cash = self.bankroll + realized - tied
        unrealized = value - tied
        return KalshiSummary(
            bankroll=float(self.bankroll), cash=float(cash), exposure=float(tied), market_value=float(value),
            equity=float(cash + value), realized=float(realized), unrealized=float(unrealized), fees=float(fees),
            open_positions=opened, day_pnl=float(day_realized + unrealized),
        )

    # ------------------------------------------------------------------ equity history

    def snapshot_equity(self, values: dict[str, dict[str, float | None]], ts: float | None = None) -> None:
        ts = clock.now() if ts is None else ts
        with self.db.session() as s:
            for venue, v in values.items():
                if v.get("equity") is None:
                    continue
                s.add(EquityPoint(ts=ts, venue=venue, equity=float(v["equity"]), cash=v.get("cash"), unrealized=v.get("unrealized"), realized=v.get("realized")))
            s.commit()

    def equity_history(self, since: float, venue: str | None = None, max_points: int = 600) -> list[EquityPoint]:
        with self.db.session() as s:
            query = select(EquityPoint).where(EquityPoint.ts >= since)
            if venue:
                query = query.where(EquityPoint.venue == venue)
            rows = list(s.exec(query.order_by(EquityPoint.ts)).all())
        if len(rows) > max_points * 4:
            step = len(rows) // (max_points * 4) + 1
            rows = rows[::step] + rows[-4:]
        return rows
