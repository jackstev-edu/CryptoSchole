"""The trading engine: runs strategies, routes every order through risk, records every decision.

    strategy.on_tick → OrderIntent → RiskManager.check → execution adapter → ledger → strategy.on_fill

Nothing here can reach a live venue: Kalshi orders go to the shadow adapter (or the demo
exchange), Kraken orders to the kraken-cli paper engine (or the built-in simulator).
"""

from __future__ import annotations

import asyncio
import math
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlmodel import select

from .. import clock
from ..bus import EventBus
from ..db import Database, Decision, ReplicatorPoint, SkipStat, StrategyRow
from ..evaluation.checkpoints import CheckpointRecorder
from ..execution.kalshi_shadow import ExecResult
from ..pricing.vol import VolBlend
from ..safety import LiveTradingForbidden, SafetyViolation
from ..services.kalshi_data import KalshiData, MarketState
from ..services.kraken_account import KrakenAccount
from ..services.pricing import ModelQuote, PricingService
from ..settings import ConfigStore, StrategySeed
from .portfolio import Portfolio
from .risk import RiskManager, RiskState
from .strategies.base import KALSHI, KRAKEN_FUTURES, KRAKEN_SPOT, FillEvent, OrderIntent, Strategy, event_key
from .strategies.delta_hedge import DeltaHedgeStrategy
from .strategies.kalshi_edge import KalshiEdgeStrategy
from .strategies.replicator import ReplicatorStrategy

log = structlog.get_logger(__name__)

STRATEGY_TYPES: dict[str, type[Strategy]] = {
    cls.type: cls for cls in (KalshiEdgeStrategy, ReplicatorStrategy, DeltaHedgeStrategy)
}
ENGINE_KEY = "engine_running"


class LiveContext:
    """The live implementation of the strategy ``Context`` protocol."""

    def __init__(self, engine: Engine) -> None:
        self.e = engine
        self._quotes: dict[str, ModelQuote | None] = {}
        self._markets: list[MarketState] | None = None
        self._event_usd: dict[str, float] | None = None

    def begin_tick(self) -> None:
        self._quotes.clear()
        self._markets = None
        self._event_usd = None

    def now(self) -> float:
        return clock.now()

    def spot(self, asset: str) -> float | None:
        return self.e.spot.price(asset)

    def spot_age(self, asset: str) -> float | None:
        return self.e.spot.age(asset)

    def sigma(self, asset: str, tau_seconds: float) -> VolBlend:
        return self.e.vol.sigma(asset, tau_seconds)

    def implied_vol(self, asset: str) -> float | None:
        return self.e.vol.implied(asset)

    def vol_age(self, asset: str) -> float | None:
        return self.e.vol.age(asset)

    def markets(self) -> list[MarketState]:
        if self._markets is None:
            self._markets = [m for m in self.e.kalshi.tracked_markets() if m.is_open]
        return self._markets

    def quote(self, market: MarketState) -> ModelQuote | None:
        if market.ticker not in self._quotes:
            self._quotes[market.ticker] = self.e.pricing.quote(market)
        return self._quotes[market.ticker]

    def kalshi_positions(self, strategy_id: str | None = None) -> list[Any]:
        return self.e.portfolio.positions(strategy_id=strategy_id)

    def kalshi_cash(self) -> float:
        return float(self.e.portfolio.cash())

    def kalshi_event_headroom(self, market: MarketState) -> float:
        """Dollars this market's event (one coin, one settlement time) can still take under the risk cap."""
        limit = self.e.config.risk.kalshi.max_exposure_per_event_usd
        key = event_key(market.asset, market.close_ts)
        if limit is None or key is None:
            return math.inf
        if self._event_usd is None:
            self._event_usd = self.e.event_exposure()[0]
        return max(limit - self._event_usd.get(key, 0.0), 0.0)

    def kalshi_delta(self, asset: str, ignore_last_seconds: float = 0.0, max_gamma_usd_per_pct: float | None = None) -> float:
        """Net delta of open Kalshi positions in coins: Σ ± qty × binary delta.

        Positions too close to expiry, or whose delta would swing by more than
        ``max_gamma_usd_per_pct`` dollars on a 1% move in the coin, are left out: a hedge
        cannot keep up with them and only pays fees trying.
        """
        total = 0.0
        now = clock.now()
        for pos in self.e.portfolio.positions():
            if pos.asset != asset:
                continue
            market = self.e.kalshi.find(pos.symbol)
            if market is None or not market.is_open or market.close_ts - now <= ignore_last_seconds:
                continue
            quote = self.quote(market)
            if quote is None or quote.greeks is None:
                continue
            if max_gamma_usd_per_pct is not None:
                swing = abs(float(pos.qty) * quote.greeks.gamma) * quote.spot * quote.spot * 0.01
                if swing > max_gamma_usd_per_pct:
                    continue
            total += float(pos.qty) * quote.greeks.delta * (1.0 if pos.side == "yes" else -1.0)
        return total

    def futures_position(self, symbol: str) -> float:
        return self.e.kraken.futures_position(symbol)

    def futures_min_size(self, symbol: str) -> float:
        return self.e.kraken.min_size(symbol)

    def kraken_pair(self, asset: str) -> str:
        return self.e.config.app.kraken.pairs.get(asset, f"{asset}USD")

    def futures_symbol(self, asset: str) -> str:
        return self.e.config.app.kraken.futures_symbols.get(asset, f"PF_{asset}USD")

    def spot_fee_rate(self) -> float:
        return float(self.e.kraken.spot_status.get("fee_rate") or 0.0026)

    def skip(self, strategy_id: str, reason: str, key: str = "") -> None:
        self.e.note_skip(strategy_id, reason, key)


class Engine:
    def __init__(self, *, config: ConfigStore, bus: EventBus, db: Database, spot: Any, vol: Any, kalshi: KalshiData,
                 pricing: PricingService, portfolio: Portfolio, risk: RiskManager, kalshi_adapter: Any, kraken: KrakenAccount,
                 checkpoints: CheckpointRecorder | None = None) -> None:
        self.config = config
        self.bus = bus
        self.db = db
        self.spot = spot
        self.vol = vol
        self.kalshi = kalshi
        self.pricing = pricing
        self.portfolio = portfolio
        self.risk = risk
        self.kalshi_adapter = kalshi_adapter
        self.kraken = kraken
        self.checkpoints = checkpoints
        self.ctx = LiveContext(self)
        self.strategies: dict[str, Strategy] = {}
        self.status: dict[str, str] = {}
        self.status_note: dict[str, str] = {}
        saved = db.get_kv(ENGINE_KEY)
        self.running: bool = config.app.engine.autostart if saved is None else bool(saved)
        self.ticks = 0
        self.last_tick: float | None = None
        self.last_error: str | None = None
        self._skip_seen: dict[tuple[str, str, str], float] = {}
        self._skip_counts: dict[tuple[str, str, str], int] = defaultdict(int)
        self._reject_seen: dict[tuple[str, str, str], float] = {}
        self._tasks: set[asyncio.Task] = set()
        self._last = {"equity": 0.0, "state": 0.0, "timer": 0.0, "telemetry": 0.0, "resting": 0.0}
        self._loop_task: asyncio.Task | None = None

    # ------------------------------------------------------------------ strategies

    def load_strategies(self) -> None:
        """Instantiate every stored strategy; on first run seed them from config/strategies.yaml."""
        with self.db.session() as s:
            rows = list(s.exec(select(StrategyRow)).all())
        if not rows and not self.db.get_kv("strategies_seeded"):
            for seed in self.config.strategies.seeds or default_seeds():
                try:
                    self.create_strategy(seed.type, seed.name, seed.params, strategy_id=seed.id, status="running" if seed.autostart else "stopped")
                except Exception as exc:  # noqa: BLE001
                    log.warning("engine.seed_failed", seed=seed.id, error=str(exc)[:200])
            self.db.set_kv("strategies_seeded", True)
            return
        for row in rows:
            cls = STRATEGY_TYPES.get(row.type)
            if cls is None:
                continue
            try:
                strategy = cls(row.id, row.name, cls.Params.model_validate(row.params or {}))
                strategy.restore(row.state or {})
            except Exception as exc:  # noqa: BLE001
                log.warning("engine.strategy_load_failed", strategy=row.id, error=str(exc)[:200])
                continue
            self.strategies[row.id] = strategy
            self.status[row.id] = row.status

    def create_strategy(self, type_: str, name: str, params: dict[str, Any], *, strategy_id: str | None = None, status: str = "stopped") -> Strategy:
        cls = STRATEGY_TYPES.get(type_)
        if cls is None:
            raise ValueError(f"unknown strategy type {type_!r}")
        validated = cls.Params.model_validate(params or {})
        sid = strategy_id or self._new_id(type_)
        if sid in self.strategies:
            raise ValueError(f"strategy {sid!r} already exists")
        strategy = cls(sid, name or cls.label, validated)
        self.strategies[sid] = strategy
        self.status[sid] = status
        with self.db.session() as s:
            s.add(StrategyRow(id=sid, type=type_, name=strategy.name, params=validated.model_dump(mode="json"), status=status, state={}))
            s.commit()
        if status == "running":
            strategy.on_start(self.ctx)
        self.bus.publish("strategy", {"id": sid, "status": status})
        return strategy

    def _new_id(self, type_: str) -> str:
        base = type_.replace("_", "-")
        n = 1
        while f"{base}-{n}" in self.strategies:
            n += 1
        return f"{base}-{n}"

    def update_strategy(self, sid: str, *, name: str | None = None, params: dict[str, Any] | None = None) -> Strategy:
        old = self._get(sid)
        cls = type(old)
        validated = cls.Params.model_validate(params) if params is not None else old.params
        strategy = cls(sid, name or old.name, validated)
        strategy.restore(old.state())
        self.strategies[sid] = strategy
        self._save(sid)
        self.bus.publish("strategy", {"id": sid, "status": self.status[sid]})
        return strategy

    async def delete_strategy(self, sid: str) -> None:
        self._get(sid)
        if self.status.get(sid) == "running":
            await self.stop_strategy(sid)
        self.strategies.pop(sid, None)
        self.status.pop(sid, None)
        with self.db.session() as s:
            row = s.get(StrategyRow, sid)
            if row is not None:
                s.delete(row)
                s.commit()
        self.bus.publish("strategy", {"id": sid, "status": "deleted"})

    def _get(self, sid: str) -> Strategy:
        if sid not in self.strategies:
            raise KeyError(sid)
        return self.strategies[sid]

    def _set_status(self, sid: str, status: str, note: str = "") -> None:
        self.status[sid] = status
        self.status_note[sid] = note
        self._save(sid)
        self.bus.publish("strategy", {"id": sid, "status": status, "note": note})

    def _save(self, sid: str) -> None:
        strategy = self.strategies.get(sid)
        if strategy is None:
            return
        with self.db.session() as s:
            row = s.get(StrategyRow, sid)
            if row is None:
                return
            row.name = strategy.name
            row.params = strategy.params.model_dump(mode="json")
            row.status = self.status.get(sid, "stopped")
            row.state = strategy.state()
            row.updated_ts = clock.now()
            s.add(row)
            s.commit()

    def start_strategy(self, sid: str) -> None:
        strategy = self._get(sid)
        self.risk.assert_not_killed()
        if self.status.get(sid) != "running":
            strategy.on_start(self.ctx)
        self._set_status(sid, "running")

    def pause_strategy(self, sid: str, note: str = "") -> None:
        self._get(sid)
        self._set_status(sid, "paused", note)

    async def stop_strategy(self, sid: str, *, flatten: bool = True) -> None:
        strategy = self._get(sid)
        if flatten and not self.risk.killed:
            self.ctx.begin_tick()
            for intent in strategy.on_stop(self.ctx):
                await self.submit(intent)
        self._set_status(sid, "stopped")

    def describe(self, sid: str) -> dict[str, Any]:
        strategy = self._get(sid)
        return {
            "id": sid, "type": strategy.type, "name": strategy.name, "label": strategy.label, "venue": strategy.venue,
            "status": self.status.get(sid, "stopped"), "note": self.status_note.get(sid, ""),
            "params": strategy.params.model_dump(mode="json"), "state": strategy.state(),
        }

    # ------------------------------------------------------------------ engine switch

    def set_running(self, running: bool) -> None:
        if running:
            self.risk.assert_not_killed()
        self.running = running
        self.db.set_kv(ENGINE_KEY, running)
        self._log("system", "info", f"Engine {'started' if running else 'stopped'} from the dashboard", action="engine")
        self.bus.publish("engine", self.summary())

    async def kill(self, reason: str = "manual") -> dict[str, Any]:
        """Latch the kill switch: cancel every paper/demo order and stop every strategy."""
        self.risk.engage_kill(reason)
        cancelled = 0
        try:
            cancelled += await self.kalshi_adapter.cancel_all()
        except Exception as exc:  # noqa: BLE001
            log.warning("kill.kalshi_cancel_failed", error=str(exc)[:160])
        try:
            cancelled += await self.kraken.cancel_all()
        except Exception as exc:  # noqa: BLE001
            log.warning("kill.kraken_cancel_failed", error=str(exc)[:160])
        stopped = [sid for sid, status in self.status.items() if status in ("running", "paused")]
        for sid in stopped:
            self._set_status(sid, "stopped", "stopped by the kill switch")
        self._log("system", "info", f"KILL SWITCH engaged ({reason}): cancelled {cancelled} resting order(s), stopped {len(stopped)} strategy(ies). "
                  "Nothing will trade until it is re-armed.", action="kill", snapshot={"reason": reason, "cancelled": cancelled, "stopped": stopped})
        self.bus.publish("engine", self.summary())
        return {"engaged": True, "cancelled": cancelled, "stopped": stopped}

    def rearm(self) -> None:
        self.risk.rearm()
        self._log("system", "info", "Kill switch re-armed. Strategies stay stopped until you start them.", action="rearm")
        self.bus.publish("engine", self.summary())

    # ------------------------------------------------------------------ main loop

    async def start(self) -> None:
        self.load_strategies()
        self._loop_task = asyncio.create_task(self._loop(), name="engine-loop")

    async def stop(self) -> None:
        if self._loop_task is not None:
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.flush()

    def flush(self) -> None:
        """Persist everything in memory (graceful shutdown)."""
        for sid in list(self.strategies):
            self._save(sid)
        self._flush_skips()

    async def _loop(self) -> None:
        while True:
            started = clock.now()
            try:
                await self.tick()
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must outlive any single bad tick
                self.last_error = f"{type(exc).__name__}: {exc}"[:240]
                log.exception("engine.tick_failed")
            await asyncio.sleep(max(0.2, self.config.app.engine.tick_seconds - (clock.now() - started)))

    async def tick(self) -> None:
        now = clock.now()
        self.ticks += 1
        self.last_tick = now
        self.ctx.begin_tick()

        if self.checkpoints is not None:
            self.checkpoints.record_due(now)

        if now - self._last["resting"] >= self.config.app.kalshi.poll.trades_seconds:
            self._last["resting"] = now
            for fill in await self.kalshi_adapter.poll_resting():
                await self._after_kalshi_fill(fill)

        active = self.running and not self.risk.killed
        if active:
            self._check_daily_loss()
            timer_due = now - self._last["timer"] >= 60.0
            if timer_due:
                self._last["timer"] = now
            for sid, strategy in list(self.strategies.items()):
                if self.status.get(sid) != "running":
                    continue
                try:
                    intents = strategy.on_tick(self.ctx)
                    if timer_due:
                        intents += strategy.on_timer(self.ctx)
                except Exception as exc:  # noqa: BLE001 - one broken strategy must not stop the others
                    log.exception("engine.strategy_failed", strategy=sid)
                    self.pause_strategy(sid, f"paused after an error: {type(exc).__name__}: {exc}"[:200])
                    continue
                for intent in intents:
                    if intent.venue == KALSHI:
                        await self.submit(intent)
                    else:  # kraken-cli calls take seconds; do not hold up the Kalshi book for them
                        task = asyncio.create_task(self._submit_guarded(intent))
                        self._tasks.add(task)
                        task.add_done_callback(self._tasks.discard)

        if now - self._last["telemetry"] >= 15.0:
            self._last["telemetry"] = now
            self._record_telemetry(now)
        if now - self._last["equity"] >= self.config.app.engine.equity_snapshot_seconds:
            self._last["equity"] = now
            self.portfolio.snapshot_equity(self.equity(), now)
            self.bus.publish("pnl", self.equity())
        if now - self._last["state"] >= 30.0:
            self._last["state"] = now
            self.flush()

    async def _submit_guarded(self, intent: OrderIntent) -> None:
        try:
            await self.submit(intent)
        except Exception:  # noqa: BLE001
            log.exception("engine.submit_failed", strategy=intent.strategy_id, symbol=intent.symbol)

    # ------------------------------------------------------------------ order path

    def event_exposure(self, symbol: str | None = None) -> tuple[dict[str, float], dict[str, str]]:
        """Kalshi cost basis per event key (open positions plus resting bids), and ticker → key.

        ``symbol`` adds the key of a market we do not hold yet, so an order for it can be checked.
        """
        totals: dict[str, float] = defaultdict(float)
        keys: dict[str, str] = {}

        def key_for(ticker: str, asset: str = "", close_ts: float | None = None) -> str | None:
            if ticker not in keys:
                if not asset or not close_ts:
                    market = self.kalshi.find(ticker)
                    if market is not None:
                        asset, close_ts = market.asset, market.close_ts
                key = event_key(asset, close_ts)
                if key is None:
                    return None
                keys[ticker] = key
            return keys[ticker]

        for pos in self.portfolio.positions():
            key = key_for(pos.symbol, pos.asset, pos.close_ts)
            if key is not None:
                totals[key] += float(pos.cost)
        resting = getattr(self.kalshi_adapter, "resting", None)
        for order in resting() if callable(resting) else ():
            if order.action != "buy":
                continue
            key = key_for(order.symbol)
            if key is not None:
                totals[key] += float(order.qty * order.price)
        if symbol:
            key_for(symbol)
        return dict(totals), keys

    def risk_state(self, intent: OrderIntent | None = None) -> RiskState:
        state = RiskState()
        kalshi: dict[str, float] = defaultdict(float)
        for pos in self.portfolio.positions():
            kalshi[pos.symbol] += float(pos.cost)
        state.position_usd[KALSHI] = dict(kalshi)
        state.exposure_usd[KALSHI] = sum(kalshi.values())
        state.event_usd, state.event_of = self.event_exposure(intent.symbol if intent is not None and intent.venue == KALSHI else None)

        spot_positions = {}
        for asset, pair in self.config.app.kraken.pairs.items():
            price = self.spot.last_price(asset) or 0.0
            spot_positions[pair] = self.kraken.spot_balance(asset) * price
        state.position_usd[KRAKEN_SPOT] = spot_positions
        state.exposure_usd[KRAKEN_SPOT] = sum(abs(v) for v in spot_positions.values())

        futures_positions = {}
        for pos in self.kraken.positions:
            size = float(pos.get("size") or 0) * (1 if pos.get("side") == "long" else -1)
            futures_positions[str(pos.get("symbol"))] = size * float(pos.get("mark_price") or pos.get("entry_price") or 0)
        state.position_usd[KRAKEN_FUTURES] = futures_positions
        state.exposure_usd[KRAKEN_FUTURES] = sum(abs(v) for v in futures_positions.values())
        state.day_pnl = self.day_pnl()
        return state

    async def submit(self, intent: OrderIntent) -> Decision:
        """Risk-check an intent, execute it on the paper venue, and write the decision to the ledger."""
        verdict = self.risk.check(intent, self.risk_state(intent))
        mode = self.mode_for(intent.venue)
        decision = Decision(
            ts=clock.now(), strategy_id=intent.strategy_id, venue=intent.venue, symbol=intent.symbol, action=intent.action, side=intent.side,
            qty=intent.qty, price=intent.limit_price if intent.limit_price is not None else (None if intent.ref_price is None else Decimal(str(round(intent.ref_price, 6)))),
            status="pending", mode=mode, why=intent.why, snapshot=intent.snapshot, risk=verdict.as_dict())
        if not verdict.approved:
            decision.status = "rejected"
            decision.why = f"Blocked by risk ({'; '.join(verdict.reasons)}). Wanted to: {lower_first(intent.why)}"
            key = (intent.strategy_id, intent.symbol, "|".join(risk_label(r) for r in verdict.reasons))
            self.note_skip(intent.strategy_id, f"risk: {risk_label(verdict.reasons[0])}", intent.symbol)
            if clock.now() - self._reject_seen.get(key, 0.0) >= 60.0:  # do not flood the log with the same refusal
                self._reject_seen[key] = clock.now()
                self._store(decision)
            self._clear_pending(intent)
            return decision

        self._store(decision)
        try:
            if intent.venue == KALSHI:
                result = await self.kalshi_adapter.execute(intent, decision.id)
                await self._finish_kalshi(intent, decision, result)
            elif intent.venue == KRAKEN_SPOT:
                result = await self.kraken.spot_order(intent.symbol, intent.action, float(intent.qty), strategy_id=intent.strategy_id, decision_id=decision.id,
                                                      order_type=intent.order_type, price=None if intent.limit_price is None else float(intent.limit_price))
                self._finish_kraken(intent, decision, result)
            elif intent.venue == KRAKEN_FUTURES:
                result = await self.kraken.futures_order(intent.symbol, intent.action, float(intent.qty), strategy_id=intent.strategy_id,
                                                         decision_id=decision.id, order_type=intent.order_type, reduce_only=False)
                self._finish_kraken(intent, decision, result)
            else:
                raise ValueError(f"unknown venue {intent.venue}")
        except (SafetyViolation, LiveTradingForbidden) as exc:
            decision.status, decision.why = "error", f"SAFETY STOP: {exc}"
            self._store(decision)
            await self.kill(f"safety violation: {exc}"[:200])
        except Exception as exc:  # noqa: BLE001
            log.exception("engine.execution_failed", symbol=intent.symbol)
            decision.status, decision.why = "error", f"Order failed ({type(exc).__name__}: {exc}). Wanted to: {lower_first(intent.why)}"[:500]
            self._store(decision)
            self._clear_pending(intent)
        return decision

    def _clear_pending(self, intent: OrderIntent) -> None:
        """Let the strategy try again later after an order that did not fill."""
        strategy = self.strategies.get(intent.strategy_id)
        pending = getattr(strategy, "pending", None)
        if isinstance(pending, dict):
            pending.pop(intent.symbol, None)
            pending.pop(intent.asset, None)
        if hasattr(strategy, "_pending_since"):
            strategy._pending_since = 0.0

    async def _finish_kalshi(self, intent: OrderIntent, decision: Decision, result: ExecResult) -> None:
        tail = intent.meta.get("why_tail", "")
        verb = "Bought" if intent.action == "buy" else "Sold"
        side = intent.side.upper()
        if result.fills:
            filled = result.filled
            cost = sum((f.qty * f.price for f in result.fills), Decimal(0))
            fee = sum((f.fee for f in result.fills), Decimal(0))
            avg = cost / filled
            amount = f"{filled.normalize():f}" if result.status == "filled" else f"{filled.normalize():f} of {intent.qty.normalize():f}"
            decision.status = result.status
            decision.qty, decision.price = filled, avg.quantize(Decimal("0.0001"))
            decision.why = f"{verb} {amount} {side} @ ${float(avg):.2f}: {tail}" if tail else f"{verb} {amount} {side} @ ${float(avg):.2f}"
            decision.snapshot = {**(decision.snapshot or {}), "fill_qty": str(filled), "fill_price": str(avg), "fill_fee": str(fee),
                                 "fill_levels": [f.raw.get("levels") for f in result.fills if f.raw]}
            self._store(decision)
            for fill in result.fills:
                await self._after_kalshi_fill(fill, intent)
        elif result.status == "placed":
            decision.status = "placed"
            decision.why = f"Resting bid for {intent.qty.normalize():f} {side} @ ${float(intent.limit_price or 0):.2f} (maker): {tail}"
            self._store(decision)
        else:
            decision.status = "unfilled" if result.status == "unfilled" else "rejected"
            decision.why = f"No fill ({result.message}). Wanted to: {lower_first(intent.why)}"
            self._store(decision)
            self._clear_pending(intent)

    async def _after_kalshi_fill(self, fill: Any, intent: OrderIntent | None = None) -> None:
        event = FillEvent(strategy_id=fill.strategy_id, venue=KALSHI, symbol=fill.symbol, action=fill.action, side=fill.side, qty=fill.qty,
                          price=fill.price, fee=fill.fee, ts=fill.ts, liquidity=fill.liquidity, meta={"asset": intent.asset if intent else ""})
        self.bus.publish("fill", {"venue": KALSHI, "symbol": fill.symbol, "action": fill.action, "side": fill.side, "qty": float(fill.qty),
                                  "price": float(fill.price), "fee": float(fill.fee), "strategy_id": fill.strategy_id, "ts": fill.ts,
                                  "liquidity": fill.liquidity, "mode": fill.mode})
        if intent is None and fill.liquidity == "maker":
            self._log(fill.strategy_id, "filled", f"Maker order filled: {fill.qty.normalize():f} {fill.side.upper()} @ ${float(fill.price):.2f} "
                      "(a trade printed through the resting price)", venue=KALSHI, symbol=fill.symbol, action="buy", side=fill.side,
                      qty=fill.qty, price=fill.price, mode=fill.mode)
        if fill.action == "sell":
            closed = [p for p in self.portfolio.positions(status=None, strategy_id=fill.strategy_id, limit=20) if p.symbol == fill.symbol and p.side == fill.side]
            if closed:
                self.risk.on_realized(float(closed[0].realized_pnl), fill.symbol)
        self._dispatch_fill(event)

    def _finish_kraken(self, intent: OrderIntent, decision: Decision, result: Any) -> None:
        tail = intent.meta.get("why_tail", "")
        if result.fills:
            qty = sum(f.qty for f in result.fills)
            notional = sum(f.qty * f.price for f in result.fills)
            fee = sum(f.fee for f in result.fills)
            avg = notional / qty if qty else 0.0
            decision.status = "filled"
            decision.qty, decision.price = Decimal(str(round(qty, 8))), Decimal(str(round(avg, 2)))
            verb = "Bought" if intent.action == "buy" else "Sold"
            decision.why = f"{verb} {qty:g} {intent.symbol} @ ${avg:,.2f} (fee ${fee:.2f}): {tail}"
            decision.snapshot = {**(decision.snapshot or {}), "fill_qty": qty, "fill_price": avg, "fill_fee": fee, "engine": self.kraken.venue.name}
            self._store(decision)
            for f in result.fills:
                self._dispatch_fill(FillEvent(strategy_id=intent.strategy_id, venue=intent.venue, symbol=intent.symbol, action=intent.action, side="",
                                              qty=Decimal(str(f.qty)), price=Decimal(str(f.price)), fee=Decimal(str(round(f.fee, 8))), ts=f.ts,
                                              meta={"asset": intent.asset}))
                if f.realized_pnl:
                    self.risk.on_realized(f.realized_pnl, intent.symbol)
        elif result.status == "placed":
            decision.status = "placed"
            decision.why = f"Resting order placed ({result.order_id}): {lower_first(intent.why)}"
            self._store(decision)
        else:
            decision.status = "rejected" if result.status == "rejected" else "error"
            decision.why = f"Kraken paper refused the order ({result.message}). Wanted to: {lower_first(intent.why)}"[:500]
            self._store(decision)
            self._clear_pending(intent)

    def _dispatch_fill(self, event: FillEvent) -> None:
        strategy = self.strategies.get(event.strategy_id)
        if strategy is None:
            return
        try:
            strategy.on_fill(self.ctx, event)
        except Exception:  # noqa: BLE001
            log.exception("engine.on_fill_failed", strategy=event.strategy_id)

    # ------------------------------------------------------------------ ledger helpers

    def _store(self, decision: Decision) -> None:
        with self.db.session() as s:
            s.add(decision)
            s.commit()
            s.refresh(decision)
        self.bus.publish("decision", {"id": decision.id, "ts": decision.ts, "strategy_id": decision.strategy_id, "venue": decision.venue,
                                      "symbol": decision.symbol, "action": decision.action, "side": decision.side, "status": decision.status,
                                      "why": decision.why, "mode": decision.mode})

    def _log(self, strategy_id: str, status: str, why: str, *, venue: str = "system", symbol: str = "", action: str = "info", side: str = "",
             qty: Decimal | None = None, price: Decimal | None = None, mode: str = "", snapshot: dict[str, Any] | None = None) -> None:
        self._store(Decision(ts=clock.now(), strategy_id=strategy_id, venue=venue, symbol=symbol, action=action, side=side, qty=qty, price=price,
                             status=status, mode=mode, why=why, snapshot=snapshot))

    def mode_for(self, venue: str) -> str:
        if venue == KALSHI:
            return self.kalshi_adapter.mode
        return "sim" if self.kraken.venue.name == "simulator" else "paper"

    def note_skip(self, strategy_id: str, reason: str, key: str = "") -> None:
        """Count a declined opportunity. The same (market, reason) counts once a minute."""
        now = clock.now()
        seen_key = (strategy_id, key, reason)
        if now - self._skip_seen.get(seen_key, 0.0) < 60.0:
            return
        self._skip_seen[seen_key] = now
        day = datetime.fromtimestamp(now, tz=UTC).strftime("%Y-%m-%d")
        self._skip_counts[(strategy_id, day, reason)] += 1
        if len(self._skip_seen) > 20000:
            cutoff = now - 120
            self._skip_seen = {k: v for k, v in self._skip_seen.items() if v >= cutoff}

    def _flush_skips(self) -> None:
        if not self._skip_counts:
            return
        counts, self._skip_counts = self._skip_counts, defaultdict(int)
        with self.db.session() as s:
            for (strategy_id, day, reason), n in counts.items():
                row = s.get(SkipStat, (strategy_id, day, reason))
                if row is None:
                    s.add(SkipStat(strategy_id=strategy_id, day=day, reason=reason, count=n))
                else:
                    row.count += n
                    s.add(row)
            s.commit()

    def _record_telemetry(self, now: float) -> None:
        rows = []
        for sid, strategy in self.strategies.items():
            if self.status.get(sid) != "running" or not hasattr(strategy, "telemetry"):
                continue
            data = strategy.telemetry()
            if data:
                rows.append(ReplicatorPoint(strategy_id=sid, ts=now, **data))
                self.bus.publish("replicator", {"id": sid, "ts": now, **data})
        if rows:
            with self.db.session() as s:
                for row in rows:
                    s.add(row)
                s.commit()

    # ------------------------------------------------------------------ P&L

    def mark(self, pos: Any) -> Decimal | None:
        """What an open Kalshi position could be sold for now (bid), else mid; None → carry at cost."""
        market = self.kalshi.find(pos.symbol)
        if market is None:
            return None
        bid, ask = market.best(pos.side)
        if not market.is_open:
            # between expiry and Kalshi's result: mark with our own proxy average
            lo_hi = market.interval()
            proxy, n = self.spot.window_mean(market.asset, market.close_ts - 60, market.close_ts)
            if lo_hi is None or proxy is None or n < 30:
                return None
            yes_wins = lo_hi[0] <= proxy < lo_hi[1]
            return Decimal(1) if yes_wins == (pos.side == "yes") else Decimal(0)
        if bid is not None:
            return bid
        if ask is not None and ask < Decimal("0.05"):
            return Decimal(0)
        return None

    def equity(self) -> dict[str, dict[str, float | None]]:
        k = self.portfolio.summary(self.mark)
        spot_eq, fut_eq = self.kraken.spot_equity(), self.kraken.futures_equity()
        spot_start = self.kraken.spot_status.get("starting_balance")
        fut_start = self.kraken.futures_status.get("starting_collateral")
        out: dict[str, dict[str, float | None]] = {
            "kalshi": {"equity": k.equity, "cash": k.cash, "unrealized": k.unrealized, "realized": k.realized, "start": k.bankroll},
            "kraken_spot": {"equity": spot_eq, "start": spot_start, "unrealized": None if spot_eq is None or spot_start is None else spot_eq - spot_start},
            "kraken_futures": {"equity": fut_eq, "start": fut_start, "unrealized": self.kraken.futures_status.get("unrealized_pnl")},
        }
        parts = [v["equity"] for v in out.values()]
        starts = [v["start"] for v in out.values()]
        if all(p is not None for p in parts):
            out["total"] = {"equity": float(sum(parts)), "start": float(sum(s or 0 for s in starts))}
        else:
            out["total"] = {"equity": None, "start": None}
        return out

    def day_pnl(self) -> float:
        """Realized + unrealized P&L across all venues since the UTC day began."""
        total = self.portfolio.summary(self.mark).day_pnl
        day = datetime.fromtimestamp(clock.now(), tz=UTC).strftime("%Y-%m-%d")
        opening = self.db.get_kv(f"day_open:{day}") or {}
        changed = False
        for name, value in (("kraken_spot", self.kraken.spot_equity()), ("kraken_futures", self.kraken.futures_equity())):
            if value is None:
                continue
            if name not in opening:
                opening[name] = value
                changed = True
            total += value - opening[name]
        if changed:
            self.db.set_kv(f"day_open:{day}", opening)
        return total

    def _check_daily_loss(self) -> None:
        day = datetime.fromtimestamp(clock.now(), tz=UTC).strftime("%Y-%m-%d")
        if self.risk.daily_loss_tripped_day == day:
            return
        pnl = self.day_pnl()
        if not self.risk.daily_loss_breached(pnl):
            return
        self.risk.daily_loss_tripped_day = day
        paused = [sid for sid, status in self.status.items() if status == "running"]
        for sid in paused:
            self.pause_strategy(sid, "auto-paused: daily loss limit")
        self._log("system", "info", f"Daily loss limit hit (${-pnl:.2f} ≥ ${self.config.risk.max_daily_loss_usd:.2f}). "
                  f"Paused {len(paused)} strategy(ies). They stay paused until you start them again.", action="risk",
                  snapshot={"day_pnl": pnl, "paused": paused})

    def summary(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "kill_switch": self.risk.kill_state(),
            "ticks": self.ticks,
            "last_tick_age": None if self.last_tick is None else round(clock.now() - self.last_tick, 1),
            "last_error": self.last_error,
            "strategies": {sid: self.status.get(sid) for sid in self.strategies},
            "kalshi_mode": self.kalshi_adapter.mode,
            "kraken_engine": self.kraken.venue.name,
        }


_RISK_LABELS = (
    ("kill switch", "kill switch engaged"),
    ("stale data", "stale data"),
    ("order rate limit", "order rate limit"),
    ("daily loss limit", "daily loss limit"),
    ("cooling down", "cooldown after a loss"),
    ("position limit", "position limit"),
    ("event limit", "event limit"),
    ("exposure limit", "exposure limit"),
)


def risk_label(reason: str) -> str:
    """A stable name for a risk refusal (the full reason carries numbers that change every time)."""
    for prefix, label in _RISK_LABELS:
        if reason.startswith(prefix):
            return label
    return reason.split(":")[0].split("(")[0].strip()


def lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text else text


def default_seeds() -> list[StrategySeed]:
    """Strategies created on first launch when config/strategies.yaml is absent."""
    return [
        StrategySeed(id="kalshi-edge", type="kalshi_edge", name="Kalshi edge · lognormal", autostart=True, params={}),
        StrategySeed(id="kalshi-hedge", type="kalshi_delta_hedge", name="Kalshi delta hedge · futures", autostart=False, params={}),
        StrategySeed(id="replicator-btc", type="replicator", name="Synthetic 24 h BTC call", autostart=False, params={}),
    ]
