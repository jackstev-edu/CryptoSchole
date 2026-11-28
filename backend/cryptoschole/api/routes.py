"""REST API: queries and commands for the dashboard.

There is deliberately no endpoint that enables live trading: none exists in the engine.
Secrets never leave the backend; Settings only reports whether a key is configured.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import or_
from sqlmodel import select

from .. import clock
from ..db import BacktestRun, Decision, EquityPoint, Fill, Position, ReplicatorPoint, Settlement, VolPoint
from ..engine.engine import STRATEGY_TYPES
from ..evaluation.settlement import full_report
from ..pricing import binary
from ..pricing.kelly import edge_after_costs
from ..safety import KillSwitchEngaged
from ..settings import SECTIONS, deep_merge

router = APIRouter()


def rt(request: Request) -> Any:
    return request.app.state.runtime


def jsonable(value: Any) -> Any:
    """Recursively convert rows / Decimals / non-finite floats into JSON-safe values."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if hasattr(value, "model_dump"):
        return jsonable(value.model_dump())
    if hasattr(value, "as_dict"):
        return jsonable(value.as_dict())
    return value


def _f(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


# --------------------------------------------------------------------------- health + overview


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    return jsonable(rt(request).health())


def _positions(r: Any, status: str | None = "open", limit: int | None = None) -> list[dict[str, Any]]:
    out = []
    for pos in r.portfolio.positions(status=status, limit=limit):
        market = r.kalshi.find(pos.symbol)
        mark = r.engine.mark(pos) if pos.status == "open" else None
        value = None if mark is None else float(mark * pos.qty)
        out.append({
            "id": pos.id, "symbol": pos.symbol, "event": pos.event_ticker, "series": pos.series_ticker, "asset": pos.asset, "side": pos.side,
            "strategy_id": pos.strategy_id, "mode": pos.mode, "qty": float(pos.qty), "avg_price": float(pos.avg_price), "cost": float(pos.cost),
            "fees": float(pos.fees), "realized_pnl": float(pos.realized_pnl), "status": pos.status, "opened_ts": pos.opened_ts,
            "closed_ts": pos.closed_ts, "close_ts": pos.close_ts, "entry_edge": pos.entry_edge, "entry_p_model": pos.entry_p_model,
            "mark": _f(mark), "value": value, "unrealized": None if value is None else value - float(pos.cost),
            "payout": _f(pos.payout), "won": (pos.meta or {}).get("won"), "settled_qty": (pos.meta or {}).get("settled_qty"),
            "subtitle": market.subtitle if market else "", "strike": market.strike if market else None,
        })
    return out


def _decision_row(d: Decision, *, full: bool = False) -> dict[str, Any]:
    row = {"id": d.id, "ts": d.ts, "strategy_id": d.strategy_id, "venue": d.venue, "symbol": d.symbol, "action": d.action, "side": d.side,
           "qty": _f(d.qty), "price": _f(d.price), "status": d.status, "mode": d.mode, "why": d.why}
    if full:
        row["snapshot"] = d.snapshot
        row["risk"] = d.risk
    return row


def _fill_row(f: Fill) -> dict[str, Any]:
    return {"id": f.id, "ts": f.ts, "venue": f.venue, "mode": f.mode, "symbol": f.symbol, "side": f.side, "action": f.action, "qty": float(f.qty),
            "price": float(f.price), "fee": float(f.fee), "liquidity": f.liquidity, "strategy_id": f.strategy_id, "decision_id": f.decision_id}


def _news_row(n: Any) -> dict[str, Any]:
    return {"id": n.id, "title": n.title, "source": n.source, "link": n.link, "published_ts": n.published_ts, "tags": n.tags or [], "sentiment": n.sentiment}


@router.get("/state")
async def state(request: Request) -> dict[str, Any]:
    """Everything the Overview page and the top bar need, in one call."""
    r = rt(request)
    equity = r.engine.equity()
    kalshi = r.portfolio.summary(r.engine.mark)
    with r.db.session() as s:
        decisions = s.exec(select(Decision).order_by(Decision.id.desc()).limit(12)).all()
        fills = s.exec(select(Fill).where(Fill.venue == "kalshi").order_by(Fill.id.desc()).limit(10)).all()
    day_pnl = r.engine.day_pnl()
    return jsonable({
        "health": r.health(),
        "equity": equity,
        "day_pnl": day_pnl,
        "kalshi": kalshi.__dict__,
        "spot": r.spot.status(),
        "vol": r.vol.status(),
        "positions": _positions(r),
        "strategies": [r.engine.describe(sid) for sid in r.engine.strategies],
        "kraken": {"engine": r.kraken.venue.name, "ready": r.kraken.venue.ready, "error": r.kraken.error,
                   "spot_equity": r.kraken.spot_equity(), "futures_equity": r.kraken.futures_equity(),
                   "balances": r.kraken.balances, "positions": r.kraken.positions},
        "risk": r.risk.status(),
        "decisions": [_decision_row(d) for d in decisions],
        "fills": [_fill_row(f) for f in fills],
        "news": [_news_row(n) for n in r.news.list(limit=8)],
        "next_events": _events(r)[:6],
    })


@router.get("/equity")
async def equity_history(request: Request, hours: float = Query(24.0, gt=0, le=24 * 30)) -> dict[str, Any]:
    r = rt(request)
    rows = r.portfolio.equity_history(clock.now() - hours * 3600)
    series: dict[str, list[list[float]]] = {}
    for row in rows:
        series.setdefault(row.venue, []).append([row.ts, row.equity])
    current = r.engine.equity()
    now = clock.now()
    for venue, value in current.items():
        if value.get("equity") is not None:
            series.setdefault(venue, []).append([now, float(value["equity"])])
    return jsonable({"series": series, "start": {k: v.get("start") for k, v in current.items()}})


# --------------------------------------------------------------------------- engine controls


@router.post("/engine/start")
async def engine_start(request: Request) -> dict[str, Any]:
    try:
        rt(request).engine.set_running(True)
    except KillSwitchEngaged as exc:
        raise HTTPException(409, str(exc)) from exc
    return rt(request).engine.summary()


@router.post("/engine/stop")
async def engine_stop(request: Request) -> dict[str, Any]:
    rt(request).engine.set_running(False)
    return rt(request).engine.summary()


class KillBody(BaseModel):
    reason: str = Field("manual (dashboard)", max_length=200)


@router.post("/kill")
async def kill(request: Request, body: KillBody | None = None) -> dict[str, Any]:
    """Global kill switch: cancel all paper/demo orders, stop every strategy, latch until re-armed."""
    return await rt(request).engine.kill((body or KillBody()).reason)


@router.post("/kill/rearm")
async def rearm(request: Request) -> dict[str, Any]:
    rt(request).engine.rearm()
    return rt(request).engine.summary()


# --------------------------------------------------------------------------- market data


@router.get("/spot/{asset}/history")
async def spot_history(request: Request, asset: str, seconds: int = Query(3600, ge=60, le=3 * 3600), points: int = Query(600, ge=10, le=3600)) -> dict[str, Any]:
    r = rt(request)
    samples = r.spot.recent(asset.upper(), seconds)
    step = max(1, len(samples) // points)
    return {"asset": asset.upper(), "points": [[ts, price] for ts, price in samples[::step]], "price": r.spot.price(asset.upper())}


@router.get("/spot/{asset}/bars")
async def spot_bars(request: Request, asset: str, n: int = Query(360, ge=10, le=1500)) -> dict[str, Any]:
    bars = rt(request).spot.recent_bars(asset.upper(), n)
    return {"asset": asset.upper(), "bars": [{"time": b.ts, "open": b.open, "high": b.high, "low": b.low, "close": b.close} for b in bars]}


@router.get("/vol/{asset}/history")
async def vol_history(request: Request, asset: str, hours: float = Query(12.0, gt=0, le=24 * 14)) -> dict[str, Any]:
    r = rt(request)
    with r.db.session() as s:
        rows = s.exec(select(VolPoint).where(VolPoint.asset == asset.upper(), VolPoint.ts >= clock.now() - hours * 3600).order_by(VolPoint.ts)).all()
    step = max(1, len(rows) // 600)
    return jsonable({"asset": asset.upper(), "points": [row.model_dump() for row in rows[::step]], "now": r.vol.status().get(asset.upper())})


# --------------------------------------------------------------------------- Kalshi desk


def _events(r: Any) -> list[dict[str, Any]]:
    now = clock.now()
    out = []
    for pool, state_name in ((r.kalshi.events, "open"), (r.kalshi.closed, "awaiting_result")):
        for event in pool.values():
            tracked = [m for m in event.markets.values() if m.tracked]
            out.append({
                "event_ticker": event.event_ticker, "series": event.series_ticker, "asset": event.asset, "kind": event.kind,
                "title": event.title, "close_ts": event.close_ts, "tau_s": event.close_ts - now, "state": state_name,
                "markets": len(event.markets), "tracked": len(tracked), "label": f"{event.asset} · {_kind_label(event.kind)} · {clock.ny_label(event.close_ts)}",
            })
    # default ordering: open first, soonest expiry first, BTC above/below (the hourly) before the rest
    kind_rank = {"above": 0, "updown": 1, "range": 2}
    out.sort(key=lambda e: (e["state"] != "open", e["close_ts"], e["asset"] != "BTC", kind_rank.get(e["kind"], 9)))
    return out


def _kind_label(kind: str) -> str:
    return {"above": "above / below", "range": "range", "updown": "15-min up / down"}.get(kind, kind)


@router.get("/kalshi/events")
async def kalshi_events(request: Request) -> dict[str, Any]:
    r = rt(request)
    events = _events(r)
    default = next((e["event_ticker"] for e in events if e["asset"] == "BTC" and e["kind"] == "above" and e["state"] == "open"), None)
    return jsonable({"events": events, "default": default or (events[0]["event_ticker"] if events else None), "status": r.kalshi.status()})


def _edge_params(r: Any) -> dict[str, Any]:
    """Thresholds the ladder uses to draw signal chips: those of the first Kalshi-edge strategy."""
    for sid, strategy in r.engine.strategies.items():
        if strategy.type == "kalshi_edge":
            p = strategy.params
            return {"strategy_id": sid, "status": r.engine.status.get(sid), "min_edge": p.min_edge, "slippage_buffer": p.slippage_buffer, "model": p.model,
                    "min_tau_seconds": p.min_tau_seconds, "max_tau_seconds": p.max_tau_seconds}
    return {"strategy_id": None, "status": None, "min_edge": 0.03, "slippage_buffer": 0.005, "model": r.config.app.pricing.model,
            "min_tau_seconds": 90.0, "max_tau_seconds": 3300.0}


@router.get("/kalshi/events/{event_ticker}/ladder")
async def kalshi_ladder(request: Request, event_ticker: str, model: str | None = None) -> dict[str, Any]:
    """Strike ladder: market vs model for every tracked strike, plus the model curve for the hero chart."""
    r = rt(request)
    event = r.kalshi.events.get(event_ticker) or r.kalshi.closed.get(event_ticker)
    if event is None:
        raise HTTPException(404, f"event {event_ticker} is not being tracked (it may have settled)")
    params = _edge_params(r)
    model = model if model in ("lognormal", "student_t", "market") else params["model"]
    now = clock.now()
    held: dict[str, list[Any]] = {}
    for pos in r.portfolio.positions():
        held.setdefault(pos.symbol, []).append(pos)

    rows = []
    header: dict[str, Any] = {}
    for market in sorted((m for m in event.markets.values() if m.tracked), key=lambda m: (m.strike or 0.0)):
        quote = r.pricing.quote(market, now)
        yes_bid, yes_ask = market.best("yes")
        no_bid, no_ask = market.best("no")
        row: dict[str, Any] = {
            "ticker": market.ticker, "kind": market.kind, "strike_type": market.strike_type, "strike": market.strike, "floor": market.floor_strike,
            "cap": market.cap_strike, "label": market.subtitle or market.title, "yes_bid": _f(yes_bid), "yes_ask": _f(yes_ask), "no_bid": _f(no_bid),
            "no_ask": _f(no_ask), "mid": market.mid(), "volume": market.volume, "open_interest": market.open_interest, "status": market.status,
            "result": market.result, "depth_yes": float(market.book.best_ask_size("yes")) if market.book else float(market.yes_ask_size),
            "depth_no": float(market.book.best_ask_size("no")) if market.book else float(market.yes_bid_size),
            "book_age": None if market.book is None else now - market.book.ts,
            "position": [{"side": p.side, "qty": float(p.qty), "avg_price": float(p.avg_price)} for p in held.get(market.ticker, [])],
        }
        if quote is not None:
            p_model = quote.p(model)
            row.update({"p_lognormal": quote.p("lognormal"), "p_student_t": quote.p("student_t"), "p_model": p_model, "strike_state": quote.strike_state,
                        "delta": quote.greeks.delta if quote.greeks else None, "gamma": quote.greeks.gamma if quote.greeks else None,
                        "vega": quote.greeks.vega if quote.greeks else None})
            edges = {}
            if p_model is not None:
                for side, ask in (("yes", yes_ask), ("no", no_ask)):
                    if ask is not None and 0 < ask < 1:
                        edges[side] = edge_after_costs(side, p_model, ask, fees=market.fees, count=10, slippage_buffer=params["slippage_buffer"])
            row["edge_yes"] = edges["yes"].edge if "yes" in edges else None
            row["edge_no"] = edges["no"].edge if "no" in edges else None
            row["fee_yes"] = edges["yes"].fee_per_contract if "yes" in edges else None
            best = max(edges.values(), key=lambda e: e.edge) if edges else None
            signal, reason = "none", ""
            if model == "market":
                reason = "the market-mid baseline never disagrees with the market"
            elif best is None:
                reason = "no ask to trade against"
            elif not market.is_open:
                reason = "market closed"
            elif quote.strike_state != "known":
                reason = "strike not published yet"
            elif quote.tau_s < params["min_tau_seconds"]:
                reason = "too close to expiry"
            elif quote.tau_s > params["max_tau_seconds"]:
                reason = "too far from expiry"
            elif best.edge >= params["min_edge"]:
                signal = f"buy_{best.side}"
                reason = f"model {best.p_model:.2f} vs ask {best.price:.2f}, fee {best.fee_per_contract * 100:.1f}¢ → edge {best.edge * 100:.1f}¢"
            else:
                reason = f"best edge {best.edge * 100:.1f}¢ is below the {params['min_edge'] * 100:.0f}¢ minimum"
            row.update({"signal": signal, "signal_reason": reason, "best_edge": best.edge if best else None, "best_side": best.side if best else None})
            if not header:
                header = {"spot": quote.spot, "spot_age": quote.spot_age, "sigma": quote.vol.as_dict(), "tau_s": quote.tau_s, "window_s": quote.window_s,
                          "obs_mean": quote.obs_mean, "obs_seconds": quote.obs_seconds}
        rows.append(row)

    spot = header.get("spot") or r.spot.last_price(event.asset)
    tau = event.close_ts - now
    sigma = (header.get("sigma") or {}).get("sigma") or r.vol.sigma(event.asset, max(tau, 0)).sigma
    sigma_move = spot * sigma * math.sqrt(max(tau, 0.0) / clock.SECONDS_PER_YEAR) if spot else None

    curve = []
    strikes = [row["strike"] for row in rows if row["strike"] is not None and row["kind"] == "above"]
    if spot and len(strikes) >= 2 and tau > 0:
        lo, hi = min(strikes), max(strikes)
        sample = next(m for m in event.markets.values() if m.tracked)
        spec = r.pricing.spec_for(sample)
        cfg = r.config.app.pricing
        obs = header.get("obs_mean")
        for i in range(61):
            k = lo + (hi - lo) * i / 60
            kwargs = {"r": cfg.r, "obs_mean": obs, "spec": spec}
            curve.append({"strike": k, "p_lognormal": binary.prob_above(spot, k, sigma, tau, **kwargs),
                          "p_student_t": binary.prob_above(spot, k, sigma, tau, model="student_t", nu=cfg.student_t_nu, **kwargs)})

    info = r.kalshi.series.get(event.series_ticker) or {}
    return jsonable({
        "event": {"event_ticker": event.event_ticker, "series": event.series_ticker, "asset": event.asset, "kind": event.kind, "title": event.title,
                  "close_ts": event.close_ts, "tau_s": tau, "label": f"{event.asset} · {_kind_label(event.kind)} · {clock.ny_label(event.close_ts)}",
                  "state": "open" if event_ticker in r.kalshi.events else "awaiting_result",
                  "settlement": next((m.settlement for m in event.markets.values()), {}),
                  "fee_type": info.get("fee_type"), "fee_multiplier": info.get("fee_multiplier")},
        "model": model, "params": params, "spot": spot, "sigma": header.get("sigma"), "sigma_move": sigma_move, "header": header,
        "rows": rows, "curve": curve, "ts": now,
    })


@router.get("/kalshi/positions")
async def kalshi_positions(request: Request, status: str = "open", limit: int = Query(200, ge=1, le=1000)) -> dict[str, Any]:
    r = rt(request)
    return jsonable({"positions": _positions(r, None if status == "all" else status, limit), "summary": r.portfolio.summary(r.engine.mark).__dict__})


@router.get("/kalshi/trades")
async def kalshi_trades(request: Request, limit: int = Query(100, ge=1, le=500), event: str | None = None) -> dict[str, Any]:
    """Would-be trade blotter: Kalshi fills with the one-line reason from their decision."""
    r = rt(request)
    with r.db.session() as s:
        query = select(Fill).where(Fill.venue == "kalshi").order_by(Fill.id.desc())
        if event:
            query = query.where(Fill.symbol.startswith(event))
        fills = list(s.exec(query.limit(limit)).all())
        ids = [f.decision_id for f in fills if f.decision_id]
        whys = {d.id: d for d in s.exec(select(Decision).where(Decision.id.in_(ids))).all()} if ids else {}
    rows = []
    for f in fills:
        row = _fill_row(f)
        decision = whys.get(f.decision_id)
        row["why"] = decision.why if decision else ""
        row["edge"] = (decision.snapshot or {}).get("edge") if decision else None
        row["p_model"] = (decision.snapshot or {}).get("p_side") if decision else None
        rows.append(row)
    return jsonable({"trades": rows})


@router.get("/kalshi/settlements")
async def kalshi_settlements(request: Request, limit: int = Query(40, ge=1, le=200)) -> dict[str, Any]:
    """Settled-results history, one row per event: official value, our proxy, and what we made."""
    r = rt(request)
    with r.db.session() as s:
        rows = s.exec(select(Settlement).order_by(Settlement.close_ts.desc()).limit(limit * 40)).all()
        positions = s.exec(select(Position).where(Position.venue == "kalshi", Position.status == "settled")).all()
    pnl: dict[str, dict[str, float]] = {}
    for p in positions:
        agg = pnl.setdefault(p.event_ticker, {"pnl": 0.0, "trades": 0, "won": 0})
        agg["pnl"] += float(p.realized_pnl)
        agg["trades"] += 1
        agg["won"] += 1 if (p.meta or {}).get("won") else 0
    events: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = events.setdefault(row.event_ticker, {
            "event": row.event_ticker, "series": row.series_ticker, "asset": row.asset, "close_ts": row.close_ts, "official": row.expiration_value,
            "proxy": row.proxy_value, "basis": row.basis, "markets": 0, "yes": 0})
        entry["markets"] += 1
        entry["yes"] += 1 if row.result == "yes" else 0
    out = sorted(events.values(), key=lambda e: -e["close_ts"])[:limit]
    for entry in out:
        entry.update(pnl.get(entry["event"], {"pnl": 0.0, "trades": 0, "won": 0}))
    return jsonable({"settlements": out})


# --------------------------------------------------------------------------- Kraken desk


@router.get("/kraken")
async def kraken(request: Request) -> dict[str, Any]:
    r = rt(request)
    status = r.kraken.status()
    status["prices"] = {a: r.spot.last_price(a) for a in r.config.app.assets}
    status["pairs"] = r.config.app.kraken.pairs
    status["futures_symbols"] = r.config.app.kraken.futures_symbols
    return jsonable(status)


@router.get("/kraken/fills")
async def kraken_fills(request: Request, limit: int = Query(200, ge=1, le=1000), since: float | None = None) -> dict[str, Any]:
    r = rt(request)
    with r.db.session() as s:
        query = select(Fill).where(Fill.venue != "kalshi").order_by(Fill.id.desc())
        if since is not None:
            query = query.where(Fill.ts >= since)
        fills = list(s.exec(query.limit(limit)).all())
    return jsonable({"fills": [_fill_row(f) for f in fills]})


@router.get("/replicator/{strategy_id}/series")
async def replicator_series(request: Request, strategy_id: str, hours: float = Query(24.0, gt=0, le=24 * 30)) -> dict[str, Any]:
    r = rt(request)
    if strategy_id not in r.engine.strategies:
        raise HTTPException(404, "unknown strategy")
    with r.db.session() as s:
        rows = s.exec(select(ReplicatorPoint).where(ReplicatorPoint.strategy_id == strategy_id, ReplicatorPoint.ts >= clock.now() - hours * 3600)
                      .order_by(ReplicatorPoint.ts)).all()
    step = max(1, len(rows) // 800)
    return jsonable({"points": [row.model_dump(exclude={"id", "strategy_id"}) for row in rows[::step]], "strategy": r.engine.describe(strategy_id)})


# --------------------------------------------------------------------------- strategies


class StrategyBody(BaseModel):
    type: str | None = None
    name: str | None = Field(None, max_length=80)
    params: dict[str, Any] | None = None
    start: bool = False


def _validation(exc: ValidationError) -> HTTPException:
    """Field-level errors the form can show inline."""
    return HTTPException(422, detail=[{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()])


@router.get("/strategies")
async def strategies(request: Request) -> dict[str, Any]:
    r = rt(request)
    return jsonable({"strategies": [r.engine.describe(sid) for sid in r.engine.strategies],
                     "types": [cls.schema() for cls in STRATEGY_TYPES.values()], "engine": r.engine.summary()})


@router.post("/strategies")
async def create_strategy(request: Request, body: StrategyBody) -> dict[str, Any]:
    r = rt(request)
    if not body.type:
        raise HTTPException(422, detail=[{"field": "type", "message": "choose a strategy type"}])
    try:
        strategy = r.engine.create_strategy(body.type, body.name or "", body.params or {})
        if body.start:
            r.engine.start_strategy(strategy.id)
    except ValidationError as exc:
        raise _validation(exc) from exc
    except KillSwitchEngaged as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=[{"field": "type", "message": str(exc)}]) from exc
    return jsonable(r.engine.describe(strategy.id))


@router.put("/strategies/{strategy_id}")
async def update_strategy(request: Request, strategy_id: str, body: StrategyBody) -> dict[str, Any]:
    r = rt(request)
    try:
        r.engine.update_strategy(strategy_id, name=body.name, params=body.params)
    except KeyError as exc:
        raise HTTPException(404, "unknown strategy") from exc
    except ValidationError as exc:
        raise _validation(exc) from exc
    return jsonable(r.engine.describe(strategy_id))


@router.delete("/strategies/{strategy_id}")
async def delete_strategy(request: Request, strategy_id: str) -> dict[str, Any]:
    try:
        await rt(request).engine.delete_strategy(strategy_id)
    except KeyError as exc:
        raise HTTPException(404, "unknown strategy") from exc
    return {"deleted": strategy_id}


@router.post("/strategies/{strategy_id}/{action}")
async def strategy_action(request: Request, strategy_id: str, action: str) -> dict[str, Any]:
    r = rt(request)
    try:
        if action == "start":
            r.engine.start_strategy(strategy_id)
        elif action == "pause":
            r.engine.pause_strategy(strategy_id, "paused from the dashboard")
        elif action == "stop":
            await r.engine.stop_strategy(strategy_id)
        else:
            raise HTTPException(404, "unknown action")
    except KeyError as exc:
        raise HTTPException(404, "unknown strategy") from exc
    except KillSwitchEngaged as exc:
        raise HTTPException(409, str(exc)) from exc
    return jsonable(r.engine.describe(strategy_id))


# --------------------------------------------------------------------------- results


@router.get("/calibration")
async def calibration(request: Request, series: str | None = None, model: str = "lognormal", minutes: float | None = None, asset: str | None = None) -> dict[str, Any]:
    r = rt(request)
    report = full_report(r.db, series=series or None, model=model, minutes=minutes, asset=asset or None)
    report["checkpoint_marks"] = sorted(r.config.app.kalshi.checkpoints_minutes, reverse=True)
    report["pending_checkpoints"] = len(r.checkpoints.open_tickers())
    return jsonable(report)


@router.get("/decisions")
async def decisions(request: Request, q: str | None = None, venue: str | None = None, status: str | None = None, strategy: str | None = None,
                    action: str | None = None, limit: int = Query(100, ge=1, le=500), before_id: int | None = None) -> dict[str, Any]:
    """Searchable audit trail. Each row carries its full input snapshot and the risk verdict."""
    r = rt(request)
    with r.db.session() as s:
        query = select(Decision).order_by(Decision.id.desc())
        if q:
            like = f"%{q.strip()}%"
            query = query.where(or_(Decision.why.ilike(like), Decision.symbol.ilike(like), Decision.strategy_id.ilike(like)))
        if venue:
            query = query.where(Decision.venue == venue)
        if status:
            query = query.where(Decision.status == status)
        if strategy:
            query = query.where(Decision.strategy_id == strategy)
        if action:
            query = query.where(Decision.action == action)
        if before_id:
            query = query.where(Decision.id < before_id)
        rows = list(s.exec(query.limit(limit)).all())
    return jsonable({"decisions": [_decision_row(d, full=True) for d in rows], "next_before_id": rows[-1].id if len(rows) == limit else None})


@router.get("/news")
async def news(request: Request, tag: str | None = None, source: str | None = None, limit: int = Query(100, ge=1, le=300)) -> dict[str, Any]:
    r = rt(request)
    rows = r.news.list(tag=tag or None, source=source or None, limit=limit)
    return jsonable({"news": [_news_row(n) for n in rows], "status": r.news.status(), "tags": sorted(r.config.news.coin_keywords)})


# --------------------------------------------------------------------------- lab


@router.get("/lab/live")
async def lab_live(request: Request, asset: str = "BTC") -> dict[str, Any]:
    """Current live inputs for the Black–Scholes Lab's 'load live inputs' toggle."""
    r = rt(request)
    asset = asset.upper()
    spot = r.spot.price(asset) or r.spot.last_price(asset)
    now = clock.now()
    nxt = next((e for e in sorted(r.kalshi.events.values(), key=lambda e: e.close_ts) if e.asset == asset and e.kind == "above"), None)
    tau = (nxt.close_ts - now) if nxt else 3600.0
    blend = r.vol.sigma(asset, max(tau, 0))
    strike = None
    if nxt and spot:
        strikes = [m.floor_strike for m in nxt.markets.values() if m.floor_strike]
        strike = min(strikes, key=lambda k: abs(k - spot)) if strikes else None
    return jsonable({"asset": asset, "spot": spot, "strike": strike or (round(spot / 100) * 100 if spot else None), "tau_seconds": tau,
                     "sigma": blend.sigma, "sigma_detail": blend.as_dict(), "dvol": r.vol.implied(asset), "r": r.config.app.pricing.r,
                     "event": nxt.event_ticker if nxt else None, "window_seconds": r.config.app.pricing.averaging_window_seconds})


# --------------------------------------------------------------------------- settings


@router.get("/settings")
async def get_settings(request: Request) -> dict[str, Any]:
    r = rt(request)
    return jsonable({
        "app": r.config.app.model_dump(mode="json"),
        "risk": r.config.risk.model_dump(mode="json"),
        "news": r.config.news.model_dump(mode="json"),
        "schemas": {name: SECTIONS[name].model_json_schema() for name in ("app", "risk", "news")},
        "errors": r.config.errors,
        "keys": r.env.keys_status(),  # booleans only; values never leave the backend
        "kalshi": {"mode": r.kalshi_adapter.mode, "demo_available": r.kalshi_demo_http is not None, "demo_error": r.demo_error},
        "kraken": {"engine": r.kraken.venue.name, "version": getattr(r.kraken.venue, "version", None), "workspace": r.config.app.kraken.workspace},
        "news_status": r.news.status(),
        "kalshi_series": r.kalshi.status()["series"],
        "paper_only": True,
    })


@router.put("/settings/{section}")
async def put_settings(request: Request, section: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Merge ``patch`` into a config section, validate, persist to YAML and apply without a restart."""
    r = rt(request)
    if section not in ("app", "risk", "news"):
        raise HTTPException(404, "unknown settings section")
    current = r.config.get(section).model_dump(mode="json")
    try:
        r.config.update(section, deep_merge(current, patch))
    except ValidationError as exc:
        raise _validation(exc) from exc
    note = None
    if section == "app":
        mode = r.apply_kalshi_mode()
        if r.config.app.kalshi.mode == "demo" and mode != "demo":
            note = "Demo mode needs a Kalshi DEMO key in .env; staying in shadow mode."
        r.portfolio.bankroll = Decimal(str(r.config.app.kalshi.bankroll_usd))
    return jsonable({"section": section, "value": r.config.get(section).model_dump(mode="json"), "note": note})


class ResetBody(BaseModel):
    which: str = Field("all", pattern="^(kalshi|spot|futures|all)$")


@router.post("/paper/reset")
async def paper_reset(request: Request, body: ResetBody) -> dict[str, Any]:
    """Start a paper account over. Calibration history (checkpoints, settlements) is kept."""
    r = rt(request)
    done = []
    if body.which in ("kalshi", "all"):
        with r.db.session() as s:
            from ..db import RestingOrder

            for model, cond in ((Position, Position.venue == "kalshi"), (Fill, Fill.venue == "kalshi"), (RestingOrder, RestingOrder.venue == "kalshi"),
                                (EquityPoint, EquityPoint.venue.in_(("kalshi", "total")))):
                for row in s.exec(select(model).where(cond)).all():
                    s.delete(row)
            s.commit()
        done.append("kalshi")
    for which in ("spot", "futures"):
        if body.which in (which, "all"):
            try:
                await r.kraken.reset(which)
                done.append(which)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(502, f"could not reset the Kraken {which} paper account: {exc}") from exc
    r.engine._log("system", "info", f"Paper account reset: {', '.join(done)}", action="reset")
    return {"reset": done}


# --------------------------------------------------------------------------- backtest


class BacktestBody(BaseModel):
    kind: str = Field("kalshi_edge", pattern="^(kalshi_edge|replicator)$")
    params: dict[str, Any] = {}
    series: str = Field("KXBTCD", pattern=r"^[A-Z0-9]{2,20}$")
    events: int = Field(4, ge=1, le=12)
    strikes_per_event: int = Field(6, ge=2, le=12)
    hours: float = Field(10.0, gt=0, le=12)
    depth: float = Field(100.0, gt=0, le=10000)


@router.post("/backtest")
async def run_backtest(request: Request, body: BacktestBody) -> dict[str, Any]:
    from ..backtest.runner import launch

    r = rt(request)
    cls = STRATEGY_TYPES[body.kind]
    try:
        params = cls.Params.model_validate(body.params or {}).model_dump(mode="json")
    except ValidationError as exc:
        raise _validation(exc) from exc
    run_id = await launch(r, {**body.model_dump(), "params": params})
    return {"id": run_id, "status": "running"}


@router.get("/backtest")
async def list_backtests(request: Request, limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    r = rt(request)
    with r.db.session() as s:
        rows = s.exec(select(BacktestRun).order_by(BacktestRun.id.desc()).limit(limit)).all()
    return jsonable({"runs": [{"id": row.id, "ts": row.ts, "params": row.params, "status": (row.result or {}).get("status", "running"),
                               "summary": (row.result or {}).get("summary")} for row in rows]})


@router.get("/backtest/{run_id}")
async def get_backtest(request: Request, run_id: int) -> dict[str, Any]:
    r = rt(request)
    with r.db.session() as s:
        row = s.get(BacktestRun, run_id)
    if row is None:
        raise HTTPException(404, "unknown backtest")
    return jsonable({"id": row.id, "ts": row.ts, "params": row.params, **(row.result or {"status": "running"})})
