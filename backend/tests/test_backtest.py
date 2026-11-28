"""Backtest: deterministic replay of synthetic history through the live engine and strategy classes."""

from __future__ import annotations

import math
import random
from decimal import Decimal as Dec

import pytest

from cryptoschole.backtest import runner
from cryptoschole.clients.public_data import Bar
from cryptoschole.clock import SECONDS_PER_YEAR as YEAR
from cryptoschole.clock import iso
from cryptoschole.engine.strategies.kalshi_edge import KalshiEdgeStrategy
from cryptoschole.engine.strategies.replicator import ReplicatorStrategy
from cryptoschole.pricing import binary

from .conftest import T0, kalshi_market

START = int(T0) - int(T0) % 3600  # top of an hour


def make_bars(minutes: int, sigma: float = 0.6, seed: int = 3, s0: float = 59000.0) -> list[Bar]:
    rng = random.Random(seed)
    step = sigma * math.sqrt(60 / YEAR)
    bars, price = [], s0
    for i in range(minutes):
        close = price * math.exp(step * rng.gauss(0, 1))
        bars.append(Bar(START + 60 * i, price, max(price, close) * 1.0002, min(price, close) * 0.9998, close))
        price = close
    return bars


def make_event(bars: list[Bar], hour: int, *, bias: float, seed: int) -> dict:
    """An hourly above/below event whose quotes are the fair value shifted by ``bias`` (so the model sees edge)."""
    rng = random.Random(seed)
    open_ts, close_ts = START + 3600 * hour, START + 3600 * (hour + 1)
    at = lambda ts: bars[(int(ts) - START) // 60 - 1].close  # noqa: E731 - price known at ts
    settle = at(close_ts)
    ref = round(at(open_ts) / 100) * 100
    markets = []
    for strike in (ref - 100.01, ref - 0.01, ref + 99.99):
        quotes = []
        for t in range(open_ts + 60, close_ts + 1, 60):
            fair = binary.prob_above(at(t), strike + 0.005, 0.6, max(close_ts - t, 61))
            mid = min(0.97, max(0.03, fair + bias + rng.uniform(-0.01, 0.01)))
            bid, ask = round(mid - 0.01, 2), round(mid + 0.01, 2)
            quotes.append((t, Dec(str(bid)), Dec(str(ask))))
        raw = kalshi_market(f"KXBTCD-H{hour}-T{strike:.2f}", event=f"KXBTCD-H{hour}", floor=strike, open_time=iso(open_ts), close_time=iso(close_ts),
                            status="finalized", result="yes" if settle >= strike + 0.005 else "no", expiration_value=f"{settle:.2f}")
        markets.append({"raw": raw, "quotes": quotes})
    return {"event_ticker": f"KXBTCD-H{hour}", "series": "KXBTCD", "asset": "BTC", "open_ts": float(open_ts), "close_ts": float(close_ts),
            "markets": markets, "series_info": {"fee_type": "quadratic", "fee_multiplier": 1}}


async def run_kalshi(config, fake_clock, **params) -> dict:
    bars = make_bars(60 * 5)
    events = [make_event(bars, 2, bias=-0.08, seed=1), make_event(bars, 3, bias=+0.08, seed=2)]
    return await runner.replay_kalshi(config, {"depth": 100, "params": {"min_tau_seconds": 120}, **params}, bars={"BTC": bars},
                                      dvol={"BTC": [(START - 3600.0, 0.6)]}, events=events, sim_clock=fake_clock)


async def test_kalshi_backtest_trades_settles_and_reports(config, fake_clock) -> None:
    result = await run_kalshi(config, fake_clock)
    assert result["status"] == "done" and result["kind"] == "kalshi_edge" and "optimistic fills" in result["note"]
    summary = result["summary"]
    assert summary["events"] == 2 and summary["trades"] >= 2 and summary["checkpoints"] > 0
    assert summary["brier_model"] is not None and summary["brier_market"] is not None
    report = result["report"]
    assert report["trades"]["n"] == summary["trades"] and len(report["trades"]["curve"]) == summary["trades"]
    assert report["trades"]["pnl"] == pytest.approx(sum(e["pnl"] for e in result["events"]))
    assert set(report["calibration"]["by_minutes"]) <= {"50", "30", "15", "5", "1"}
    assert report["verdict"]["headline"] == "Too early to judge: 2 settlement times so far, and at least 20 are needed."
    assert len(result["equity"]) > 100 and result["equity"][0][1] == pytest.approx(1000.0, abs=30)
    assert result["equity"][-1][1] == pytest.approx(1000.0 + report["trades"]["pnl"])


async def test_backtest_is_deterministic_and_never_sees_the_future(config, fake_clock) -> None:
    first = await run_kalshi(config, fake_clock)
    second = await run_kalshi(config, fake_clock)
    assert first["summary"] == second["summary"] and first["equity"] == second["equity"]

    # the replayed markets must not expose their results while they trade
    seen = []
    original = KalshiEdgeStrategy.on_tick

    def spy(self, ctx):
        seen.extend((m.status, m.result, m.expiration_value) for m in ctx.markets())
        return original(self, ctx)

    KalshiEdgeStrategy.on_tick = spy
    try:
        await run_kalshi(config, fake_clock)
    finally:
        KalshiEdgeStrategy.on_tick = original
    assert seen and set(seen) == {("active", "", None)}


async def test_backtest_uses_the_live_strategy_risk_and_fill_code(config, fake_clock) -> None:
    # strategy parameters behave exactly as live: an impossible edge threshold means no trades, with reasons counted
    none = await run_kalshi(config, fake_clock, params={"min_edge": 0.45})
    assert none["summary"]["trades"] == 0 and none["summary"]["skipped"] > 0
    assert "edge below minimum" in none["report"]["trades"]["skips"]
    # risk limits apply too
    config.risk.kalshi.max_position_per_market_usd = 0.5
    capped = await run_kalshi(config, fake_clock)
    assert capped["summary"]["trades"] == 0 and any(k.startswith("risk: position limit") for k in capped["report"]["trades"]["skips"])


async def test_backtest_with_the_delta_hedge(config, fake_clock) -> None:
    result = await run_kalshi(config, fake_clock, include_hedge=True)
    assert result["kraken"]["futures_fills"] >= 2  # hedged, then unwound at settlement
    assert result["kraken"]["futures_equity"] == pytest.approx(10000, abs=150)


async def test_replicator_backtest(config, fake_clock) -> None:
    bars = make_bars(60 * 6, sigma=0.5, seed=9)
    result = await runner.replay_replicator(config, {"params": {"quantity": 0.1, "expiry_hours": 4, "sigma_source": "manual", "manual_sigma": 0.5,
                                                                "band": 0.002}},
                                            bars={"BTC": bars}, dvol={"BTC": []}, sim_clock=fake_clock)
    assert result["status"] == "done" and result["kind"] == "replicator"
    summary, state = result["summary"], result["state"]
    assert state["done"] and summary["trades"] > 5 and summary["fees"] > 0 and summary["hours"] == 4
    assert len(result["points"]) >= 230 and {"option_value", "replica_value", "hedge_error", "gamma_pnl", "held"} <= set(result["points"][0])
    # error ≈ −gamma P&L − fees (realized vs implied vol, plus the simulator's 0.26% fee)
    assert summary["hedge_error"] == pytest.approx(-summary["gamma_pnl"] - summary["fees"], abs=0.35 * summary["premium"])
    assert issubclass(ReplicatorStrategy, object) and summary["payoff"] is not None


def test_replay_helpers(config, fake_clock) -> None:
    bars = make_bars(120)
    spot = runner.ReplaySpot({"BTC": bars})
    fake_clock.t = START + 30.0
    assert spot.price("BTC") is None and spot.age("BTC") is None  # the first bar has not closed yet
    fake_clock.t = START + 60.0
    assert spot.price("BTC") == bars[0].close
    fake_clock.t = START + 60.0 * 100 + 59
    assert spot.price("BTC") == bars[99].close and len(spot.closed_bars("BTC", 30)) == 30
    assert spot.window_mean("BTC", 0, 1) == (None, 0)

    vol = runner.ReplayVol(config, spot, {"BTC": [(START - 10.0, 0.7), (START + 7200.0, 0.9)]})
    assert vol.implied("BTC") == 0.7  # only history up to "now" is visible
    blend = vol.sigma("BTC", 3600)
    assert blend.source == "blend" and blend.components["ewma_1m"] == pytest.approx(0.6, rel=0.5)
    fake_clock.t = START + 7201.0
    assert vol.implied("BTC") == 0.9

    quotes = runner.candle_quotes([
        {"end_period_ts": 120, "yes_bid": {"close_dollars": "0.4000"}, "yes_ask": {"close_dollars": "0.4200"}},
        {"end_period_ts": 60, "yes_bid": {"close_dollars": "0.0000"}, "yes_ask": {"close_dollars": "1.0000"}}])
    assert quotes == [(60, None, None), (120, Dec("0.4000"), Dec("0.4200"))]
