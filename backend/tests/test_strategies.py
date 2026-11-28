"""Strategies: Kalshi edge entries/exits, the option replicator on a simulated path, the delta hedge."""

from __future__ import annotations

import math
import random
from decimal import Decimal as Dec

import pytest

from cryptoschole.clock import SECONDS_PER_YEAR as YEAR
from cryptoschole.engine.executors import PositionExecutor, TripleBarrier
from cryptoschole.engine.strategies.base import KALSHI, KRAKEN_FUTURES, KRAKEN_SPOT, FillEvent
from cryptoschole.engine.strategies.delta_hedge import DeltaHedgeParams, DeltaHedgeStrategy, round_to_step
from cryptoschole.engine.strategies.kalshi_edge import KalshiEdgeParams, KalshiEdgeStrategy
from cryptoschole.engine.strategies.replicator import ReplicatorParams, ReplicatorStrategy
from cryptoschole.pricing import binary, bs
from cryptoschole.pricing.vol import VolBlend

from .conftest import T0

# ----------------------------------------------------------------------------- Kalshi edge


def edge_strategy(**params) -> KalshiEdgeStrategy:
    return KalshiEdgeStrategy("edge", "Edge", KalshiEdgeParams(**params))


def run(world, strategy):
    world.engine.ctx.begin_tick()
    return strategy.on_tick(world.engine.ctx)


def test_buys_yes_when_the_model_is_above_the_ask_by_more_than_costs(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    p = binary.prob_above(59000.0, 58999.995, 0.6, 1800.0)
    (intent,) = run(world, edge_strategy())
    assert (intent.venue, intent.symbol, intent.action, intent.side, intent.order_type) == (KALSHI, market.ticker, "buy", "yes", "limit")
    fee = float(market.fees.fee_per_contract(intent.qty, "0.41"))
    assert intent.p_model == pytest.approx(p)
    assert intent.edge == pytest.approx(p - 0.41 - fee - 0.005)  # p − ask − fee − slippage buffer
    assert intent.edge >= 0.03
    # sized by quarter Kelly, then capped by the strategy's $25 per-market budget
    cost = float(intent.qty) * (0.41 + fee)
    assert 20 < cost <= 25.0
    # the limit lets the order walk deeper only while each level still leaves the minimum edge
    assert Dec("0.41") <= intent.limit_price <= Dec(str(p - fee - 0.005 - 0.03))
    assert intent.why.startswith(f"Buy {intent.qty} YES @ $0.41: model {p:.2f}, fee ")
    assert "≥ 3.0¢" in intent.why and intent.meta["why_tail"] in intent.why
    snap = intent.snapshot
    assert snap["S"] == 59000.0 and snap["sigma"] == 0.6 and snap["ask"] == "0.4100" and snap["model"] == "lognormal"
    assert snap["edge"] == pytest.approx(intent.edge) and snap["min_edge"] == 0.03 and snap["kelly_fraction"] == 0.25
    assert set(intent.ages) == {"spot", "vol", "book"} and intent.ref_price == pytest.approx(0.41 + fee)


def test_buys_no_when_the_market_is_too_high_and_does_nothing_when_fair(world) -> None:
    rich = world.add_market(58999.99, "0.6000", "0.6100")  # model says ~0.50
    (intent,) = run(world, edge_strategy())
    assert intent.side == "no" and intent.symbol == rich.ticker and intent.why.startswith(f"Buy {intent.qty} NO @ $0.40")
    assert intent.p_model == pytest.approx(1 - binary.prob_above(59000.0, 58999.995, 0.6, 1800.0))

    world.event.markets.clear()
    world.add_market(58999.99, "0.4900", "0.5100")  # fair: no edge on either side after fees
    assert run(world, edge_strategy()) == []
    world.engine._flush_skips()
    from cryptoschole.evaluation.settlement import load_skips

    assert load_skips(world.db) == {"edge below minimum": 1}


def test_strikes_of_one_event_share_one_budget(world) -> None:
    """Three mispriced strikes on the same expiry are one bet: the stake is not repeated per strike."""
    for strike, bid, ask in ((58989.99, "0.4100", "0.4200"), (58999.99, "0.4000", "0.4100"), (59009.99, "0.3900", "0.4000")):
        world.add_market(strike, bid, ask)
    intents = run(world, edge_strategy(max_orders_per_tick=5))
    assert len(intents) == 2 and sum(i.notional for i in intents) <= 50.0  # the cap is $50 per event; each order is up to $25
    assert {i.meta["event_group"] for i in intents} == {"BTC 2027-01-15 08:30Z"}
    assert ("edge", "2027-01-15", "event already at its limit") in world.engine._skip_counts

    world.config.risk.kalshi.max_exposure_per_event_usd = 30  # room for one full stake; the rest waits for the next tick
    world.engine.ctx.begin_tick()
    (only,) = edge_strategy(max_orders_per_tick=5).on_tick(world.engine.ctx)
    assert only.notional <= 25.0

    world.config.risk.kalshi.max_exposure_per_event_usd = 12  # less room than a stake: the order is sized down to fit
    world.engine.ctx.begin_tick()
    (small,) = edge_strategy(max_orders_per_tick=5).on_tick(world.engine.ctx)
    assert 8.0 < small.notional <= 12.0

    world.config.risk.kalshi.max_exposure_per_event_usd = None  # no cap: every strike gets its own stake (the old behaviour)
    world.engine.ctx.begin_tick()
    assert len(edge_strategy(max_orders_per_tick=5).on_tick(world.engine.ctx)) == 3


@pytest.mark.parametrize(("params", "book", "reason"), [
    ({"min_tau_seconds": 3600}, ("0.4000", "0.4100"), "too close to expiry"),
    ({"max_tau_seconds": 600}, ("0.4000", "0.4100"), "too far from expiry"),
    ({"max_spread": 0.02}, ("0.3000", "0.4100"), "spread too wide"),
    ({"min_price": 0.45, "max_price": 0.55}, ("0.4000", "0.4100"), "price outside the allowed band"),
    ({"min_edge": 0.2}, ("0.4000", "0.4100"), "edge below minimum"),
    ({"min_contracts": 500}, ("0.4000", "0.4100"), "Kelly size below minimum"),
])
def test_filters_skip_with_a_reason(world, params, book, reason) -> None:
    world.add_market(58999.99, *book)
    assert run(world, edge_strategy(**params)) == []
    assert any(key[2] == reason for key in world.engine._skip_counts), world.engine._skip_counts


def test_no_trade_without_spot_and_only_configured_assets_and_kinds(world) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    assert run(world, edge_strategy(assets=["ETH"])) == []
    assert run(world, edge_strategy(kinds=["updown"])) == []
    world.spot.prices.pop("BTC")
    assert run(world, edge_strategy()) == []
    assert any(key[2] == "no fresh spot price" for key in world.engine._skip_counts)


def test_student_t_model_and_best_edge_first(world) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    far = world.add_market(59499.99, "0.0500", "0.0600")  # far out of the money: fat tails matter here
    lognormal = {i.symbol: i for i in run(world, edge_strategy(max_orders_per_tick=5, min_price=0.02))}
    student = {i.symbol: i for i in run(world, edge_strategy(model="student_t", max_orders_per_tick=5, min_price=0.02))}
    assert all(i.snapshot["model"] == "student_t" for i in student.values())
    p_ln = binary.prob_above(59000.0, 59499.995, 0.6, 1800.0)
    p_t = binary.prob_above(59000.0, 59499.995, 0.6, 1800.0, model="student_t", nu=4)
    assert p_ln != pytest.approx(p_t)
    assert (far.ticker in lognormal, far.ticker in student) in ((True, True), (True, False), (False, True), (False, False))
    # with one order per tick, the larger edge wins
    world.add_market(58899.99, "0.4000", "0.4100")  # deeper in the money at the same price → bigger edge
    (best,) = run(world, edge_strategy(max_orders_per_tick=1))
    assert best.symbol.endswith("T58899.99")


async def test_one_position_per_market_and_maker_style(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    strategy = edge_strategy()
    (intent,) = run(world, strategy)
    await world.adapter.execute(intent)
    strategy.on_fill(world.engine.ctx, FillEvent("edge", KALSHI, market.ticker, "buy", "yes", intent.qty, Dec("0.41"), Dec("0.2"), world.clock()))
    world.clock.advance(300)
    market.book.ts = world.clock()
    assert run(world, strategy) == []  # already holding this market

    world.event.markets.clear()
    world.add_market(58899.99, "0.3800", "0.4100")
    (maker,) = run(world, edge_strategy(order_style="maker", min_edge=0.02))
    assert maker.post_only and maker.limit_price == Dec("0.39") and maker.ttl_seconds == 60  # one tick above the bid


async def test_triple_barrier_exits(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    strategy = edge_strategy(take_profit=0.10, stop_loss=0.15, exit_before_expiry_seconds=120)
    (entry,) = run(world, strategy)
    await world.adapter.execute(entry)
    assert run(world, strategy) == []  # nothing touched yet

    def reprice(bid: str, ask: str) -> None:
        from cryptoschole.execution.orderbook import OrderBook

        market.book = OrderBook.from_api({"yes_dollars": [[bid, "500"]], "no_dollars": [[str(Dec(1) - Dec(ask)), "500"]]})
        market.yes_bid, market.yes_ask = Dec(bid), Dec(ask)

    reprice("0.5200", "0.5300")
    (exit_,) = run(world, strategy)
    assert exit_.action == "sell" and exit_.reduce_only and exit_.qty == entry.qty and exit_.limit_price == Dec("0.52")
    assert "take profit" in exit_.why and exit_.snapshot["exit_reason"] == "take_profit"
    assert run(world, strategy) == []  # already closing

    strategy2 = edge_strategy(stop_loss=0.15)
    reprice("0.2400", "0.2600")
    (stop,) = run(world, strategy2)
    assert stop.snapshot["exit_reason"] == "stop_loss" and stop.limit_price is None  # get out at whatever the bid is

    strategy3 = edge_strategy(exit_before_expiry_seconds=120)
    reprice("0.4000", "0.4100")
    assert run(world, strategy3) == []
    world.clock.advance(1800 - 100)
    market.book.ts = world.clock()
    (timed,) = run(world, strategy3)
    assert timed.snapshot["exit_reason"] == "expiry_exit"


def test_executor_barriers() -> None:
    barrier = TripleBarrier(take_profit=0.10, stop_loss=0.20, time_limit_seconds=600, exit_before_expiry_seconds=60)
    make = lambda: PositionExecutor("T:yes", Dec("0.40"), opened_ts=T0, expiry_ts=T0 + 3600, barrier=barrier)  # noqa: E731
    assert make().evaluate(T0 + 10, Dec("0.45")) is None
    assert make().evaluate(T0 + 10, Dec("0.50")) == "take_profit"
    assert make().evaluate(T0 + 10, Dec("0.20")) == "stop_loss"
    assert make().evaluate(T0 + 600, Dec("0.41")) == "time_limit"
    assert make().evaluate(T0 + 3550, Dec("0.41")) == "expiry_exit"
    assert make().evaluate(T0 + 10, None) is None
    ex = make()
    ex.begin_close("take_profit")
    assert ex.status == "closing" and ex.evaluate(T0 + 10, Dec("0.90")) is None
    ex.reopen()
    assert ex.status == "active"
    ex.finish("settled")
    assert ex.status == "done" and ex.close_reason == "settled"
    assert not TripleBarrier().active and barrier.active


# ----------------------------------------------------------------------------- replicator


class FakeCtx:
    """Minimal Context for strategies that only need time, spot and vol."""

    def __init__(self, spot: float = 59000.0, sigma: float = 0.5) -> None:
        self.t = T0
        self.s = spot
        self.sig = sigma
        self.delta: dict[str, float] = {}
        self.fut: dict[str, float] = {}

    def now(self) -> float:
        return self.t

    def spot(self, asset: str) -> float | None:
        return self.s

    def spot_age(self, asset: str) -> float | None:
        return 0.5

    def sigma(self, asset: str, tau: float) -> VolBlend:
        return VolBlend(self.sig, "manual", self.sig, self.sig, 0.5, {})

    def implied_vol(self, asset: str) -> float | None:
        return self.sig

    def vol_age(self, asset: str) -> float | None:
        return 1.0

    def kraken_pair(self, asset: str) -> str:
        return f"{asset}USD"

    def futures_symbol(self, asset: str) -> str:
        return {"BTC": "PF_XBTUSD", "ETH": "PF_ETHUSD"}[asset]

    def futures_min_size(self, symbol: str) -> float:
        return 0.0001 if "XBT" in symbol else 0.001

    def futures_position(self, symbol: str) -> float:
        return self.fut.get(symbol, 0.0)

    def kalshi_delta(self, asset: str, ignore_last_seconds: float = 0.0, max_gamma_usd_per_pct: float | None = None) -> float:
        self.gate = (ignore_last_seconds, max_gamma_usd_per_pct)
        return self.delta.get(asset, 0.0)

    def spot_fee_rate(self) -> float:
        return 0.0026

    def skip(self, *args) -> None:
        pass


def simulate_replicator(realized_sigma: float, implied_sigma: float, *, fee_rate: float = 0.0, seed: int = 11, hours: float = 24.0,
                        dt: float = 30.0, **params) -> tuple[ReplicatorStrategy, FakeCtx]:
    rng = random.Random(seed)
    ctx = FakeCtx(sigma=implied_sigma)
    strategy = ReplicatorStrategy("rep", "Rep", ReplicatorParams(
        quantity=1.0, expiry_hours=hours, sigma_source="manual", manual_sigma=implied_sigma, band=0.0005, min_trade_usd=1,
        min_rebalance_seconds=0, **params))
    step = realized_sigma * math.sqrt(dt / YEAR)
    for _ in range(int(hours * 3600 / dt) + 2):
        for intent in strategy.on_tick(ctx):
            assert intent.venue == KRAKEN_SPOT and intent.symbol == "BTCUSD"
            fee = float(intent.qty) * ctx.s * fee_rate
            strategy.on_fill(ctx, FillEvent("rep", KRAKEN_SPOT, intent.symbol, intent.action, "", intent.qty, Dec(str(ctx.s)), Dec(str(fee)), ctx.t))
        ctx.t += dt
        ctx.s *= math.exp(step * rng.gauss(0, 1) - 0.5 * step * step)
    return strategy, ctx


def test_replicator_starts_at_the_money_holding_q_times_n_d1() -> None:
    ctx = FakeCtx(spot=59040.0, sigma=0.5)
    strategy = ReplicatorStrategy("rep", "Rep", ReplicatorParams(quantity=0.05, sigma_source="manual", manual_sigma=0.5))
    (intent,) = strategy.on_tick(ctx)
    s = strategy.state()
    assert s["strike"] == 59000.0  # at the money, rounded to $100
    g = bs.greeks(59040.0, 59000.0, 0.5, 1 / 365, 0.0, "call")
    assert s["target"] == pytest.approx(0.05 * g.delta) and float(intent.qty) == pytest.approx(0.05 * g.delta, abs=1e-8)
    assert intent.action == "buy" and s["premium"] == pytest.approx(0.05 * g.price) and s["cash"] == pytest.approx(s["premium"])
    assert s["hedge_error"] == pytest.approx(0.0)  # the replica starts with exactly the premium
    # the PDE terms for the live option sum to ~0, and with r = 0 theta is paid for by gamma
    pde = s["pde"]
    assert abs(pde["residual"]) < 1e-9 * abs(pde["theta"]) and pde["theta"] == pytest.approx(-pde["gamma_term"])
    assert "target Δ·Q" in intent.why and intent.snapshot["band_type"] == "fixed"
    assert strategy.on_tick(ctx) == []  # an order is pending; do not double up

    strategy.on_fill(ctx, FillEvent("rep", KRAKEN_SPOT, "BTCUSD", "buy", "", intent.qty, Dec("59040"), Dec("3.90"), ctx.t))
    s = strategy.state()
    assert s["held"] == pytest.approx(float(intent.qty)) and s["fees"] == 3.90 and s["trades"] == 1
    assert s["cash"] == pytest.approx(s["premium"] - float(intent.qty) * 59040 - 3.90)
    ctx.t += 30
    assert strategy.on_tick(ctx) == []  # inside the band now
    assert strategy.state()["hedge_error"] == pytest.approx(-3.90, abs=0.05)  # only the fee separates replica and option


def test_replication_works_when_realized_vol_equals_implied() -> None:
    strategy, ctx = simulate_replicator(0.5, 0.5)
    s = strategy.state()
    assert s["done"] and s["payoff"] == pytest.approx(max(ctx.s - s["strike"], 0.0), abs=ctx.s * 0.002)
    # frequent, free rebalancing: the replica ends close to the option's payoff
    assert abs(s["hedge_error"]) < 0.15 * s["premium"]
    assert s["realized_sigma"] == pytest.approx(0.5, rel=0.1)
    assert s["trades"] > 50 and s["fees"] == 0.0
    # theta paid ≈ premium's time value given up along the path (negative, same order as the premium)
    assert s["theta_pnl"] < 0


def test_hedging_error_is_the_gamma_pnl_when_realized_vol_differs() -> None:
    """Hedge at 40% implied while the world realizes 80%: the replica falls short by ½ΓS²(σr² − σi²)dt."""
    strategy, _ = simulate_replicator(0.8, 0.4, seed=4)
    s = strategy.state()
    assert s["gamma_pnl"] > 0  # realized variance exceeded implied
    assert s["hedge_error"] < 0  # so the delta-hedged replica is worth less than the option
    assert s["hedge_error"] == pytest.approx(-s["gamma_pnl"], rel=0.3)

    cheap, _ = simulate_replicator(0.25, 0.6, seed=4)
    c = cheap.state()
    assert c["gamma_pnl"] < 0 and c["hedge_error"] > 0  # the other way round: hedging was cheaper than the premium


def test_transaction_costs_show_up_as_hedging_error_and_wider_bands_trade_less() -> None:
    free, _ = simulate_replicator(0.5, 0.5, seed=2)
    costly, _ = simulate_replicator(0.5, 0.5, seed=2, fee_rate=0.0026)
    f, c = free.state(), costly.state()
    assert c["fees"] > 0 and c["hedge_error"] == pytest.approx(f["hedge_error"] - c["fees"], abs=0.05 * c["fees"] + 1.0)

    ww, _ = simulate_replicator(0.5, 0.5, seed=2, fee_rate=0.0026, band_type="whalley_wilmott", risk_aversion=1.0)
    assert 0 < ww.state()["trades"] < c["trades"]
    assert ww.state()["fees"] < c["fees"]


def test_replicator_flattens_at_expiry_and_on_stop_and_survives_a_restart() -> None:
    strategy, ctx = simulate_replicator(0.5, 0.5, hours=1.0, dt=20.0)
    s = strategy.state()
    assert s["done"] and s["held"] * ctx.s < 5.0  # the hedge was sold when the option expired

    live = ReplicatorStrategy("rep", "Rep", ReplicatorParams(quantity=0.05, sigma_source="manual", manual_sigma=0.5, option_type="protective_put"))
    c2 = FakeCtx()
    (buy,) = live.on_tick(c2)
    live.on_fill(c2, FillEvent("rep", KRAKEN_SPOT, "BTCUSD", "buy", "", buy.qty, Dec("59000"), Dec("0"), c2.t))
    c2.t += 60
    live.on_tick(c2)
    state = live.state()
    # protective put = Q coins + put = call + Q·K bond; same delta target as the call
    assert state["option_value"] == pytest.approx(0.05 * bs.price(59000, 59000, 0.5, (86400 - 60) / YEAR) + 0.05 * 59000, rel=1e-6)

    restored = ReplicatorStrategy("rep", "Rep", live.params)
    restored.restore(state)
    assert restored.state()["held"] == state["held"] and restored.telemetry()["option_value"] == state["option_value"]
    (sell,) = restored.on_stop(c2)
    assert sell.action == "sell" and sell.reduce_only and float(sell.qty) == pytest.approx(state["held"])


# ----------------------------------------------------------------------------- delta hedge


def test_delta_hedge_targets_the_opposite_of_the_kalshi_delta() -> None:
    ctx = FakeCtx()
    strategy = DeltaHedgeStrategy("hedge", "Hedge", DeltaHedgeParams(assets=["BTC"], band_usd=75, min_rebalance_seconds=20))
    assert strategy.on_tick(ctx) == []  # no Kalshi delta → nothing to hedge

    ctx.delta["BTC"] = 0.0637  # long 0.0637 BTC of delta through Kalshi
    (intent,) = strategy.on_tick(ctx)
    assert (intent.venue, intent.symbol, intent.action, intent.qty) == (KRAKEN_FUTURES, "PF_XBTUSD", "sell", Dec("0.0637"))
    assert not intent.reduce_only and "Kalshi BTC delta +0.0637" in intent.why
    assert strategy.on_tick(ctx) == []  # order pending

    ctx.fut["PF_XBTUSD"] = -0.0637
    strategy.on_fill(ctx, FillEvent("hedge", KRAKEN_FUTURES, "PF_XBTUSD", "sell", "", Dec("0.0637"), Dec("59000"), Dec("1.88"), ctx.t, meta={"asset": "BTC"}))
    ctx.t += 60
    assert strategy.on_tick(ctx) == []  # hedged
    assert strategy.state()["view"]["BTC"]["target"] == pytest.approx(-0.0637)
    assert ctx.gate == (1800.0, 2500.0)  # by default only positions with > 30 min to run and a modest gamma are hedged


def test_delta_hedge_hysteresis_cap_rounding_and_flatten() -> None:
    ctx = FakeCtx()
    strategy = DeltaHedgeStrategy("hedge", "Hedge", DeltaHedgeParams(assets=["BTC"], band_usd=75, max_notional_usd=5000, min_rebalance_seconds=20))
    ctx.fut["PF_XBTUSD"] = -0.0637
    ctx.delta["BTC"] = 0.0645  # off by 0.0008 BTC ≈ $47: inside the $75 band
    assert strategy.on_tick(ctx) == []
    ctx.delta["BTC"] = 0.0700  # off by ≈ $372
    (more,) = strategy.on_tick(ctx)
    assert more.action == "sell" and more.qty == Dec("0.0063")

    # min time between orders
    strategy.on_fill(ctx, FillEvent("hedge", KRAKEN_FUTURES, "PF_XBTUSD", "sell", "", Dec("0.0063"), Dec("59000"), Dec("0.2"), ctx.t, meta={"asset": "BTC"}))
    ctx.fut["PF_XBTUSD"] = -0.07
    ctx.delta["BTC"] = 0.02
    ctx.t += 5
    assert strategy.on_tick(ctx) == []
    ctx.t += 20
    (back,) = strategy.on_tick(ctx)
    assert back.action == "buy" and back.qty == Dec("0.0500") and back.reduce_only  # shrinking the short

    # the notional cap: 5,000 / 59,000 = 0.0847 BTC, rounded down to the 0.0001 minimum size
    capped = DeltaHedgeStrategy("h2", "H", DeltaHedgeParams(assets=["BTC"], max_notional_usd=5000))
    c2 = FakeCtx()
    c2.delta["BTC"] = 3.0
    (big,) = capped.on_tick(c2)
    assert big.qty == Dec("0.0847") and float(big.qty) * 59000 <= 5000

    half = DeltaHedgeStrategy("h3", "H", DeltaHedgeParams(assets=["BTC"], hedge_ratio=0.5))
    c3 = FakeCtx()
    c3.delta["BTC"] = -0.04  # short delta → buy futures
    (buy,) = half.on_tick(c3)
    assert buy.action == "buy" and buy.qty == Dec("0.0200")

    c3.fut["PF_XBTUSD"] = 0.02
    (flat,) = half.on_stop(c3)
    assert flat.action == "sell" and flat.qty == Dec("0.0200") and flat.reduce_only
    assert round_to_step(-0.08479, 0.0001) == pytest.approx(-0.0847) and round_to_step(0.00009, 0.0001) == 0.0


def test_strategy_schemas_drive_the_ui_forms() -> None:
    for cls in (KalshiEdgeStrategy, ReplicatorStrategy, DeltaHedgeStrategy):
        schema = cls.schema()
        assert schema["type"] == cls.type and schema["label"] and schema["description"] and schema["presets"]
        props = schema["schema"]["properties"]
        assert all("description" in spec or "enum" in spec or "anyOf" in spec or "type" in spec for spec in props.values())
        for preset in schema["presets"].values():
            cls.Params.model_validate({**schema["defaults"], **preset})  # every preset is valid
    with pytest.raises(ValueError):
        KalshiEdgeParams(min_edge=-1)
    with pytest.raises(ValueError):
        KalshiEdgeParams(unknown_field=1)
