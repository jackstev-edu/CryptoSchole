"""Volatility service: Deribit DVOL (implied) + our own realized estimators → one blended sigma."""

from __future__ import annotations

import asyncio
import math

import structlog

from .. import clock
from ..bus import EventBus
from ..clients.public_data import Bar, PublicData
from ..db import Database, VolPoint
from ..pricing import vol as volmath
from ..settings import ConfigStore
from .loops import LoopHealth, periodic
from .spot import SpotService

log = structlog.get_logger(__name__)


class VolService:
    def __init__(self, config: ConfigStore, bus: EventBus, data: PublicData, spot: SpotService, db: Database | None = None) -> None:
        self.config = config
        self.bus = bus
        self.data = data
        self.spot = spot
        self.db = db
        self.dvol: dict[str, tuple[float, float]] = {}  # asset -> (sigma, fetched_ts)
        self.ewma_1s: dict[str, volmath.EWMAVol] = {}
        self.ewma_1m: dict[str, volmath.EWMAVol] = {}
        self._prev_sample: dict[str, tuple[int, float]] = {}
        self._prev_close: dict[str, tuple[int, float]] = {}
        self._range_cache: dict[str, tuple[int, float | None, float | None]] = {}
        self.health = LoopHealth("deribit_dvol")
        self._tasks: list[asyncio.Task] = []
        spot.sample_listeners.append(self.on_sample)
        spot.bar_listeners.append(self.on_bar)

    async def start(self) -> None:
        self._tasks.append(asyncio.create_task(
            periodic(self.health, lambda: self.config.app.vol.dvol_poll_seconds, self._poll_dvol), name="dvol"))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _poll_dvol(self) -> None:
        for asset in self.config.app.assets:
            result = await self.data.deribit_dvol(asset)
            if result is not None:
                self.dvol[asset] = (result[0], clock.now())

    # ------------------------------------------------------------------ estimators

    def _ewma(self, store: dict[str, volmath.EWMAVol], asset: str, lam: float) -> volmath.EWMAVol:
        est = store.get(asset)
        if est is None or est.lam != lam:
            fresh = volmath.EWMAVol(lam)
            if est is not None:
                fresh.rate, fresh.count = est.rate, est.count
            store[asset] = est = fresh
        return est

    def on_sample(self, asset: str, ts: int, price: float) -> None:
        prev = self._prev_sample.get(asset)
        self._prev_sample[asset] = (ts, price)
        if prev is None or price <= 0 or prev[1] <= 0:
            return
        dt = ts - prev[0]
        if 0 < dt <= 5:  # skip gaps: a jump across an outage is not a 1-second return
            self._ewma(self.ewma_1s, asset, self.config.app.vol.ewma_lambda_1s).update(math.log(price / prev[1]), float(dt))

    def on_bar(self, asset: str, bar: Bar) -> None:
        """Called when a 1-minute bar closes (and once after seeding history)."""
        est = self._ewma(self.ewma_1m, asset, self.config.app.vol.ewma_lambda)
        if est.count == 0:
            # Warm the EWMA from history so it is meaningful from the first minute.
            closes = [(b.ts, b.close) for b in self.spot.closed_bars(asset, 240)]
            for (t0, c0), (t1, c1) in zip(closes, closes[1:], strict=False):
                if c0 > 0 and c1 > 0 and 0 < t1 - t0 <= 180:
                    est.update(math.log(c1 / c0), float(t1 - t0))
            self._prev_close[asset] = (bar.ts, bar.close)
        else:
            prev = self._prev_close.get(asset)
            if prev and prev[1] > 0 and bar.close > 0 and 0 < bar.ts - prev[0] <= 180:
                est.update(math.log(bar.close / prev[1]), float(bar.ts - prev[0]))
            self._prev_close[asset] = (bar.ts, bar.close)
        self._persist(asset, bar.ts)

    def _range_estimates(self, asset: str) -> tuple[float | None, float | None]:
        bars = self.spot.closed_bars(asset, self.config.app.vol.ohlc_window_bars)
        key = bars[-1].ts if bars else 0
        cached = self._range_cache.get(asset)
        if cached and cached[0] == key:
            return cached[1], cached[2]
        park = volmath.parkinson([b.high for b in bars], [b.low for b in bars], 60.0)
        gk = volmath.garman_klass([b.open for b in bars], [b.high for b in bars], [b.low for b in bars], [b.close for b in bars], 60.0)
        self._range_cache[asset] = (key, park, gk)
        return park, gk

    def components(self, asset: str) -> dict[str, float | None]:
        park, gk = self._range_estimates(asset)
        e1s = self.ewma_1s.get(asset)
        e1m = self.ewma_1m.get(asset)
        return {
            # the 1-second EWMA needs a couple of minutes of samples before it means anything
            "ewma_1s": e1s.value if e1s and e1s.count >= 120 else None,
            "ewma_1m": e1m.value if e1m and e1m.count >= 5 else None,
            "parkinson": park,
            "garman_klass": gk,
        }

    def implied(self, asset: str) -> float | None:
        entry = self.dvol.get(asset)
        if entry is None or clock.now() - entry[1] > 15 * 60:
            return None
        return entry[0]

    def sigma(self, asset: str, tau_seconds: float) -> volmath.VolBlend:
        """The annualized vol every model uses for ``asset`` at horizon ``tau_seconds``."""
        cfg = self.config.app.vol
        return volmath.blend(
            implied=self.implied(asset),
            components=self.components(asset),
            weights=cfg.realized_weights.model_dump(),
            tau_seconds=tau_seconds,
            base_implied_weight=cfg.implied_weight,
            full_weight_tau_seconds=cfg.implied_full_weight_tau_hours * 3600.0,
            floor=cfg.floor,
            cap=cfg.cap,
            manual=cfg.manual_override,
        )

    def age(self, asset: str) -> float | None:
        """Age of the freshest vol input (realized samples count)."""
        candidates = []
        if asset in self.dvol:
            candidates.append(self.dvol[asset][1])
        if asset in self._prev_sample:
            candidates.append(float(self._prev_sample[asset][0]))
        return clock.now() - max(candidates) if candidates else None

    def status(self) -> dict:
        out = {}
        for asset in self.config.app.assets:
            blend_1h = self.sigma(asset, 3600.0)
            dvol = self.dvol.get(asset)
            out[asset] = {
                "dvol": dvol[0] if dvol else None,
                "dvol_age": None if dvol is None else round(clock.now() - dvol[1], 1),
                "components": blend_1h.components,
                "realized": blend_1h.realized,
                "sigma_1h": blend_1h.sigma,
                "implied_weight_1h": blend_1h.implied_weight,
                "source": blend_1h.source,
            }
        return out

    def _persist(self, asset: str, ts: int) -> None:
        if self.db is None:
            return
        try:
            comps = self.components(asset)
            blend_1h = self.sigma(asset, 3600.0)
            with self.db.session() as s:
                s.merge(VolPoint(asset=asset, ts=ts, dvol=self.implied(asset), ewma_1s=comps["ewma_1s"], ewma_1m=comps["ewma_1m"],
                                 parkinson=comps["parkinson"], garman_klass=comps["garman_klass"], realized=blend_1h.realized))
                s.commit()
            self.bus.publish("vol", {"asset": asset, "ts": ts, **self.status()[asset]})
        except Exception:  # noqa: BLE001
            log.exception("vol.persist_failed")
