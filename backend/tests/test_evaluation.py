"""Checkpoints, settlement scoring and the calibration / P&L metrics."""

from __future__ import annotations

import math
from decimal import Decimal as Dec

import pytest
from sqlmodel import select

from cryptoschole.db import Checkpoint, Settlement
from cryptoschole.engine.strategies.base import KALSHI, OrderIntent
from cryptoschole.evaluation import metrics
from cryptoschole.evaluation.metrics import ClosedTrade, Scored
from cryptoschole.evaluation.settlement import full_report, load_closed_trades, load_scored

# ----------------------------------------------------------------------------- pure metrics


def test_brier_and_log_loss() -> None:
    assert metrics.brier([1.0, 0.0], [1, 0]) == 0.0
    assert metrics.brier([0.5, 0.5], [1, 0]) == 0.25
    assert metrics.brier([0.8, 0.3, 0.6], [1, 0, 0]) == pytest.approx((0.04 + 0.09 + 0.36) / 3)
    assert metrics.log_loss([0.5, 0.5], [1, 0]) == pytest.approx(math.log(2))
    assert metrics.log_loss([0.8, 0.3], [1, 0]) == pytest.approx(-(math.log(0.8) + math.log(0.7)) / 2)
    assert metrics.log_loss([0.0], [1]) == pytest.approx(-math.log(1e-6))  # clipped, never infinite
    assert metrics.brier([], []) is None and metrics.log_loss([], []) is None


def test_wilson_interval_and_reliability_bins() -> None:
    lo, hi = metrics.wilson_interval(50, 100)
    assert lo == pytest.approx(0.4038, abs=1e-3) and hi == pytest.approx(0.5962, abs=1e-3)
    assert metrics.wilson_interval(0, 10)[0] == 0.0 and metrics.wilson_interval(10, 10)[1] == 1.0
    assert metrics.wilson_interval(0, 0) == (0.0, 1.0)

    probs = [0.05, 0.08, 0.55, 0.52, 0.58, 0.95, 1.0]
    outcomes = [0, 0, 1, 0, 1, 1, 1]
    bins = metrics.reliability(probs, outcomes)
    assert len(bins) == 10 and sum(b["n"] for b in bins) == 7
    assert bins[0]["n"] == 2 and bins[0]["realized"] == 0.0 and bins[0]["predicted"] == pytest.approx(0.065)
    assert bins[5]["n"] == 3 and bins[5]["realized"] == pytest.approx(2 / 3) and bins[5]["ci_low"] < 2 / 3 < bins[5]["ci_high"]
    assert bins[9]["n"] == 2  # p = 1.0 lands in the top bin
    assert bins[3]["n"] == 0 and bins[3]["realized"] is None and bins[3]["ci_low"] is None


def test_model_and_market_are_scored_on_the_same_rows() -> None:
    rows = [
        Scored("KXBTCD", 30, 1, 0.9, 0.85, 0.6),
        Scored("KXBTCD", 30, 0, 0.1, 0.15, 0.4),
        Scored("KXBTCD", 5, 1, 0.7, 0.7, None),  # no market mid → excluded from the comparison
        Scored("KXETHD", 5, 0, 0.2, 0.2, 0.3),
    ]
    report = metrics.calibration_report(rows)
    overall = report["overall"]
    assert overall["n"] == 3 and overall["n_all"] == 4 and overall["yes_rate"] == pytest.approx(1 / 3)
    assert overall["lognormal"]["brier"] == pytest.approx((0.01 + 0.01 + 0.04) / 3)
    assert overall["market"]["brier"] == pytest.approx((0.16 + 0.16 + 0.09) / 3)
    assert set(report["by_series"]) == {"KXBTCD", "KXETHD"} and report["by_series"]["KXBTCD"]["n"] == 2
    assert list(report["by_minutes"]) == ["30", "5"]  # furthest from expiry first
    assert len(report["reliability"]["model"]) == 10 and len(report["reliability"]["market"]) == 10


def test_trade_report_statistics() -> None:
    day = 86400.0
    trades = [
        ClosedTrade(ts=1 * day + 10, pnl=6.0, cost=4.0, fees=0.2, qty=10, entry_edge=0.05, won=True, series="KXBTCD"),
        ClosedTrade(ts=1 * day + 20, pnl=-4.2, cost=4.0, fees=0.2, qty=10, entry_edge=0.04, won=False),
        ClosedTrade(ts=2 * day + 5, pnl=-3.0, cost=3.0, fees=0.1, qty=5, entry_edge=0.03, won=False),
        ClosedTrade(ts=3 * day + 5, pnl=7.0, cost=3.0, fees=0.1, qty=10, entry_edge=None, won=True),
    ]
    report = metrics.trade_report(trades, {"edge below minimum": 40, "spread too wide": 7})
    assert report["n"] == 4 and report["pnl"] == pytest.approx(5.8) and report["fees"] == pytest.approx(0.6)
    assert report["hit_rate"] == 0.5 and report["days"] == 3
    assert [p["equity"] for p in report["curve"]] == pytest.approx([6.0, 1.8, -1.2, 5.8])
    assert report["max_drawdown"] == pytest.approx(7.2)  # from +6.0 down to −1.2
    assert report["avg_edge_at_entry"] == pytest.approx((0.05 * 10 + 0.04 * 10 + 0.03 * 5) / 25)
    assert report["avg_realized_per_contract"] == pytest.approx(5.8 / 35)
    assert report["return_on_stake"] == pytest.approx(5.8 / 14)
    daily = [1.8, -3.0, 7.0]
    mean = sum(daily) / 3
    sd = math.sqrt(sum((x - mean) ** 2 for x in daily) / 2)
    assert report["sharpe_daily"] == pytest.approx(mean / sd * math.sqrt(365))
    assert list(report["skips"]) == ["edge below minimum", "spread too wide"] and report["skipped_total"] == 47

    empty = metrics.trade_report([])
    assert empty["n"] == 0 and empty["hit_rate"] is None and empty["sharpe_daily"] is None and empty["max_drawdown"] == 0.0
    assert metrics.sharpe_daily([1.0, 1.0]) is None and metrics.max_drawdown([1, 3, 2, 5, 1]) == 4


def test_verdict_does_not_hide_bad_results() -> None:
    worse = [Scored("KXBTCD", 30, i % 2, 0.5 + (0.3 if i % 2 == 0 else -0.3), 0.5, 0.5 + (0.2 if i % 2 else -0.2)) for i in range(312)]
    calibration = metrics.calibration_report(worse)
    losing = metrics.trade_report([ClosedTrade(ts=100.0, pnl=-41.0, cost=100.0, fees=3.0, qty=200, entry_edge=0.04, won=False)])
    card = metrics.verdict(calibration, losing)
    assert card["tone"] == "bad"
    assert card["headline"].startswith("Over 312 settled checkpoints on markets, the lognormal model was less calibrated than the market (Brier ")
    assert "Simulated P&L after fees: −$41.00 on 1 settled trade (0% won)." in card["detail"]

    better = [Scored("KXBTCD", 30, i % 2, 0.9 if i % 2 else 0.1, 0.5, 0.6 if i % 2 else 0.4) for i in range(40)]
    good = metrics.verdict(metrics.calibration_report(better), metrics.trade_report([ClosedTrade(1.0, 12.5, 30.0, 1.0, 50, 0.05, True)]))
    assert good["tone"] == "good" and "better calibrated than the market" in good["headline"]
    assert "+$12.50" in good["detail"] and "With only 40 observations this is noise, not evidence." in good["detail"]

    none = metrics.verdict(metrics.calibration_report([]), metrics.trade_report([]))
    assert none["tone"] == "neutral" and none["headline"] == "No settled markets yet."


# ----------------------------------------------------------------------------- checkpoints + settlement


def test_checkpoints_are_taken_once_per_mark(world, fake_clock) -> None:
    world.add_market(58999.99, "0.4000", "0.4100")
    one_sided = world.add_market(59499.99, "0.0000", "0.0100")
    assert world.checkpoints.record_due() == 2  # tau is exactly 1800 s: the T−30 mark
    assert world.checkpoints.record_due() == 0  # not twice
    fake_clock.advance(60)
    assert world.checkpoints.record_due() == 0  # T−29: between marks
    fake_clock.advance(1800 - 60 - 15 * 60 + 1)  # tau = 899 s
    assert world.checkpoints.record_due() == 2
    with world.db.session() as s:
        rows = list(s.exec(select(Checkpoint).order_by(Checkpoint.id)).all())
    assert [(r.minutes, round(r.tau_s)) for r in rows] == [(30, 1800), (30, 1800), (15, 899), (15, 899)]
    first = rows[0]
    assert first.p_market == pytest.approx(0.405) and first.yes_bid == 0.40 and first.yes_ask == 0.41 and first.spot == 59000.0
    assert 0.45 < first.p_lognormal < 0.5 and first.inputs["sigma"] == 0.6 and first.outcome is None
    assert rows[1].ticker == one_sided.ticker and rows[1].p_market is None  # no bid → no mid, model still logged
    assert world.checkpoints.open_tickers() == {first.ticker, one_sided.ticker}

    # a restarted recorder knows what has been taken
    from cryptoschole.evaluation.checkpoints import CheckpointRecorder

    again = CheckpointRecorder(world.config, world.db, world.kalshi, world.pricing)
    assert again.record_due() == 0 and again.open_tickers() == world.checkpoints.open_tickers()


async def test_settlement_scores_checkpoints_pays_positions_and_measures_the_basis(world, fake_clock) -> None:
    winner = world.add_market(58999.99, "0.4000", "0.4100")
    loser = world.add_market(59099.99, "0.2000", "0.2100")
    fake_clock.advance(1)
    world.checkpoints.record_due()
    for market, price in ((winner, "0.41"), (loser, "0.21")):
        await world.adapter.execute(OrderIntent("edge", KALSHI, market.ticker, "buy", Dec("10"), side="yes", limit_price=Dec(price), edge=0.05, p_model=0.5))

    fake_clock.advance(1900)
    winner.result, winner.expiration_value = "yes", 59051.20
    loser.result, loser.expiration_value = "no", 59051.20
    world.spot.default_mean = (59049.70, 60)  # our own average of the proxy over the same minute
    summary = world.settlement.on_event_settled(world.event, [winner, loser])
    assert summary["checkpoints_scored"] == 2 and summary["positions_settled"] == 2
    assert summary["basis"] == pytest.approx(-1.50)

    with world.db.session() as s:
        outcomes = {c.ticker: c.outcome for c in s.exec(select(Checkpoint)).all()}
        settlement = s.get(Settlement, winner.ticker)
    assert outcomes == {winner.ticker: 1, loser.ticker: 0}
    assert settlement.result == "yes" and settlement.expiration_value == 59051.20 and settlement.proxy_value == 59049.70
    assert settlement.basis == pytest.approx(-1.50)
    assert world.checkpoints.open_tickers() == set() and world.portfolio.positions() == []

    win, lose = world.decisions(action="settle")
    assert win.status == "settled" and win.why.startswith("Settled YES (index average 59,051.20): 10 YES bought @ $0.41 paid $1 each, P&L +$5.73 after $0.17 fees")
    assert lose.why.startswith("Settled NO (index average 59,051.20): 10 YES bought @ $0.21 expired worthless, P&L −$2.22")
    assert win.snapshot["won"] is True and win.snapshot["entry_edge"] == 0.05 and lose.snapshot["pnl"] == pytest.approx(-2.22)
    # 10×$1 − 10×0.41 − 0.17 fee = 5.73 ; −10×0.21 − 0.12 fee = −2.22
    assert world.portfolio.cash() == Dec("1000") + Dec("5.73") - Dec("2.22")

    trades = load_closed_trades(world.db)
    assert sorted(round(t.pnl, 2) for t in trades) == [-2.22, 5.73] and all(t.qty == 10 and t.entry_edge == 0.05 for t in trades)
    assert {t.won for t in trades} == {True, False}
    scored = load_scored(world.db)
    assert len(scored) == 2 and load_scored(world.db, series="KXETHD") == [] and len(load_scored(world.db, minutes=30)) == 2

    report = full_report(world.db)
    assert report["calibration"]["overall"]["n"] == 2 and report["trades"]["n"] == 2 and report["trades"]["pnl"] == pytest.approx(3.51)
    assert report["trades"]["hit_rate"] == 0.5 and report["series"] == ["KXBTCD"]
    assert report["basis"]["n"] == 1 and report["basis"]["mean"] == pytest.approx(-1.50) and report["basis"]["mean_abs"] == pytest.approx(1.50)
    assert "Over 2 settled checkpoints" in report["verdict"]["headline"] and "+$3.51" in report["verdict"]["detail"]
    import json

    json.dumps(report)  # the API returns this as-is


async def test_a_large_settlement_loss_starts_the_cooldown(world, fake_clock) -> None:
    world.config.risk.kalshi.max_position_per_market_usd = 500
    market = world.add_market(58999.99, "0.4000", "0.4100")
    await world.adapter.execute(OrderIntent("edge", KALSHI, market.ticker, "buy", Dec("100"), side="yes", limit_price=Dec("0.41")))
    fake_clock.advance(1900)
    market.result = "no"
    world.settlement.on_event_settled(world.event, [market])
    assert world.risk.status()["cooldown_remaining_s"] == 300 and "lost $42." in world.risk.status()["cooldown_reason"]
