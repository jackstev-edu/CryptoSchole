"""The order path end to end: strategy → risk → adapter → ledger; kill switch; engine toggle; hedging."""

from __future__ import annotations

import asyncio
from decimal import Decimal as Dec

import pytest

from cryptoschole.db import Checkpoint, Fill, ReplicatorPoint, StrategyRow
from cryptoschole.engine.engine import STRATEGY_TYPES, Engine
from cryptoschole.engine.strategies.base import KALSHI, KRAKEN_SPOT, OrderIntent
from cryptoschole.safety import KillSwitchEngaged, SafetyViolation


async def settle_tasks(engine: Engine) -> None:
    while engine._tasks:
        await asyncio.gather(*list(engine._tasks))


async def test_a_trade_is_explained_and_fully_snapshotted(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    await world.engine.tick()

    (decision,) = world.decisions(action="buy")
    assert decision.status == "filled" and decision.mode == "shadow" and decision.venue == KALSHI and decision.strategy_id == "edge"
    # "Bought 58.52 YES @ $0.41: model 0.50, fee 1.7¢, edge 6.7¢ ≥ 3.0¢"
    assert decision.why.startswith("Bought ") and " YES @ $0.41: model 0.50, fee " in decision.why and decision.why.endswith("≥ 3.0¢")
    snap = decision.snapshot
    for key in ("S", "K_lo", "sigma", "sigma_source", "tau_s", "model", "p_model", "yes_bid", "yes_ask", "fee_per_contract", "edge",
                "fill_qty", "fill_price", "fill_fee", "bankroll", "kelly_fraction"):
        assert snap.get(key) is not None, key
    assert decision.risk["approved"] and decision.risk["checks"]["kill_switch"] is True
    (pos,) = world.portfolio.positions()
    assert pos.symbol == market.ticker and pos.qty == decision.qty and pos.entry_edge == pytest.approx(snap["edge"])
    with world.db.session() as s:
        fill = s.get(Fill, 1)
    assert fill.decision_id == decision.id and fill.strategy_id == "edge"

    await world.engine.tick()
    assert len(world.decisions(action="buy")) == 1  # one position per market: no second order


async def test_engine_stopped_means_no_trading_but_checkpoints_still_recorded(world, fake_clock) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    world.engine.set_running(False)
    fake_clock.advance(1)  # tau = 1799 s: just inside the T−30 min checkpoint
    await world.engine.tick()
    assert world.portfolio.positions() == []
    with world.db.session() as s:
        from sqlmodel import select

        marks = [c.minutes for c in s.exec(select(Checkpoint)).all()]
    assert marks == [30]
    assert world.db.get_kv("engine_running") is False

    world.engine.set_running(True)
    await world.engine.tick()
    assert len(world.portfolio.positions()) == 1
    # the toggle is remembered across restarts
    world.engine.set_running(False)
    reborn = Engine(config=world.config, bus=world.bus, db=world.db, spot=world.spot, vol=world.vol, kalshi=world.kalshi, pricing=world.pricing,
                    portfolio=world.portfolio, risk=world.risk, kalshi_adapter=world.adapter, kraken=world.kraken)
    assert reborn.running is False


async def test_kill_switch_cancels_stops_and_latches(world) -> None:
    market = world.add_market(58999.99, "0.3900", "0.4100")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    world.engine.create_strategy("kalshi_delta_hedge", "Hedge", {}, strategy_id="hedge", status="paused")
    await world.adapter.execute(OrderIntent("edge", KALSHI, market.ticker, "buy", Dec("5"), side="yes", limit_price=Dec("0.40"), post_only=True))
    await world.sim.spot_order("BTCUSD", "buy", 0.01, "limit", 50000.0)
    assert world.adapter.resting() and world.sim.spot_open

    result = await world.engine.kill("test")
    assert result == {"engaged": True, "cancelled": 2, "stopped": ["edge", "hedge"]}
    assert world.adapter.resting() == [] and world.sim.spot_open == []
    assert world.engine.status == {"edge": "stopped", "hedge": "stopped"}
    assert world.risk.killed and world.engine.summary()["kill_switch"]["engaged"]

    # nothing trades while latched: not the loop, not a direct submit, not a strategy start
    await world.engine.tick()
    blocked = await world.engine.submit(OrderIntent("edge", KALSHI, market.ticker, "buy", Dec("5"), side="yes", limit_price=Dec("0.41"),
                                                    ref_price=0.41, ages={"spot": 1.0}, why="Buy 5 YES"))
    assert blocked.status == "rejected" and "kill switch is engaged" in blocked.why
    assert world.portfolio.positions() == []
    with pytest.raises(KillSwitchEngaged):
        world.engine.start_strategy("edge")
    with pytest.raises(KillSwitchEngaged):
        world.engine.set_running(True)
    kill_rows = world.decisions(action="kill")
    assert len(kill_rows) == 1 and "KILL SWITCH engaged" in kill_rows[0].why

    world.engine.rearm()
    assert not world.risk.killed and world.engine.status["edge"] == "stopped"  # re-arming does not restart anything
    world.engine.start_strategy("edge")
    await world.engine.tick()
    assert len(world.portfolio.positions()) == 1


async def test_risk_rejections_are_logged_once_with_the_reason(world) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.spot.ages["BTC"] = 60.0  # the spot feed went quiet
    world.engine.create_strategy("kalshi_edge", "Edge", {"reentry_cooldown_seconds": 0}, strategy_id="edge", status="running")
    await world.engine.tick()
    world.clock.advance(31)
    await world.engine.tick()
    rejected = world.decisions(status="rejected")
    assert len(rejected) == 1  # the same refusal is not written twice within a minute
    assert rejected[0].why.startswith("Blocked by risk (stale data (spot 60s old; limit 15s)). Wanted to: buy ")
    assert rejected[0].risk["approved"] is False and world.portfolio.positions() == []
    world.engine._flush_skips()
    from cryptoschole.evaluation.settlement import load_skips

    assert load_skips(world.db, "edge").get("risk: stale data", 0) >= 1


async def test_position_limit_from_risk_config_caps_the_strategy(world) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.config.risk.kalshi.max_position_per_market_usd = 10
    world.engine.create_strategy("kalshi_edge", "Edge", {"max_position_usd": 25}, strategy_id="edge", status="running")
    await world.engine.tick()
    (decision,) = world.decisions(status="rejected")
    assert "position limit" in decision.why and world.portfolio.positions() == []


async def test_event_cap_holds_across_ticks_and_counts_resting_bids(world) -> None:
    for strike, bid, ask in ((58989.99, "0.4100", "0.4200"), (58999.99, "0.4000", "0.4100"), (59009.99, "0.3900", "0.4000")):
        world.add_market(strike, bid, ask)
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {"max_orders_per_tick": 5}, strategy_id="edge", status="running")
    for _ in range(4):
        await world.engine.tick()
        await settle_tasks(world.engine)
        world.clock.advance(40)
        for market in world.event.markets.values():
            market.book.ts = world.clock()
    positions = world.portfolio.positions()
    # two full stakes, then the third strike only gets the few dollars left under the cap: not 3 × $25
    assert len(positions) == 3 and 45.0 < sum(float(p.cost) for p in positions) <= 50.0
    assert world.decisions(status="rejected") == []  # the strategy sizes inside the cap instead of being refused
    totals, keys = world.engine.event_exposure("KXBTCD-E-T59009.99")
    assert set(totals) == {"BTC 2027-01-15 08:30Z"} and keys["KXBTCD-E-T59009.99"] == "BTC 2027-01-15 08:30Z"
    assert totals["BTC 2027-01-15 08:30Z"] == pytest.approx(sum(float(p.cost) for p in positions))

    # an order the strategy did not size (or a second strategy) is refused by the risk manager itself
    extra = OrderIntent(strategy_id="other", venue=KALSHI, symbol="KXBTCD-E-T59009.99", action="buy", side="yes", qty=Dec("30"),
                        order_type="limit", limit_price=Dec("0.40"), ref_price=0.40, ages={"spot": 1.0})
    decision = await world.engine.submit(extra)
    assert decision.status == "rejected" and "event limit" in decision.why

    # a resting bid counts toward the event before it fills
    world.config.risk.kalshi.max_exposure_per_event_usd = 500
    resting = OrderIntent(strategy_id="other", venue=KALSHI, symbol="KXBTCD-E-T59009.99", action="buy", side="yes", qty=Dec("20"),
                          order_type="limit", limit_price=Dec("0.30"), post_only=True, ttl_seconds=60, ref_price=0.30, ages={"spot": 1.0})
    before = world.engine.event_exposure()[0]["BTC 2027-01-15 08:30Z"]
    assert (await world.engine.submit(resting)).status == "placed"
    assert world.engine.event_exposure()[0]["BTC 2027-01-15 08:30Z"] == pytest.approx(before + 6.0)


async def test_hedge_gate_leaves_out_short_dated_and_high_gamma_positions(world) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    await world.engine.tick()
    await settle_tasks(world.engine)
    (pos,) = world.portfolio.positions()
    ctx = world.engine.ctx
    ctx.begin_tick()
    full = ctx.kalshi_delta("BTC")
    assert full > 0
    assert ctx.kalshi_delta("BTC", 300.0, None) == pytest.approx(full)  # 30 minutes to run: outside the last five
    assert ctx.kalshi_delta("BTC", 1800.0, None) == 0.0  # not MORE than 30 minutes to run: left unhedged
    quote = ctx.quote(world.kalshi.find(pos.symbol))
    swing = abs(float(pos.qty) * quote.greeks.gamma) * quote.spot**2 * 0.01  # dollars of delta per 1% move
    assert ctx.kalshi_delta("BTC", 300.0, swing * 1.01) == pytest.approx(full)
    assert ctx.kalshi_delta("BTC", 300.0, swing * 0.99) == 0.0


async def test_unfilled_orders_are_recorded_and_can_be_retried(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    market.book.no_bids.clear()  # the ask vanished between the quote and the order
    market.yes_ask = Dec("0.41")
    market.listing_ts = world.clock() + 5  # listing still shows it
    await world.engine.tick()
    (decision,) = world.decisions(action="buy")
    assert decision.status == "unfilled" and decision.why.startswith("No fill (no liquidity at or better than the limit price). Wanted to: buy ")
    assert world.engine.strategies["edge"].pending == {}  # free to try again


async def test_a_safety_violation_trips_the_kill_switch(world) -> None:
    await world.ready_kraken()

    async def bad_order(*args, **kwargs):
        raise SafetyViolation("kraken paper buy answered with mode='live'")

    world.kraken.spot_order = bad_order
    decision = await world.engine.submit(OrderIntent("x", KRAKEN_SPOT, "BTCUSD", "buy", Dec("0.01"), ref_price=59000.0, ages={"spot": 1.0}, why="Buy 0.01 BTC"))
    assert decision.status == "error" and decision.why.startswith("SAFETY STOP")
    assert world.risk.killed and "safety violation" in world.risk.kill_state()["reason"]


async def test_kalshi_position_is_delta_hedged_with_futures_and_unwound_at_settlement(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    world.engine.create_strategy("kalshi_delta_hedge", "Hedge", {"band_usd": 10, "max_notional_usd": 8000, "ignore_last_seconds": 300, "max_gamma_usd_per_pct": None},
                                 strategy_id="hedge", status="running")
    await world.engine.tick()  # edge buys YES; the hedge may already see it
    await settle_tasks(world.engine)
    await world.engine.tick()
    await settle_tasks(world.engine)

    (pos,) = world.portfolio.positions()
    world.engine.ctx.begin_tick()
    delta = world.engine.ctx.kalshi_delta("BTC")
    assert delta == pytest.approx(float(pos.qty) * world.pricing.quote(market).greeks.delta)
    short = world.kraken.futures_position("PF_XBTUSD")
    assert short == pytest.approx(-delta, abs=0.0001) and short < 0
    (hedge,) = world.decisions(strategy_id="hedge", status="filled")
    assert hedge.why.startswith("Sold ") and "PF_XBTUSD" in hedge.why and hedge.mode == "sim"

    # the market settles: the Kalshi delta disappears and the hedge is bought back
    world.portfolio.settle(market.ticker, "yes")
    world.clock.advance(60)
    await world.engine.tick()
    await settle_tasks(world.engine)
    assert world.kraken.futures_position("PF_XBTUSD") == pytest.approx(0.0, abs=1e-9)
    assert world.sim.fut_fills[-1]["side"] == "long"


async def test_replicator_runs_on_the_spot_paper_account_and_logs_telemetry(world) -> None:
    await world.ready_kraken()
    world.vol.value = 0.5
    world.engine.create_strategy("replicator", "Call", {"quantity": 0.05, "sigma_source": "manual", "manual_sigma": 0.5}, strategy_id="rep", status="running")
    await world.engine.tick()
    await settle_tasks(world.engine)
    held = world.kraken.spot_balance("BTC")
    state = world.engine.describe("rep")["state"]
    assert held == pytest.approx(state["target"], abs=1e-6) and state["held"] == pytest.approx(held) and state["trades"] == 1
    (decision,) = world.decisions(strategy_id="rep")
    assert decision.status == "filled" and decision.why.startswith("Bought ") and "target Δ·Q" in decision.why
    assert state["fees"] == pytest.approx(held * 59000 * 0.0026, rel=1e-6)  # the paper engine's 0.26% taker fee

    world.clock.advance(20)
    await world.engine.tick()
    with world.db.session() as s:
        from sqlmodel import select

        point = s.exec(select(ReplicatorPoint).order_by(ReplicatorPoint.id.desc())).first()
    assert point.strategy_id == "rep" and point.held == pytest.approx(held) and point.hedge_error == pytest.approx(-state["fees"], abs=0.5)

    await world.engine.stop_strategy("rep")  # stopping sells the hedge
    assert world.kraken.spot_balance("BTC") == pytest.approx(0.0, abs=1e-9) and world.engine.status["rep"] == "stopped"


async def test_daily_loss_auto_pauses_every_strategy(world) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    world.engine.create_strategy("replicator", "Call", {}, strategy_id="rep", status="running")
    world.engine.day_pnl = lambda: -200.0  # worse than the $150 limit
    await world.engine.tick()
    assert world.engine.status == {"edge": "paused", "rep": "paused"}
    assert world.engine.describe("edge")["note"] == "auto-paused: daily loss limit"
    assert world.portfolio.positions() == []
    (row,) = world.decisions(action="risk")
    assert "Daily loss limit hit ($200.00 ≥ $150.00)" in row.why


async def test_strategy_crud_seeding_and_persistence(world) -> None:
    await world.ready_kraken()
    world.engine.load_strategies()  # first run: seeds from defaults
    assert set(world.engine.strategies) == {"kalshi-edge", "kalshi-hedge", "replicator-btc"}
    assert world.engine.status == {"kalshi-edge": "running", "kalshi-hedge": "stopped", "replicator-btc": "stopped"}
    assert set(STRATEGY_TYPES) == {"kalshi_edge", "replicator", "kalshi_delta_hedge"}

    created = world.engine.create_strategy("kalshi_edge", "Fat tails", {"model": "student_t"})
    assert created.id == "kalshi-edge-1" and world.engine.describe(created.id)["params"]["model"] == "student_t"
    world.engine.update_strategy(created.id, name="Renamed", params={"model": "lognormal", "min_edge": 0.05})
    assert world.engine.describe(created.id)["name"] == "Renamed" and world.engine.describe(created.id)["params"]["min_edge"] == 0.05
    with pytest.raises(ValueError):
        world.engine.create_strategy("nope", "x", {})
    with pytest.raises(ValueError):
        world.engine.create_strategy("kalshi_edge", "bad", {"min_edge": 5})
    with pytest.raises(KeyError):
        world.engine.start_strategy("missing")

    world.engine.pause_strategy("kalshi-edge")
    world.engine.flush()
    reborn = Engine(config=world.config, bus=world.bus, db=world.db, spot=world.spot, vol=world.vol, kalshi=world.kalshi, pricing=world.pricing,
                    portfolio=world.portfolio, risk=world.risk, kalshi_adapter=world.adapter, kraken=world.kraken)
    reborn.load_strategies()
    assert reborn.status["kalshi-edge"] == "paused" and reborn.strategies[created.id].name == "Renamed"

    await world.engine.delete_strategy(created.id)
    with world.db.session() as s:
        assert s.get(StrategyRow, created.id) is None
    assert created.id not in world.engine.strategies


async def test_a_crashing_strategy_is_paused_not_fatal(world) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    bad = world.engine.create_strategy("kalshi_edge", "Bad", {}, strategy_id="bad", status="running")
    world.engine.create_strategy("kalshi_edge", "Good", {}, strategy_id="good", status="running")
    bad.on_tick = lambda ctx: (_ for _ in ()).throw(RuntimeError("boom"))
    await world.engine.tick()
    assert world.engine.status["bad"] == "paused" and "boom" in world.engine.describe("bad")["note"]
    assert [p.strategy_id for p in world.portfolio.positions()] == ["good"]


async def test_equity_and_marks(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    await world.engine.tick()
    equity = world.engine.equity()
    (pos,) = world.portfolio.positions()
    # marked at the bid: we paid 41¢ + fees, can sell at 40¢
    expected = 1000 - float(pos.fees) - float(pos.qty) * 0.01
    assert equity["kalshi"]["equity"] == pytest.approx(expected)
    assert equity["kraken_spot"]["equity"] == 10000.0 and equity["kraken_futures"]["equity"] == 10000.0
    assert equity["total"]["equity"] == pytest.approx(20000 + expected) and equity["total"]["start"] == 21000.0

    # after expiry but before Kalshi's result, the position is marked with our own 60 s average
    world.clock.advance(1801)
    world.spot.default_mean = (59100.0, 60)
    assert world.engine.mark(pos) == Dec(1)
    world.spot.default_mean = (58900.0, 60)
    assert world.engine.mark(pos) == Dec(0)
    world.spot.default_mean = (None, 0)
    assert world.engine.mark(pos) is None
    assert market.ticker == pos.symbol


def test_risk_refusals_are_counted_under_stable_names() -> None:
    from cryptoschole.engine.engine import risk_label

    assert risk_label("cooling down for 238s after a loss (lost $25.00 on X)") == "cooldown after a loss"
    assert risk_label("cooling down for 12s after a loss (lost $40.00 on Y)") == "cooldown after a loss"
    assert risk_label("stale data (spot 60s old; limit 15s)") == "stale data"
    assert risk_label("position limit: $51.00 in T > $50.00") == "position limit"
    assert risk_label("exposure limit: $403.00 on kalshi > $400.00") == "exposure limit"
    assert risk_label("daily loss limit hit ($200.00 ≥ $150.00)") == "daily loss limit"
    assert risk_label("order rate limit (30/min)") == "order rate limit"
    assert risk_label("kill switch is engaged") == "kill switch engaged"
