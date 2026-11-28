"""Settlement ingestion: when Kalshi publishes results, score checkpoints and pay out positions."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import structlog
from sqlmodel import select

from .. import clock
from ..bus import EventBus
from ..db import Database, Decision, Position, SkipStat
from ..db import Settlement as SettlementRow
from ..engine.portfolio import Portfolio
from ..engine.risk import RiskManager
from ..services.kalshi_data import EventState, MarketState
from .checkpoints import CheckpointRecorder
from .metrics import ClosedTrade, Scored, calibration_report, trade_report, verdict

log = structlog.get_logger(__name__)


class SettlementProcessor:
    def __init__(self, db: Database, bus: EventBus, portfolio: Portfolio, checkpoints: CheckpointRecorder, risk: RiskManager, spot) -> None:
        self.db = db
        self.bus = bus
        self.portfolio = portfolio
        self.checkpoints = checkpoints
        self.risk = risk
        self.spot = spot

    def on_event_settled(self, event: EventState, markets: list[MarketState]) -> dict[str, Any]:
        """Called once per event when every market we care about has a result."""
        scored = paid = 0
        pnl_total = 0.0
        window = 60.0
        proxy, samples = self.spot.window_mean(event.asset, event.close_ts - window, event.close_ts)
        official = next((m.expiration_value for m in markets if m.expiration_value is not None), None)
        with self.db.session() as s:
            for market in markets:
                if market.result not in ("yes", "no"):
                    continue
                s.merge(SettlementRow(
                    ticker=market.ticker, event_ticker=market.event_ticker, series_ticker=market.series_ticker, asset=market.asset,
                    result=market.result, expiration_value=market.expiration_value,
                    proxy_value=proxy if samples >= 30 else None,
                    basis=(proxy - market.expiration_value) if (proxy is not None and samples >= 30 and market.expiration_value) else None,
                    close_ts=market.close_ts, settled_ts=clock.now()))
            s.commit()

        for market in markets:
            if market.result not in ("yes", "no"):
                continue
            scored += self.checkpoints.score(market.ticker, market.result)
            for pos in self.portfolio.settle(market.ticker, market.result):
                paid += 1
                pnl = float(pos.realized_pnl)
                pnl_total += pnl
                self.risk.on_realized(pnl, market.ticker)
                qty = f"{Decimal(str((pos.meta or {}).get('settled_qty', pos.qty))).normalize():f}"
                won = pos.side == market.result
                why = (f"Settled {market.result.upper()}"
                       + (f" (index average {market.expiration_value:,.2f})" if market.expiration_value else "")
                       + f": {qty} {pos.side.upper()} bought @ ${float(pos.avg_price):.2f} {'paid $1 each' if won else 'expired worthless'}, "
                       + f"P&L {'+' if pnl >= 0 else '−'}${abs(pnl):.2f} after ${float(pos.fees):.2f} fees")
                decision = Decision(
                    ts=clock.now(), strategy_id=pos.strategy_id, venue="kalshi", symbol=market.ticker, action="settle", side=pos.side,
                    qty=pos.qty, price=pos.payout / pos.qty if pos.qty else None, status="settled", mode=pos.mode, why=why,
                    snapshot={"result": market.result, "expiration_value": market.expiration_value, "proxy_average": proxy,
                              "proxy_samples": samples, "entry_price": str(pos.avg_price), "qty": str(pos.qty), "payout": str(pos.payout),
                              "fees": str(pos.fees), "pnl": pnl, "entry_edge": pos.entry_edge, "entry_p_model": pos.entry_p_model, "won": won})
                with self.db.session() as s:
                    s.add(decision)
                    s.commit()
                    s.refresh(decision)
                self.bus.publish("decision", {"id": decision.id, "ts": decision.ts, "why": why, "status": "settled", "venue": "kalshi",
                                              "symbol": market.ticker, "strategy_id": pos.strategy_id, "pnl": pnl})
        summary = {"event": event.event_ticker, "checkpoints_scored": scored, "positions_settled": paid, "pnl": pnl_total,
                   "official": official, "proxy": proxy, "basis": None if (official is None or proxy is None) else proxy - official}
        # structlog reserves the name "event" for the message itself
        log.info("settlement.processed", **{("event_ticker" if k == "event" else k): (round(v, 4) if isinstance(v, float) else v) for k, v in summary.items()})
        return summary


# --------------------------------------------------------------------------- reporting


#: Reports cover this many days, so they stay fast however long the app has been running.
REPORT_WINDOW_DAYS = 30.0


def load_scored(db: Database, *, series: str | None = None, minutes: float | None = None, asset: str | None = None,
                days: float = REPORT_WINDOW_DAYS) -> list[Scored]:
    from ..db import Checkpoint

    with db.session() as s:
        query = select(Checkpoint).where(Checkpoint.outcome.is_not(None), Checkpoint.ts >= clock.now() - days * 86400)
        if series:
            query = query.where(Checkpoint.series_ticker == series)
        if minutes is not None:
            query = query.where(Checkpoint.minutes == minutes)
        if asset:
            query = query.where(Checkpoint.asset == asset)
        rows = s.exec(query).all()
    return [Scored(r.series_ticker, r.minutes, int(r.outcome), r.p_lognormal, r.p_student_t, r.p_market, r.asset,
                   r.event_ticker, r.ts + r.tau_s) for r in rows]


def load_closed_trades(db: Database, *, series: str | None = None, strategy_id: str | None = None, mode: str | None = None,
                       days: float = REPORT_WINDOW_DAYS) -> list[ClosedTrade]:
    with db.session() as s:
        query = select(Position).where(Position.venue == "kalshi", Position.status != "open", Position.closed_ts >= clock.now() - days * 86400)
        if series:
            query = query.where(Position.series_ticker == series)
        if strategy_id:
            query = query.where(Position.strategy_id == strategy_id)
        if mode:
            query = query.where(Position.mode == mode)
        rows = s.exec(query).all()
    out = []
    for p in rows:
        meta = p.meta or {}
        qty = float(meta.get("settled_qty") or p.qty or 0)
        cost = float(p.avg_price) * qty if qty else 0.0
        out.append(ClosedTrade(ts=p.closed_ts or p.opened_ts, pnl=float(p.realized_pnl), cost=cost, fees=float(p.fees), qty=qty,
                               entry_edge=p.entry_edge, won=meta.get("won"), series=p.series_ticker, symbol=p.symbol))
    return out


def load_skips(db: Database, strategy_id: str | None = None) -> dict[str, int]:
    with db.session() as s:
        query = select(SkipStat)
        if strategy_id:
            query = query.where(SkipStat.strategy_id == strategy_id)
        totals: dict[str, int] = {}
        for row in s.exec(query).all():
            totals[row.reason] = totals.get(row.reason, 0) + row.count
    return totals


def full_report(db: Database, *, series: str | None = None, model: str = "lognormal", minutes: float | None = None,
                asset: str | None = None) -> dict[str, Any]:
    """Everything the Calibration & Results page shows."""
    scored = load_scored(db, series=series, minutes=minutes, asset=asset)
    calibration = calibration_report(scored, model if model in ("lognormal", "student_t") else "lognormal")
    trades = trade_report(load_closed_trades(db, series=series), load_skips(db))
    with db.session() as s:
        settlements = s.exec(select(SettlementRow).where(SettlementRow.basis.is_not(None),
                                                          SettlementRow.close_ts >= clock.now() - REPORT_WINDOW_DAYS * 86400)).all()
        all_series = sorted({r for r in s.exec(select(SettlementRow.series_ticker)).all()})
    bases = [r.basis for r in settlements if (not series or r.series_ticker == series)]
    events = {}
    for r in settlements:
        events[r.event_ticker] = r
    basis_rows = [{"event": e, "asset": r.asset, "official": r.expiration_value, "proxy": r.proxy_value, "basis": r.basis, "ts": r.close_ts}
                  for e, r in sorted(events.items(), key=lambda kv: kv[1].close_ts)[-200:]]
    return {
        "filters": {"series": series, "model": model, "minutes": minutes, "asset": asset, "window_days": REPORT_WINDOW_DAYS},
        "series": all_series,
        "calibration": calibration,
        "trades": trades,
        "verdict": verdict(calibration, trades, calibration["model"]),
        "basis": {
            "n": len(basis_rows),
            "mean": sum(r["basis"] for r in basis_rows) / len(basis_rows) if basis_rows else None,
            "mean_abs": sum(abs(r["basis"]) for r in basis_rows) / len(basis_rows) if basis_rows else None,
            "max_abs": max((abs(b) for b in bases), default=None),
            "rows": basis_rows[-60:],
        },
    }
