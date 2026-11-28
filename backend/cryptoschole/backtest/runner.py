"""Backtest: replay history through the SAME engine, strategies, risk checks and fill logic as live.

Runs in its own process so the simulated clock cannot disturb the live engine:

    echo '{"kind": "kalshi_edge", ...}' | python -m cryptoschole.backtest.runner

Data: Kalshi 1-minute candlesticks (yes bid / ask) and settled results, Kraken 1-minute
OHLC for spot, Deribit DVOL history for implied vol.

Honest caveats, repeated in every report: this is BAR data. The book is one synthetic
level at each minute's closing bid/ask with an assumed depth, so fills are optimistic;
intra-minute moves and the true 60-second settlement average are not visible.
"""

from __future__ import annotations

import asyncio
import bisect
import json
import math
import sys
from decimal import Decimal
from typing import Any

import structlog

from .. import clock
from ..bus import EventBus
from ..clients.kalshi_http import PROD_BASE, KalshiHTTP
from ..clients.public_data import Bar, PublicData
from ..db import BacktestRun, Database
from ..engine.engine import Engine
from ..engine.portfolio import Portfolio
from ..engine.risk import RiskManager
from ..evaluation.checkpoints import CheckpointRecorder
from ..evaluation.settlement import SettlementProcessor, full_report
from ..execution.kalshi_shadow import KalshiShadowAdapter
from ..execution.orderbook import OrderBook
from ..execution.sim_kraken import SimKraken
from ..pricing import vol as volmath
from ..pricing.fees import FeeSchedule
from ..services.kalshi_data import EventState, MarketState, asset_of, parse_market
from ..services.kraken_account import KrakenAccount
from ..services.pricing import PricingService
from ..settings import REPO_ROOT, ConfigStore

log = structlog.get_logger(__name__)

NOTE = ("Backtest on 1-minute BAR data with optimistic fills: one synthetic book level at each minute's closing bid/ask, "
        "assumed depth, no intra-minute moves, and the spot proxy is Kraken alone. Treat results as an upper bound.")


class SimClock:
    def __init__(self, start: float) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t


class ReplaySpot:
    """Spot service stand-in fed by historical 1-minute bars."""

    def __init__(self, bars: dict[str, list[Bar]]) -> None:
        self.bars = bars
        self.times = {asset: [b.ts + 60 for b in rows] for asset, rows in bars.items()}  # a bar is known at its close

    def _index(self, asset: str) -> int:
        return bisect.bisect_right(self.times.get(asset, []), clock.now()) - 1

    def price(self, asset: str) -> float | None:
        i = self._index(asset)
        return self.bars[asset][i].close if i >= 0 else None

    last_price = price

    def age(self, asset: str) -> float | None:
        return 0.0 if self._index(asset) >= 0 else None

    def window_mean(self, asset: str, start: float, end: float) -> tuple[float | None, int]:
        return None, 0  # minute bars cannot reproduce a 60 x 1-second average

    def closed_bars(self, asset: str, n: int) -> list[Bar]:
        i = self._index(asset)
        return self.bars[asset][max(0, i - n + 1) : i + 1] if i >= 0 else []


class ReplayVol:
    """Realized vol from the bars seen so far, blended with historical DVOL exactly as live."""

    def __init__(self, config: ConfigStore, spot: ReplaySpot, dvol: dict[str, list[tuple[float, float]]]) -> None:
        self.config = config
        self.spot = spot
        self.dvol = dvol
        self._ewma: dict[str, tuple[int, volmath.EWMAVol]] = {}

    def implied(self, asset: str) -> float | None:
        rows = self.dvol.get(asset) or []
        i = bisect.bisect_right([ts for ts, _ in rows], clock.now()) - 1
        return rows[i][1] if i >= 0 else None

    def _ewma_1m(self, asset: str) -> float | None:
        i = self.spot._index(asset)
        done, est = self._ewma.get(asset, (0, volmath.EWMAVol(self.config.app.vol.ewma_lambda)))
        bars = self.spot.bars[asset]
        for j in range(max(done, 1), i + 1):
            if bars[j - 1].close > 0 and bars[j].close > 0:
                est.update(math.log(bars[j].close / bars[j - 1].close), 60.0)
        self._ewma[asset] = (max(done, i + 1), est)
        return est.value if est.count >= 5 else None

    def sigma(self, asset: str, tau_seconds: float) -> volmath.VolBlend:
        cfg = self.config.app.vol
        bars = self.spot.closed_bars(asset, cfg.ohlc_window_bars)
        comps = {
            "ewma_1s": None,
            "ewma_1m": self._ewma_1m(asset),
            "parkinson": volmath.parkinson([b.high for b in bars], [b.low for b in bars], 60.0),
            "garman_klass": volmath.garman_klass([b.open for b in bars], [b.high for b in bars], [b.low for b in bars], [b.close for b in bars], 60.0),
        }
        return volmath.blend(implied=self.implied(asset), components=comps, weights=cfg.realized_weights.model_dump(), tau_seconds=tau_seconds,
                             base_implied_weight=cfg.implied_weight, full_weight_tau_seconds=cfg.implied_full_weight_tau_hours * 3600.0,
                             floor=cfg.floor, cap=cfg.cap, manual=cfg.manual_override)

    def age(self, asset: str) -> float | None:
        return 0.0


class ReplayKalshi:
    """The slice of KalshiData the engine, adapter and checkpoint recorder use."""

    def __init__(self) -> None:
        self.events: dict[str, EventState] = {}
        self.closed: dict[str, EventState] = {}
        self.http = None

    def tracked_markets(self) -> list[MarketState]:
        return [m for e in self.events.values() for m in e.markets.values() if m.tracked]

    def find(self, ticker: str) -> MarketState | None:
        for pool in (self.events, self.closed):
            for event in pool.values():
                if ticker in event.markets:
                    return event.markets[ticker]
        return None


def _dec(value: Any) -> Decimal | None:
    try:
        d = Decimal(str(value))
    except (ArithmeticError, TypeError):
        return None
    return d if d > 0 else None


def candle_quotes(candles: list[dict[str, Any]]) -> list[tuple[int, Decimal | None, Decimal | None]]:
    """(minute end ts, yes bid, yes ask) from Kalshi candlesticks."""
    out = []
    for c in candles:
        bid = _dec((c.get("yes_bid") or {}).get("close_dollars"))
        ask = _dec((c.get("yes_ask") or {}).get("close_dollars"))
        if ask is not None and ask >= 1:
            ask = None
        out.append((int(c["end_period_ts"]), bid, ask))
    return sorted(out)


def apply_quote(market: MarketState, bid: Decimal | None, ask: Decimal | None, depth: Decimal, now: float) -> None:
    """Set the market's one-level synthetic book for this minute."""
    one = Decimal(1)
    market.yes_bid, market.yes_ask = bid, ask
    market.listing_ts = now
    market.book = OrderBook(yes_bids=[(bid, depth)] if bid else [], no_bids=[(one - ask, depth)] if ask else [], ts=now)


def build_engine(config: ConfigStore, spot: ReplaySpot, vol: ReplayVol, kalshi: ReplayKalshi) -> tuple[Engine, Database, SimKraken, SettlementProcessor]:
    db = Database(None)
    bus = EventBus()
    pricing = PricingService(config, spot, vol)
    risk = RiskManager(config, db)
    portfolio = Portfolio(db, config.app.kalshi.bankroll_usd)
    adapter = KalshiShadowAdapter(db, portfolio, kalshi, max_book_age=config.risk.stale_data_seconds)  # type: ignore[arg-type]
    adapter.mode = "backtest"
    portfolio.mode = "backtest"
    sim = SimKraken(spot.price, spot_capital=config.app.kraken.spot_capital_usd, futures_balance=config.app.kraken.futures_balance_usd)
    kraken = KrakenAccount(config, bus, sim, db)
    checkpoints = CheckpointRecorder(config, db, kalshi, pricing)  # type: ignore[arg-type]
    settlement = SettlementProcessor(db, bus, portfolio, checkpoints, risk, spot)
    engine = Engine(config=config, bus=bus, db=db, spot=spot, vol=vol, kalshi=kalshi, pricing=pricing, portfolio=portfolio, risk=risk,  # type: ignore[arg-type]
                    kalshi_adapter=adapter, kraken=kraken, checkpoints=checkpoints)
    engine.running = True
    return engine, db, sim, settlement


async def _settle_tasks(engine: Engine) -> None:
    while engine._tasks:
        await asyncio.gather(*list(engine._tasks), return_exceptions=True)


async def replay_kalshi(config: ConfigStore, params: dict[str, Any], *, bars: dict[str, list[Bar]], dvol: dict[str, list[tuple[float, float]]],
                        events: list[dict[str, Any]], sim_clock: SimClock) -> dict[str, Any]:
    """Run the Kalshi edge strategy (and optionally the hedge) over prepared history.

    ``events``: [{"event_ticker", "series", "asset", "open_ts", "close_ts", "markets": [{"raw": market, "quotes": [(ts, bid, ask)]}]}]
    """
    spot = ReplaySpot(bars)
    vol = ReplayVol(config, spot, dvol)
    kalshi = ReplayKalshi()
    engine, db, sim, settlement = build_engine(config, spot, vol, kalshi)
    await sim.ensure_ready()
    engine.kraken.instruments = await sim.instruments()
    depth = Decimal(str(params.get("depth", 100)))
    engine.create_strategy("kalshi_edge", "Backtest edge", params.get("params") or {}, strategy_id="bt-edge", status="running")
    if params.get("include_hedge"):
        engine.create_strategy("kalshi_delta_hedge", "Backtest hedge", {}, strategy_id="bt-hedge", status="running")

    curve: list[list[float]] = []
    summaries = []
    for item in sorted(events, key=lambda e: e["close_ts"]):
        fees = FeeSchedule.from_series(item.get("series_info"))
        event = EventState(item["event_ticker"], item["series"], item["asset"], item["close_ts"], item.get("title", ""))
        quotes: dict[str, list[tuple[int, Decimal | None, Decimal | None]]] = {}
        for entry in item["markets"]:
            raw = dict(entry["raw"])
            result, value = raw.get("result") or "", raw.get("expiration_value")
            raw.update(status="active", result="", expiration_value="")  # the replay must not see the future
            market = parse_market(raw, item["series"], item["asset"], fees)
            if market is None or not entry["quotes"]:
                continue
            market.tracked = True
            market.meta_result = (result, value)  # type: ignore[attr-defined]
            event.markets[market.ticker] = market
            quotes[market.ticker] = entry["quotes"]
        if not event.markets:
            continue
        kalshi.events = {event.event_ticker: event}
        start = int(item["open_ts"]) + 60
        for t in range(start, int(item["close_ts"]), 60):
            sim_clock.t = float(t)
            for ticker, market in event.markets.items():
                rows = quotes[ticker]
                i = bisect.bisect_right([q[0] for q in rows], t) - 1
                bid, ask = (rows[i][1], rows[i][2]) if i >= 0 and t - rows[i][0] <= 180 else (None, None)
                apply_quote(market, bid, ask, depth, float(t))
            await engine.kraken.refresh_spot()
            await engine.kraken.refresh_futures()
            await engine.tick()
            await _settle_tasks(engine)
            curve.append([float(t), float(engine.equity()["kalshi"]["equity"] or 0.0)])

        # settlement with the real results
        sim_clock.t = float(item["close_ts"]) + 120
        settled = []
        for market in event.markets.values():
            result, value = market.meta_result  # type: ignore[attr-defined]
            market.status, market.result = "finalized", result
            market.expiration_value = float(value) if value not in (None, "") else None
            settled.append(market)
        kalshi.events, kalshi.closed = {}, {event.event_ticker: event}
        summary = settlement.on_event_settled(event, settled)
        await engine.kraken.refresh_futures()
        await engine.tick()  # lets the hedge unwind
        await _settle_tasks(engine)
        kalshi.closed = {}
        curve.append([sim_clock.t, float(engine.equity()["kalshi"]["equity"] or 0.0)])
        summaries.append({**summary, "close_ts": item["close_ts"], "markets": len(event.markets)})

    engine.flush()
    report = full_report(db, model=(params.get("params") or {}).get("model", "lognormal"))
    cal, trades = report["calibration"]["overall"], report["trades"]
    model = report["calibration"]["model"]
    return {
        "status": "done", "kind": "kalshi_edge", "note": NOTE, "report": report, "equity": curve, "events": summaries,
        "kraken": {"futures_equity": (await sim.futures_status())["equity"], "futures_fills": len(sim.fut_fills)},
        "summary": {"events": len(summaries), "checkpoints": cal["n"], "trades": trades["n"], "pnl": trades["pnl"], "hit_rate": trades["hit_rate"],
                    "brier_model": cal[model]["brier"], "brier_market": cal["market"]["brier"], "max_drawdown": trades["max_drawdown"],
                    "skipped": trades["skipped_total"]},
    }


async def replay_replicator(config: ConfigStore, params: dict[str, Any], *, bars: dict[str, list[Bar]], dvol: dict[str, list[tuple[float, float]]],
                            sim_clock: SimClock) -> dict[str, Any]:
    """Run the option replicator over historical bars on the simulated Kraken spot account."""
    spot = ReplaySpot(bars)
    vol = ReplayVol(config, spot, dvol)
    engine, _db, sim, _ = build_engine(config, spot, vol, ReplayKalshi())
    await sim.ensure_ready()
    strategy_params = dict(params.get("params") or {})
    asset = strategy_params.get("asset", "BTC")
    rows = bars[asset]
    hours = min(float(strategy_params.get("expiry_hours", 24.0)), (rows[-1].ts - rows[0].ts) / 3600.0 - 0.5)
    strategy_params["expiry_hours"] = max(hours, 0.5)
    strategy_params["min_rebalance_seconds"] = 0
    start_index = min(len(rows) - 2, 30)  # leave some bars to warm the vol estimate
    sim_clock.t = float(rows[start_index].ts + 60)
    await engine.kraken.refresh_spot()
    engine.create_strategy("replicator", "Backtest replicator", strategy_params, strategy_id="bt-rep", status="running")
    strategy = engine.strategies["bt-rep"]
    points = []
    for bar in rows[start_index:]:
        sim_clock.t = float(bar.ts + 60)
        await engine.kraken.refresh_spot()
        await engine.tick()
        await _settle_tasks(engine)
        data = strategy.telemetry()  # type: ignore[attr-defined]
        if data:
            points.append({"ts": sim_clock.t, **data})
        if strategy.state().get("done"):
            break
    state = strategy.state()
    return {
        "status": "done", "kind": "replicator", "note": NOTE, "points": points, "state": state,
        "summary": {"premium": state.get("premium"), "hedge_error": state.get("hedge_error"), "gamma_pnl": state.get("gamma_pnl"),
                    "theta_pnl": state.get("theta_pnl"), "fees": state.get("fees"), "trades": state.get("trades"),
                    "realized_sigma": state.get("realized_sigma"), "implied_sigma": state.get("implied_sigma_avg"), "strike": state.get("strike"),
                    "payoff": state.get("payoff"), "hours": strategy_params["expiry_hours"]},
    }


# --------------------------------------------------------------------------- data download


async def fetch_inputs(params: dict[str, Any]) -> tuple[dict[str, list[Bar]], dict[str, list[tuple[float, float]]], list[dict[str, Any]]]:
    """Download Kraken bars, DVOL history and (for Kalshi backtests) settled markets + candlesticks."""
    data = PublicData()
    http = KalshiHTTP(PROD_BASE)
    try:
        series = params.get("series", "KXBTCD")
        events: list[dict[str, Any]] = []
        series_info: dict[str, Any] = {}
        asset = (params.get("params") or {}).get("asset", "BTC")
        if params["kind"] == "kalshi_edge":
            series_info = await http.get_series(series)
            asset = asset_of(series_info.get("title") or "") or asset_of(series) or "BTC"
        bars = {asset: await data.kraken_ohlc(asset, 1)}
        bars[asset] = bars[asset][:-1]  # drop the still-forming bar
        first, last = bars[asset][0].ts, bars[asset][-1].ts + 60
        try:
            dvol = {asset: await data.deribit_dvol_history(asset, first - 7200, last, 3600)}
        except Exception as exc:  # noqa: BLE001 - realized vol alone still works
            log.warning("backtest.dvol_failed", error=str(exc)[:120])
            dvol = {asset: []}
        if params["kind"] != "kalshi_edge":
            return bars, dvol, events

        hours = float(params.get("hours", 10.0))
        raws = await http.list_markets(series_ticker=series, status="settled", min_settled_ts=int(last - hours * 3600), limit=1000, max_pages=8)
        by_event: dict[str, list[dict[str, Any]]] = {}
        for raw in raws:
            if raw.get("result") in ("yes", "no"):
                by_event.setdefault(raw.get("event_ticker") or "", []).append(raw)
        candidates = []
        for ticker, markets in by_event.items():
            open_ts, close_ts = clock.to_ts(markets[0].get("open_time")), clock.to_ts(markets[0].get("close_time"))
            if open_ts is None or close_ts is None or open_ts < first + 1800 or close_ts > last:
                continue  # outside the window Kraken's 1-minute history covers
            candidates.append((close_ts, ticker, open_ts, markets))
        candidates.sort(reverse=True)
        spot = ReplaySpot(bars)
        for close_ts, ticker, open_ts, markets in candidates[: int(params.get("events", 4))]:
            i = bisect.bisect_right(spot.times[asset], open_ts) - 1
            ref = bars[asset][max(i, 0)].close

            def distance(m: dict[str, Any], ref: float = ref) -> float:
                edges = [float(x) for x in (m.get("floor_strike"), m.get("cap_strike")) if x not in (None, "")]
                return min(abs(x - ref) for x in edges) if edges else math.inf

            chosen = sorted(markets, key=distance)[: int(params.get("strikes_per_event", 6))]
            entries = []
            for raw in chosen:
                try:
                    candles = await http.get_candlesticks(series, raw["ticker"], int(open_ts), int(close_ts), 1)
                except Exception as exc:  # noqa: BLE001
                    log.warning("backtest.candles_failed", ticker=raw.get("ticker"), error=str(exc)[:120])
                    continue
                entries.append({"raw": raw, "quotes": candle_quotes(candles)})
                await asyncio.sleep(0.15)  # be polite to the public API
            events.append({"event_ticker": ticker, "series": series, "asset": asset, "open_ts": open_ts, "close_ts": close_ts, "markets": entries,
                           "series_info": series_info})
        return bars, dvol, events
    finally:
        await data.aclose()
        await http.aclose()


async def run(params: dict[str, Any]) -> dict[str, Any]:
    config = ConfigStore(params.get("config_dir") or REPO_ROOT / "config")
    sim_clock = SimClock(clock.now())
    bars, dvol, events = await fetch_inputs(params)
    real_now = clock.now
    clock.now = sim_clock  # safe: this is a dedicated process
    try:
        if params["kind"] == "replicator":
            return await replay_replicator(config, params, bars=bars, dvol=dvol, sim_clock=sim_clock)
        if not events:
            return {"status": "error", "error": "No settled events with 1-minute history were found in the last hours. Kraken keeps about 12 hours of 1-minute bars."}
        return await replay_kalshi(config, params, bars=bars, dvol=dvol, events=events, sim_clock=sim_clock)
    finally:
        clock.now = real_now


# --------------------------------------------------------------------------- launcher (parent process)


async def launch(runtime: Any, params: dict[str, Any], timeout: float = 420.0) -> int:  # noqa: ASYNC109
    """Start a backtest subprocess and store its result in the ledger when it finishes."""
    params = {**params, "config_dir": str(runtime.env.cryptoschole_config_dir)}
    with runtime.db.session() as s:
        row = BacktestRun(ts=clock.now(), params={k: v for k, v in params.items() if k != "config_dir"}, result={"status": "running"})
        s.add(row)
        s.commit()
        s.refresh(row)
        run_id = row.id

    async def worker() -> None:
        result: dict[str, Any]
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "cryptoschole.backtest.runner",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(proc.communicate(json.dumps(params).encode()), timeout=timeout)
            line = next((ln for ln in reversed(out.decode("utf-8", "replace").splitlines()) if ln.startswith("{")), "")
            result = json.loads(line) if line else {"status": "error", "error": (err.decode("utf-8", "replace").strip().splitlines() or ["no output"])[-1][:300]}
        except TimeoutError:
            result = {"status": "error", "error": f"the backtest did not finish within {timeout:.0f} s"}
        except Exception as exc:  # noqa: BLE001
            result = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}
        with runtime.db.session() as s:
            saved = s.get(BacktestRun, run_id)
            if saved is not None:
                saved.result = result
                s.add(saved)
                s.commit()
        runtime.bus.publish("backtest", {"id": run_id, "status": result.get("status")})

    task = asyncio.create_task(worker(), name=f"backtest-{run_id}")
    runtime._backtests = getattr(runtime, "_backtests", set())
    runtime._backtests.add(task)
    task.add_done_callback(runtime._backtests.discard)
    return run_id


def main() -> None:
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))  # stdout is the result channel
    params = json.loads(sys.stdin.read() or "{}")
    params.setdefault("kind", "kalshi_edge")
    try:
        result = asyncio.run(run(params))
    except Exception as exc:  # noqa: BLE001
        result = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:400]}

    def default(value: Any) -> Any:
        if isinstance(value, Decimal):
            return float(value)
        return str(value)

    def clean(value: Any) -> Any:
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [clean(v) for v in value]
        return value

    sys.stdout.write("\n" + json.dumps(clean(result), default=default) + "\n")


if __name__ == "__main__":
    main()
