"""Kalshi edge strategy: buy binaries the model thinks are mispriced after all costs.

For each open contract:
    p        = model probability (lognormal or Student-t, averaging-adjusted)
    edge     = p − ask − fee_per_contract − slippage_buffer        (YES; NO is symmetric)
    trade if edge ≥ min_edge, sized by fractional Kelly, capped by the risk limits.

Strikes on the same coin and expiry are nearly one bet, so the Kelly stake is not
repeated per strike: the best candidates share one per-event budget (the risk
manager's ``max_exposure_per_event_usd``).
"""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from typing import Any, ClassVar, Literal

from pydantic import Field

from ...pricing.kelly import edge_after_costs, kelly_contracts
from ..executors import PositionExecutor, TripleBarrier
from .base import KALSHI, Context, FillEvent, OrderIntent, Strategy, StrategyParams, event_key

ONE = Decimal(1)


class KalshiEdgeParams(StrategyParams):
    assets: list[Literal["BTC", "ETH"]] = Field(["BTC", "ETH"], description="Which underlyings to trade.")
    kinds: list[Literal["above", "range", "updown"]] = Field(
        ["above", "range", "updown"], description="Contract types: above/below strikes, range buckets, 15-minute up/down.")
    model: Literal["lognormal", "student_t"] = Field("lognormal", description="Probability model: Black–Scholes lognormal, or fat-tailed Student-t.")
    min_edge: float = Field(0.03, ge=0.0, le=0.5, description="Minimum edge after fees and slippage, in dollars per contract (0.03 = 3¢).")
    kelly_fraction: float = Field(0.25, gt=0.0, le=1.0, description="Fraction of the Kelly-optimal stake to bet. 1.0 is full Kelly (aggressive).")
    slippage_buffer: float = Field(0.005, ge=0.0, le=0.1, description="Extra margin of safety per contract, in dollars.")
    min_tau_seconds: float = Field(90.0, ge=0.0, description="Do not open positions closer than this to expiry.")
    max_tau_seconds: float = Field(3300.0, gt=0.0, description="Do not open positions further than this from expiry.")
    min_price: float = Field(0.05, ge=0.0, lt=1.0, description="Ignore contracts priced below this (lottery tickets).")
    max_price: float = Field(0.95, gt=0.0, le=1.0, description="Ignore contracts priced above this.")
    max_spread: float = Field(0.08, gt=0.0, le=1.0, description="Skip markets whose bid/ask spread is wider than this.")
    max_position_usd: float = Field(25.0, gt=0.0, description="Largest cost basis this strategy will hold in one market.")
    max_contracts_per_order: float = Field(200.0, gt=0.0)
    min_contracts: float = Field(1.0, gt=0.0, description="Skip orders smaller than this many contracts.")
    max_orders_per_tick: int = Field(2, ge=1, le=10)
    one_position_per_market: bool = Field(True, description="Never add to a market this strategy already holds.")
    reentry_cooldown_seconds: float = Field(120.0, ge=0.0, description="Wait this long before trading the same market again.")
    order_style: Literal["taker", "maker"] = Field("taker", description="taker = lift the ask now; maker = rest a bid and wait (fills are pessimistic).")
    maker_ttl_seconds: float = Field(60.0, gt=0.0)
    take_profit: float | None = Field(None, gt=0.0, description="Exit when the position can be sold this many dollars above entry. Empty = hold to settlement.")
    stop_loss: float | None = Field(None, gt=0.0, description="Exit when the position is this many dollars below entry.")
    time_limit_seconds: float | None = Field(None, gt=0.0, description="Exit after holding this long.")
    exit_before_expiry_seconds: float | None = Field(None, gt=0.0, description="Flatten this long before expiry instead of settling.")

    def barrier(self) -> TripleBarrier:
        return TripleBarrier(self.take_profit, self.stop_loss, self.time_limit_seconds, self.exit_before_expiry_seconds)


def cents(x: float) -> str:
    return f"{x * 100:.1f}¢"


class KalshiEdgeStrategy(Strategy):
    type: ClassVar[str] = "kalshi_edge"
    label: ClassVar[str] = "Kalshi edge (Black–Scholes binaries)"
    description: ClassVar[str] = (
        "Prices each BTC/ETH contract with N(d2), adjusted for the 60-second settlement average, and "
        "buys when the model disagrees with the market by more than fees plus a safety margin.")
    venue: ClassVar[str] = KALSHI
    Params: ClassVar[type[StrategyParams]] = KalshiEdgeParams
    presets: ClassVar[dict[str, dict[str, Any]]] = {
        "Default (lognormal, 3¢ edge)": {},
        "Conservative (5¢ edge, ⅛ Kelly)": {"min_edge": 0.05, "kelly_fraction": 0.125, "max_position_usd": 15},
        "Fat tails (Student-t)": {"model": "student_t"},
        "Hourly above/below only": {"kinds": ["above"]},
        "Maker (rest bids)": {"order_style": "maker", "min_edge": 0.02},
        "With exits (TP 15¢ / SL 20¢)": {"take_profit": 0.15, "stop_loss": 0.20, "exit_before_expiry_seconds": 60},
    }

    def __init__(self, strategy_id: str, name: str, params: StrategyParams) -> None:
        super().__init__(strategy_id, name, params)
        self.p: KalshiEdgeParams = params  # type: ignore[assignment]
        self.last_trade_ts: dict[str, float] = {}
        self.pending: dict[str, float] = {}  # ticker -> ts of an order awaiting its fill callback
        self.executors: dict[str, PositionExecutor] = {}
        self.last_scan: dict[str, Any] = {}

    # ------------------------------------------------------------------ entries

    def on_tick(self, ctx: Context) -> list[OrderIntent]:
        p = self.p
        now = ctx.now()
        held = {}
        for pos in ctx.kalshi_positions(self.id):
            held.setdefault(pos.symbol, []).append(pos)
        intents = self._exits(ctx, held, now)
        candidates: list[tuple[float, OrderIntent]] = []
        scanned = 0
        best_seen: tuple[float, str] | None = None

        for market in ctx.markets():
            if market.asset not in p.assets or market.kind not in p.kinds or not market.is_open:
                continue
            scanned += 1
            ticker = market.ticker
            if p.one_position_per_market and ticker in held:
                continue
            if now - self.last_trade_ts.get(ticker, 0.0) < p.reentry_cooldown_seconds or now - self.pending.get(ticker, 0.0) < 30:
                continue
            quote = ctx.quote(market)
            if quote is None:
                ctx.skip(self.id, "no fresh spot price", ticker)
                continue
            if quote.tau_s < p.min_tau_seconds:
                ctx.skip(self.id, "too close to expiry", ticker)
                continue
            if quote.tau_s > p.max_tau_seconds:
                ctx.skip(self.id, "too far from expiry", ticker)
                continue
            if quote.strike_state != "known":
                ctx.skip(self.id, "strike not published yet", ticker)
                continue
            p_yes = quote.p(p.model)
            if p_yes is None:
                continue

            options = []
            reason = "no ask to buy"
            for side in ("yes", "no"):
                bid, ask = market.best(side)
                if ask is None or ask <= 0 or ask >= 1:
                    continue
                if not p.min_price <= float(ask) <= p.max_price:
                    reason = "price outside the allowed band"
                    continue
                if bid is None or float(ask - bid) > p.max_spread:
                    reason = "spread too wide"
                    continue
                options.append((side, bid, ask, edge_after_costs(side, p_yes, ask, fees=market.fees, count=10, slippage_buffer=p.slippage_buffer)))
            if not options:
                ctx.skip(self.id, reason, ticker)
                continue
            side, bid, ask, edge = max(options, key=lambda o: o[3].edge)
            if best_seen is None or edge.edge > best_seen[0]:
                best_seen = (edge.edge, f"{ticker} {side}")
            if edge.edge < p.min_edge:
                ctx.skip(self.id, "edge below minimum", ticker)
                continue

            maker = p.order_style == "maker"
            price = ask
            if maker:
                # join the bid one tick up, but never pay away the edge
                ceiling = Decimal(str(edge.p_model - p.min_edge - p.slippage_buffer))
                price = market.grid.round(min(bid + market.grid.step_at(bid), ceiling), "down")
                if price <= 0 or price >= ask:
                    ctx.skip(self.id, "no maker price with enough edge", ticker)
                    continue
            cash = ctx.kalshi_cash()
            group = event_key(market.asset, market.close_ts) or market.event_ticker
            room = ctx.kalshi_event_headroom(market)
            own = min(p.max_position_usd - sum(float(x.cost) for x in held.get(ticker, [])), cash)
            budget = min(own, room)
            if room < own and room < float(price) * p.min_contracts:
                ctx.skip(self.id, "event already at its limit", ticker)
                continue
            fee_guess = float(market.fees.fee_per_contract(10, price, maker=maker))
            qty = kelly_contracts(edge.p_model, float(price) + fee_guess, cash, kelly_scale=p.kelly_fraction,
                                  max_cost=max(budget, 0.0), max_contracts=p.max_contracts_per_order)
            if qty < Decimal(str(p.min_contracts)):
                ctx.skip(self.id, "Kelly size below minimum", ticker)
                continue
            final = edge_after_costs(side, p_yes, price, fees=market.fees, count=qty, slippage_buffer=p.slippage_buffer, maker=maker)
            # The fee per contract depends on the size (it is rounded up per order), so make
            # sure the real all-in cost still fits the budget.
            affordable = Decimal(str(max(budget, 0.0) / final.all_in_cost)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            if affordable < qty:
                qty = affordable
                if qty < Decimal(str(p.min_contracts)):
                    ctx.skip(self.id, "Kelly size below minimum", ticker)
                    continue
                final = edge_after_costs(side, p_yes, price, fees=market.fees, count=qty, slippage_buffer=p.slippage_buffer, maker=maker)
            if final.edge < p.min_edge:
                ctx.skip(self.id, "edge below minimum after fees", ticker)
                continue

            # Taker: walk the book only while each level still leaves min_edge.
            limit = price
            if not maker:
                ceiling = Decimal(str(final.p_model - final.fee_per_contract - p.slippage_buffer - p.min_edge))
                limit = max(price, market.grid.round(ceiling, "down"))
            tail = (f"model {final.p_model:.2f}, fee {cents(final.fee_per_contract)}, "
                    f"edge {cents(final.edge)} ≥ {cents(p.min_edge)}")
            snapshot = quote.snapshot(p.model)
            snapshot.update({
                "side": side, "ask": str(ask), "bid": None if bid is None else str(bid), "limit": str(limit), "qty": str(qty),
                "fee_per_contract": final.fee_per_contract, "slippage_buffer": p.slippage_buffer, "edge": final.edge,
                "min_edge": p.min_edge, "p_side": final.p_model, "kelly_fraction": p.kelly_fraction, "bankroll": cash,
                "fee_type": market.fees.fee_type, "fee_multiplier": str(market.fees.multiplier), "order_style": p.order_style,
            })
            candidates.append((final.edge, OrderIntent(
                strategy_id=self.id, venue=KALSHI, symbol=ticker, action="buy", side=side, qty=qty, order_type="limit",
                limit_price=limit, post_only=maker, ttl_seconds=p.maker_ttl_seconds if maker else None,
                why=f"Buy {qty} {side.upper()} @ ${float(price):.2f}: {tail}", snapshot=snapshot, asset=market.asset,
                ref_price=float(price) + final.fee_per_contract, edge=final.edge, p_model=final.p_model,
                ages={"spot": quote.spot_age, "vol": ctx.vol_age(market.asset), "book": quote.quote_age},
                meta={"why_tail": tail, "event": market.event_ticker, "event_group": group, "event_room": room,
                      "series": market.series_ticker, "tau_s": quote.tau_s},
            )))

        # Best edge first; orders in the same event share that event's remaining budget.
        candidates.sort(key=lambda c: c[0], reverse=True)
        room_left: dict[str, float] = {}
        chosen = 0
        for _, intent in candidates:
            if chosen >= p.max_orders_per_tick:
                break
            group = intent.meta["event_group"]
            left = room_left.setdefault(group, intent.meta["event_room"])
            if intent.notional > left + 1e-9:
                ctx.skip(self.id, "event already at its limit", intent.symbol)
                continue
            room_left[group] = left - intent.notional
            self.pending[intent.symbol] = now
            intents.append(intent)
            chosen += 1
        self.last_scan = {"ts": now, "markets": scanned, "candidates": len(candidates),
                          "best_edge": None if best_seen is None else best_seen[0], "best_market": None if best_seen is None else best_seen[1]}
        return intents

    # ------------------------------------------------------------------ exits

    def _exits(self, ctx: Context, held: dict[str, list[Any]], now: float) -> list[OrderIntent]:
        barrier = self.p.barrier()
        intents: list[OrderIntent] = []
        live = set()
        for ticker, positions in held.items():
            for pos in positions:
                key = f"{ticker}:{pos.side}"
                live.add(key)
                if not barrier.active:
                    continue
                executor = self.executors.get(key)
                if executor is None:
                    executor = self.executors[key] = PositionExecutor(key, pos.avg_price, pos.opened_ts, pos.close_ts, barrier)
                market = next((m for m in ctx.markets() if m.ticker == ticker), None)
                if market is None:
                    continue
                if executor.status == "closing" and now - self.pending.get(key, 0.0) > 30:
                    executor.reopen()
                bid, _ = market.best(pos.side)
                reason = executor.evaluate(now, bid)
                if reason is None or bid is None:
                    continue
                executor.begin_close(reason)
                self.pending[key] = now
                quote = ctx.quote(market)
                label = reason.replace("_", " ")
                intents.append(OrderIntent(
                    strategy_id=self.id, venue=KALSHI, symbol=ticker, action="sell", side=pos.side, qty=pos.qty, order_type="limit",
                    limit_price=None if reason in ("expiry_exit", "time_limit", "stop_loss") else bid, reduce_only=True,
                    why=f"Sell {pos.qty} {pos.side.upper()} @ ${float(bid):.2f}: {label} (entry ${float(pos.avg_price):.2f})",
                    snapshot={**(quote.snapshot(self.p.model) if quote else {}), "exit_reason": reason, "entry_price": str(pos.avg_price), "bid": str(bid)},
                    asset=market.asset, ref_price=float(bid),
                    ages={"book": None if quote is None else quote.quote_age},
                    meta={"why_tail": f"{label} (entry ${float(pos.avg_price):.2f})", "exit_reason": reason},
                ))
        for key in list(self.executors):
            if key not in live:
                self.executors.pop(key).finish("settled")
        return intents

    def on_fill(self, ctx: Context, fill: FillEvent) -> list[OrderIntent]:
        self.last_trade_ts[fill.symbol] = fill.ts
        self.pending.pop(fill.symbol, None)
        if fill.action == "sell":
            executor = self.executors.get(f"{fill.symbol}:{fill.side}")
            if executor is not None:
                executor.finish()
        return []

    def state(self) -> dict[str, Any]:
        return {
            "last_scan": self.last_scan,
            "executors": {k: {"status": e.status, "reason": e.close_reason} for k, e in self.executors.items()},
            "last_trade_ts": dict(list(self.last_trade_ts.items())[-50:]),
        }

    def restore(self, state: dict[str, Any]) -> None:
        self.last_trade_ts = {k: float(v) for k, v in (state.get("last_trade_ts") or {}).items()}
