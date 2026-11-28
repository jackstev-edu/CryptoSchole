"""Runtime: owns every long-lived service and wires them together.

Milestone-1 skeleton — services are added milestone by milestone.
"""

from __future__ import annotations

from typing import Any

import structlog

from . import __version__, clock
from .bus import EventBus
from .settings import ConfigStore, EnvSettings

log = structlog.get_logger(__name__)


class Runtime:
    def __init__(self, env: EnvSettings) -> None:
        self.env = env
        self.config = ConfigStore(env.cryptoschole_config_dir)
        self.bus = EventBus()
        self.started_at = clock.now()

    async def start(self) -> None:
        self.env.cryptoschole_data_dir.mkdir(parents=True, exist_ok=True)

    async def stop(self) -> None:
        return None

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "paper_only": True,
            "uptime_seconds": round(clock.now() - self.started_at, 1),
            "config_errors": self.config.errors,
        }
