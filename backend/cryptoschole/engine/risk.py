"""Risk manager and kill switch. Every order intent passes through ``check`` first.

Checks, in order:
  1. kill switch latched            → nothing trades until a human re-arms it
  2. stale data                     → no trading on inputs older than N seconds
  3. orders per minute              → runaway-loop protection
  4. daily loss limit               → auto-pauses every strategy for the rest of the UTC day
  5. cooldown after a loss          → no new risk for a while after a large realized loss
  6. max position per market        → per venue
  7. max exposure per event         → Kalshi: one coin settling at one time, across all its strikes
  8. max total exposure per venue

Orders flagged ``reduce_only`` skip 4–8: it must always be possible to cut risk.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

import structlog

from .. import clock
from ..db import Database
from ..safety import KillSwitchEngaged
from ..settings import ConfigStore, VenueLimits
from .strategies.base import KALSHI, KRAKEN_FUTURES, KRAKEN_SPOT, OrderIntent

log = structlog.get_logger(__name__)

KILL_KEY = "kill_switch"


@dataclass
class RiskState:
    """What the risk manager needs to know about the book right now."""

    position_usd: dict[str, dict[str, float]] = field(default_factory=dict)  # venue -> symbol -> exposure
    exposure_usd: dict[str, float] = field(default_factory=dict)  # venue -> total exposure
    event_usd: dict[str, float] = field(default_factory=dict)  # Kalshi event key -> cost basis (positions + resting bids)
    event_of: dict[str, str] = field(default_factory=dict)  # Kalshi ticker -> event key
    day_pnl: float = 0.0

    def position(self, venue: str, symbol: str) -> float:
        return self.position_usd.get(venue, {}).get(symbol, 0.0)


@dataclass
class RiskVerdict:
    approved: bool
    reasons: list[str] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"approved": self.approved, "reasons": self.reasons, "checks": self.checks}


class RiskManager:
    def __init__(self, config: ConfigStore, db: Database | None = None) -> None:
        self.config = config
        self.db = db
        self._order_times: deque[float] = deque()
        self.cooldown_until = 0.0
        self.cooldown_reason = ""
        self.daily_loss_tripped_day: str | None = None
        saved = db.get_kv(KILL_KEY) if db is not None else None
        self._kill: dict[str, Any] = saved if isinstance(saved, dict) else {"engaged": False}

    # ------------------------------------------------------------------ kill switch

    @property
    def killed(self) -> bool:
        return bool(self._kill.get("engaged"))

    def kill_state(self) -> dict[str, Any]:
        return dict(self._kill)

    def engage_kill(self, reason: str = "manual") -> None:
        """Latch the kill switch. It survives restarts and only ``rearm`` clears it."""
        self._kill = {"engaged": True, "ts": clock.now(), "reason": reason}
        if self.db is not None:
            self.db.set_kv(KILL_KEY, self._kill)
        log.warning("risk.kill_switch_engaged", reason=reason)

    def rearm(self) -> None:
        self._kill = {"engaged": False, "rearmed_ts": clock.now()}
        if self.db is not None:
            self.db.set_kv(KILL_KEY, self._kill)
        log.info("risk.kill_switch_rearmed")

    def assert_not_killed(self) -> None:
        if self.killed:
            raise KillSwitchEngaged("kill switch is engaged; re-arm it before trading")

    # ------------------------------------------------------------------ loss tracking

    def on_realized(self, pnl: float, what: str = "") -> None:
        """Feed realized P&L; a large single loss starts the cooldown."""
        cfg = self.config.risk
        if pnl <= -cfg.loss_cooldown_trigger_usd and cfg.loss_cooldown_seconds > 0:
            self.cooldown_until = clock.now() + cfg.loss_cooldown_seconds
            self.cooldown_reason = f"lost ${-pnl:.2f}" + (f" on {what}" if what else "")
            log.warning("risk.cooldown_started", loss=round(-pnl, 2), seconds=cfg.loss_cooldown_seconds, what=what)

    def daily_loss_breached(self, day_pnl: float) -> bool:
        return day_pnl <= -self.config.risk.max_daily_loss_usd

    def limits_for(self, venue: str) -> VenueLimits:
        cfg = self.config.risk
        return {KALSHI: cfg.kalshi, KRAKEN_SPOT: cfg.kraken_spot, KRAKEN_FUTURES: cfg.kraken_futures}[venue]

    # ------------------------------------------------------------------ the check

    def check(self, intent: OrderIntent, state: RiskState, *, record: bool = True) -> RiskVerdict:
        cfg = self.config.risk
        now = clock.now()
        reasons: list[str] = []
        checks: dict[str, Any] = {}

        checks["kill_switch"] = not self.killed
        if self.killed:
            return RiskVerdict(False, ["kill switch is engaged"], checks)

        # 2. stale data — applies to everything, including reduce-only orders
        stale = {name: age for name, age in intent.ages.items() if age is None or age > cfg.stale_data_seconds}
        checks["data_ages_s"] = {k: (None if v is None else round(v, 2)) for k, v in intent.ages.items()}
        if stale:
            detail = ", ".join(f"{k} {'missing' if v is None else f'{v:.0f}s old'}" for k, v in stale.items())
            reasons.append(f"stale data ({detail}; limit {cfg.stale_data_seconds:.0f}s)")

        # 3. order rate
        while self._order_times and now - self._order_times[0] > 60.0:
            self._order_times.popleft()
        checks["orders_last_minute"] = len(self._order_times)
        if len(self._order_times) >= cfg.max_orders_per_minute:
            reasons.append(f"order rate limit ({cfg.max_orders_per_minute}/min)")

        if not intent.reduce_only:
            # 4. daily loss
            checks["day_pnl"] = round(state.day_pnl, 2)
            if self.daily_loss_breached(state.day_pnl):
                reasons.append(f"daily loss limit hit (${-state.day_pnl:.2f} ≥ ${cfg.max_daily_loss_usd:.2f})")

            # 5. cooldown
            if now < self.cooldown_until:
                checks["cooldown_remaining_s"] = round(self.cooldown_until - now)
                reasons.append(f"cooling down for {self.cooldown_until - now:.0f}s after a loss ({self.cooldown_reason})")

            # 6–8. position, event and exposure limits
            limits = self.limits_for(intent.venue)
            notional = abs(intent.notional)
            current = state.position(intent.venue, intent.symbol)
            total = state.exposure_usd.get(intent.venue, 0.0)
            # A sell that reduces an existing long (or a buy against a short) lowers exposure.
            signed = notional if intent.action == "buy" else -notional
            if intent.venue == KALSHI:
                after_position, after_total = current + notional, total + notional
            else:
                after_position = abs(current + signed)
                after_total = total - abs(current) + after_position
            checks.update(position_usd=round(current, 2), order_usd=round(notional, 2), venue_exposure_usd=round(total, 2))
            if after_position > limits.max_position_per_market_usd + 1e-6 and after_position > abs(current):
                reasons.append(f"position limit: ${after_position:.2f} in {intent.symbol} > ${limits.max_position_per_market_usd:.2f}")
            event = state.event_of.get(intent.symbol) if intent.venue == KALSHI else None
            if event is not None and limits.max_exposure_per_event_usd is not None and intent.action == "buy":
                in_event = state.event_usd.get(event, 0.0)
                checks.update(event=event, event_exposure_usd=round(in_event, 2))
                if in_event + notional > limits.max_exposure_per_event_usd + 1e-6:
                    reasons.append(f"event limit: ${in_event + notional:.2f} on {event} > ${limits.max_exposure_per_event_usd:.2f}")
            if after_total > limits.max_total_exposure_usd + 1e-6 and after_total > total:
                reasons.append(f"exposure limit: ${after_total:.2f} on {intent.venue} > ${limits.max_total_exposure_usd:.2f}")

        approved = not reasons
        if approved and record:
            self._order_times.append(now)
        return RiskVerdict(approved, reasons, checks)

    def status(self) -> dict[str, Any]:
        now = clock.now()
        return {
            "kill_switch": self.kill_state(),
            "cooldown_remaining_s": max(0, round(self.cooldown_until - now)),
            "cooldown_reason": self.cooldown_reason if now < self.cooldown_until else "",
            "orders_last_minute": sum(1 for t in self._order_times if now - t <= 60),
            "limits": self.config.risk.model_dump(mode="json"),
        }
