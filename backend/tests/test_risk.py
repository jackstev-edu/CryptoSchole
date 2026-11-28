"""Every pre-trade risk check trips, and the kill switch latches until re-armed."""

from __future__ import annotations

from decimal import Decimal as Dec

import pytest

from cryptoschole.db import Database
from cryptoschole.engine.risk import RiskManager, RiskState
from cryptoschole.engine.strategies.base import KALSHI, KRAKEN_FUTURES, KRAKEN_SPOT, OrderIntent, event_key
from cryptoschole.safety import KillSwitchEngaged

FRESH = {"spot": 1.0, "vol": 2.0, "book": 3.0}


def order(venue: str = KALSHI, symbol: str = "T", qty: str = "10", price: float = 0.5, action: str = "buy", **kw) -> OrderIntent:
    return OrderIntent(strategy_id="s", venue=venue, symbol=symbol, action=action, side="yes" if venue == KALSHI else "", qty=Dec(qty),
                       ref_price=price, ages=kw.pop("ages", dict(FRESH)), **kw)


@pytest.fixture
def risk(config, db) -> RiskManager:
    return RiskManager(config, db)


def test_a_normal_order_is_approved_with_its_checks_recorded(risk) -> None:
    verdict = risk.check(order(), RiskState())
    assert verdict.approved and verdict.reasons == []
    assert verdict.checks["kill_switch"] is True and verdict.checks["order_usd"] == 5.0
    assert verdict.as_dict()["approved"] is True


def test_kill_switch_blocks_everything_and_latches_across_restarts(config, tmp_path, fake_clock) -> None:
    db = Database(tmp_path / "ledger.db")
    risk = RiskManager(config, db)
    risk.engage_kill("test")
    for intent in (order(), order(reduce_only=True), order(KRAKEN_SPOT, "BTCUSD", "0.01", 59000.0), order(KRAKEN_FUTURES, "PF_XBTUSD", "0.01", 59000.0)):
        verdict = risk.check(intent, RiskState())
        assert not verdict.approved and verdict.reasons == ["kill switch is engaged"]
    with pytest.raises(KillSwitchEngaged):
        risk.assert_not_killed()

    # "restart": a new manager on the same database is still latched
    reborn = RiskManager(config, Database(tmp_path / "ledger.db"))
    assert reborn.killed and reborn.kill_state()["reason"] == "test"
    assert not reborn.check(order(), RiskState()).approved
    reborn.rearm()
    assert not reborn.killed and reborn.check(order(), RiskState()).approved
    assert not RiskManager(config, Database(tmp_path / "ledger.db")).killed


def test_stale_data_guard(risk) -> None:
    stale = risk.check(order(ages={"spot": 1.0, "vol": 40.0, "book": 2.0}), RiskState())
    assert not stale.approved and "stale data (vol 40s old; limit 15s)" in stale.reasons[0]
    missing = risk.check(order(ages={"spot": None}), RiskState())
    assert not missing.approved and "spot missing" in missing.reasons[0]
    # reduce-only orders are not exempt: never trade on stale prices
    assert not risk.check(order(ages={"spot": 99.0}, reduce_only=True), RiskState()).approved
    assert risk.check(order(ages={"spot": 14.9}), RiskState()).approved


def test_max_orders_per_minute(config, risk, fake_clock) -> None:
    config.risk.max_orders_per_minute = 3
    assert all(risk.check(order(), RiskState()).approved for _ in range(3))
    blocked = risk.check(order(), RiskState())
    assert not blocked.approved and blocked.reasons == ["order rate limit (3/min)"]
    fake_clock.advance(61)
    assert risk.check(order(), RiskState()).approved
    # rejected orders do not consume the budget
    assert risk.status()["orders_last_minute"] == 1


def test_daily_loss_limit_blocks_new_risk_but_not_risk_reduction(config, risk) -> None:
    config.risk.max_daily_loss_usd = 150
    losing = RiskState(day_pnl=-150.01)
    verdict = risk.check(order(), losing)
    assert not verdict.approved and "daily loss limit hit" in verdict.reasons[0]
    assert risk.check(order(action="sell", reduce_only=True), losing).approved
    assert risk.check(order(), RiskState(day_pnl=-149.0)).approved
    assert risk.daily_loss_breached(-150.0) and not risk.daily_loss_breached(-149.99)


def test_cooldown_after_a_large_loss(config, risk, fake_clock) -> None:
    risk.on_realized(-10.0, "small loss")  # below the trigger
    assert risk.check(order(), RiskState()).approved
    risk.on_realized(-30.0, "KXBTCD-X")
    verdict = risk.check(order(), RiskState())
    assert not verdict.approved and "cooling down for 300s after a loss (lost $30.00 on KXBTCD-X)" in verdict.reasons[0]
    assert risk.check(order(reduce_only=True), RiskState()).approved
    assert risk.status()["cooldown_remaining_s"] == 300
    fake_clock.advance(301)
    assert risk.check(order(), RiskState()).approved
    risk.on_realized(+500.0)  # gains never trigger it
    assert risk.check(order(), RiskState()).approved


def test_position_and_exposure_limits_on_kalshi(config, risk) -> None:
    config.risk.kalshi.max_position_per_market_usd = 50
    config.risk.kalshi.max_total_exposure_usd = 400
    state = RiskState(position_usd={KALSHI: {"T": 45.0}}, exposure_usd={KALSHI: 100.0})
    verdict = risk.check(order(qty="12", price=0.5), state)  # +$6 → $51 in one market
    assert not verdict.approved and verdict.reasons == ["position limit: $51.00 in T > $50.00"]
    assert risk.check(order(qty="10", price=0.5), state).approved  # exactly $50 is allowed

    full = RiskState(position_usd={KALSHI: {"OTHER": 10.0}}, exposure_usd={KALSHI: 398.0})
    verdict = risk.check(order(qty="10", price=0.5), full)
    assert not verdict.approved and verdict.reasons == ["exposure limit: $403.00 on kalshi > $400.00"]


def test_event_limit_caps_one_coin_settling_at_one_time(config, risk) -> None:
    """Many strikes on the same expiry are close to one bet, so their cost is capped together."""
    btc, eth = "BTC 2027-01-15 08:00Z", "ETH 2027-01-15 08:00Z"
    assert event_key("BTC", 1799999990.0) == event_key("BTC", 1800000010.0) == "BTC 2027-01-15 08:00Z"  # same minute
    assert event_key("BTC", 1800000000.0) != event_key("BTC", 1800000900.0) and event_key("", 1.0) is None and event_key("BTC", None) is None
    config.risk.kalshi.max_exposure_per_event_usd = 50
    state = RiskState(position_usd={KALSHI: {"A": 25.0, "B": 20.0}}, exposure_usd={KALSHI: 45.0}, event_usd={btc: 45.0},
                      event_of={"A": btc, "B": btc, "C": btc, "E": eth})
    verdict = risk.check(order(symbol="C", qty="12", price=0.5), state)  # a third strike: +$6 → $51 on the event
    assert not verdict.approved and verdict.reasons == [f"event limit: $51.00 on {btc} > $50.00"]
    assert verdict.checks["event"] == btc and verdict.checks["event_exposure_usd"] == 45.0
    assert risk.check(order(symbol="C", qty="10", price=0.5), state).approved  # exactly $50 is allowed
    assert risk.check(order(symbol="E", qty="40", price=0.5), state).approved  # another coin is another event
    assert risk.check(order(symbol="A", qty="40", price=0.5, action="sell", reduce_only=True), state).approved  # cutting risk always passes
    config.risk.kalshi.max_exposure_per_event_usd = None
    assert risk.check(order(symbol="C", qty="12", price=0.5), state).approved  # no cap configured


def test_kraken_limits_are_directional(config, risk) -> None:
    config.risk.kraken_futures.max_position_per_market_usd = 8000
    config.risk.kraken_futures.max_total_exposure_usd = 12000
    short = RiskState(position_usd={KRAKEN_FUTURES: {"PF_XBTUSD": -7500.0}}, exposure_usd={KRAKEN_FUTURES: 7500.0})
    more_short = risk.check(order(KRAKEN_FUTURES, "PF_XBTUSD", "0.02", 59000.0, action="sell"), short)
    assert not more_short.approved and "position limit" in more_short.reasons[0]
    # buying back reduces the short, so it passes even though the position is near its limit
    assert risk.check(order(KRAKEN_FUTURES, "PF_XBTUSD", "0.02", 59000.0, action="buy"), short).approved

    config.risk.kraken_spot.max_position_per_market_usd = 6000
    long_spot = RiskState(position_usd={KRAKEN_SPOT: {"BTCUSD": 5900.0}}, exposure_usd={KRAKEN_SPOT: 5900.0})
    assert not risk.check(order(KRAKEN_SPOT, "BTCUSD", "0.01", 59000.0), long_spot).approved
    assert risk.check(order(KRAKEN_SPOT, "BTCUSD", "0.05", 59000.0, action="sell"), long_spot).approved
    assert risk.limits_for(KRAKEN_SPOT).max_position_per_market_usd == 6000


def test_several_failures_are_all_reported(config, risk) -> None:
    config.risk.kalshi.max_position_per_market_usd = 1
    verdict = risk.check(order(ages={"spot": 60.0}), RiskState(day_pnl=-1000.0))
    assert len(verdict.reasons) == 3
