"""Position executors with triple-barrier exits (the Hummingbot-V2 pattern).

A strategy decides WHEN to enter. An executor then owns that position's lifecycle and
closes it when the first of three barriers is touched:

    take-profit   the position can be sold for at least entry + take_profit
    stop-loss     the position can only be sold for entry − stop_loss or less
    time limit    it has been held too long, or expiry is too close

All three are optional. With none set, a Kalshi position simply runs to settlement.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

ExecutorStatus = Literal["active", "closing", "done"]
CloseReason = Literal["take_profit", "stop_loss", "time_limit", "expiry_exit", "settled", "manual"]


@dataclass(frozen=True)
class TripleBarrier:
    take_profit: float | None = None  # dollars per contract above entry
    stop_loss: float | None = None  # dollars per contract below entry
    time_limit_seconds: float | None = None  # maximum holding time
    exit_before_expiry_seconds: float | None = None  # flatten this long before expiry

    @property
    def active(self) -> bool:
        return any(v is not None for v in (self.take_profit, self.stop_loss, self.time_limit_seconds, self.exit_before_expiry_seconds))


@dataclass
class PositionExecutor:
    key: str  # e.g. "<ticker>:<side>"
    entry_price: Decimal
    opened_ts: float
    expiry_ts: float | None
    barrier: TripleBarrier
    status: ExecutorStatus = "active"
    close_reason: CloseReason | None = None

    def evaluate(self, now: float, bid: Decimal | None) -> CloseReason | None:
        """Which barrier (if any) is touched. ``bid`` is what the position could be sold for now."""
        if self.status != "active":
            return None
        b = self.barrier
        if b.exit_before_expiry_seconds is not None and self.expiry_ts is not None and self.expiry_ts - now <= b.exit_before_expiry_seconds:
            return "expiry_exit"
        if b.time_limit_seconds is not None and now - self.opened_ts >= b.time_limit_seconds:
            return "time_limit"
        if bid is None:
            return None
        move = float(bid - self.entry_price)
        if b.take_profit is not None and move >= b.take_profit:
            return "take_profit"
        if b.stop_loss is not None and move <= -b.stop_loss:
            return "stop_loss"
        return None

    def begin_close(self, reason: CloseReason) -> None:
        self.status, self.close_reason = "closing", reason

    def reopen(self) -> None:
        """The closing order did not fill; keep watching."""
        if self.status == "closing":
            self.status, self.close_reason = "active", None

    def finish(self, reason: CloseReason | None = None) -> None:
        self.status = "done"
        self.close_reason = reason or self.close_reason or "manual"
