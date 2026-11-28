"""Configuration: environment (secrets, paths) + validated YAML files with hot reload.

Secrets are only ever read here. Nothing in this module returns a secret value
to the API layer: the Settings page gets ``keys_status()`` (booleans only).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- env


class EnvSettings(BaseSettings):
    """Process environment / .env. Secrets are SecretStr so repr() never leaks them."""

    model_config = SettingsConfigDict(env_file=(".env", "../.env"), env_file_encoding="utf-8", extra="ignore")

    cryptoschole_port: int = 8787
    cryptoschole_log_level: str = "INFO"
    cryptoschole_data_dir: Path = REPO_ROOT / "data"
    cryptoschole_config_dir: Path = REPO_ROOT / "config"
    cryptoschole_frontend_dist: Path = REPO_ROOT / "frontend" / "dist"
    cryptoschole_kraken_bin: str = "kraken"
    #: Disable all background network services (used by tests and CI smoke runs).
    cryptoschole_offline: bool = False

    kalshi_demo_api_key_id: SecretStr | None = None
    kalshi_demo_private_key_path: Path | None = None
    kalshi_demo_private_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    @field_validator("kalshi_demo_api_key_id", "kalshi_demo_private_key", "anthropic_api_key", mode="before")
    @classmethod
    def _blank_is_none(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("kalshi_demo_private_key_path", mode="before")
    @classmethod
    def _blank_path_is_none(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value

    def kalshi_demo_pem(self) -> bytes | None:
        """PEM bytes for the Kalshi DEMO key, or None when not configured."""
        if self.kalshi_demo_private_key is not None:
            return self.kalshi_demo_private_key.get_secret_value().replace("\\n", "\n").encode()
        path = self.kalshi_demo_private_key_path
        if path is not None and path.is_file():
            return path.read_bytes()
        return None

    def kalshi_demo_configured(self) -> bool:
        return self.kalshi_demo_api_key_id is not None and self.kalshi_demo_pem() is not None

    def keys_status(self) -> dict[str, bool]:
        """What the Settings page is allowed to know: configured or not. Never values."""
        return {
            "kalshi_demo": self.kalshi_demo_configured(),
            "anthropic": self.anthropic_api_key is not None,
        }


# --------------------------------------------------------------------------- yaml models


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KalshiPollConfig(_Model):
    books_seconds: float = Field(4.0, ge=1.0, description="Order-book poll interval for near-the-money strikes.")
    markets_seconds: float = Field(45.0, ge=10.0, description="Full strike-list refresh interval per event.")
    discovery_seconds: float = Field(60.0, ge=15.0, description="How often to look for new events and series.")
    settlements_seconds: float = Field(20.0, ge=5.0, description="How often to check closed events for results.")
    trades_seconds: float = Field(5.0, ge=1.0, description="Trade-print poll interval (only while maker orders rest).")


class KalshiConfig(_Model):
    mode: Literal["shadow", "demo"] = Field("shadow", description="shadow = simulated fills on the real book; demo = real orders on Kalshi's demo exchange.")
    bankroll_usd: float = Field(1000.0, gt=0, description="Paper bankroll used for Kelly sizing and Kalshi equity.")
    series_seeds: list[str] = ["KXBTCD", "KXBTC", "KXBTC15M", "KXETHD", "KXETH", "KXETH15M"]
    discover_series: bool = Field(True, description="Also look through Kalshi's Crypto category for other hourly / 15-minute BTC and ETH series.")
    events_per_series: int = Field(1, ge=1, le=4, description="How many upcoming events to track per series.")
    max_event_horizon_hours: float = Field(3.0, gt=0, description="Ignore events expiring further out than this.")
    max_strikes_per_event: int = Field(24, ge=4, le=100)
    min_strikes_per_event: int = Field(9, ge=1, le=100, description="Always track at least this many strikes nearest to spot, however quiet the market.")
    strike_window_sigmas: float = Field(4.0, gt=0, description="Track strikes within this many standard deviations of spot.")
    checkpoints_minutes: list[float] = [50, 30, 15, 5, 1]
    poll: KalshiPollConfig = KalshiPollConfig()


class KrakenConfig(_Model):
    workspace: str = Field("cryptoschole", pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    spot_capital_usd: float = Field(10000.0, gt=0)
    futures_balance_usd: float = Field(10000.0, gt=0)
    status_poll_seconds: float = Field(5.0, ge=2.0, description="Resting paper limit orders only fill when a paper command runs, so we poll.")
    pairs: dict[str, str] = {"BTC": "BTCUSD", "ETH": "ETHUSD"}
    futures_symbols: dict[str, str] = {"BTC": "PF_XBTUSD", "ETH": "PF_ETHUSD"}
    futures_leverage: float = Field(5.0, ge=1.0, le=50.0)
    command_timeout_seconds: float = Field(30.0, gt=1.0)


class PricingConfig(_Model):
    model: Literal["lognormal", "student_t", "market"] = Field("lognormal", description="Default model used for trading decisions.")
    student_t_nu: float = Field(4.0, gt=2.0, description="Degrees of freedom for the fat-tailed variant (must be > 2).")
    r: float = Field(0.0, description="Annualized risk-free rate. Financing is negligible over hours.")
    averaging_window_seconds: float = Field(60.0, ge=0.0, description="Settlement averages BRTI over this final window.")
    averaging_sample_seconds: float = Field(1.0, ge=0.0, description="Spacing of the averaged index prints. 0 = the continuous textbook formula.")
    averaging_last_print_offset_seconds: float = Field(
        1.0, ge=0.0, description="How long before the close the last averaged print is taken. Kalshi's rules say 'the sixty seconds before' the close (1); 0 puts the last print on the close.")
    trimmed_mean_adjustment: bool = Field(False, description="Approximate the 20% trimmed mean as a further small variance reduction.")
    trimmed_mean_variance_factor: float = Field(0.92, gt=0, le=1.0)
    greeks_min_tau_seconds: float = Field(30.0, gt=0, description="Greeks are clamped as if at least this much time remained.")


class RealizedWeights(_Model):
    ewma_1s: float = Field(0.2, ge=0)
    ewma_1m: float = Field(0.4, ge=0)
    parkinson: float = Field(0.2, ge=0)
    garman_klass: float = Field(0.2, ge=0)

    @model_validator(mode="after")
    def _some_weight(self) -> RealizedWeights:
        if self.ewma_1s + self.ewma_1m + self.parkinson + self.garman_klass <= 0:
            raise ValueError("at least one realized-vol weight must be positive")
        return self


class VolConfig(_Model):
    implied_weight: float = Field(0.5, ge=0, le=1, description="Weight on Deribit DVOL when time to expiry is long.")
    implied_full_weight_tau_hours: float = Field(4.0, gt=0, description="At or beyond this horizon DVOL gets its full weight; it fades linearly to zero as expiry approaches.")
    ewma_lambda: float = Field(0.94, gt=0, lt=1, description="EWMA decay on 1-minute log returns (RiskMetrics default).")
    ewma_lambda_1s: float = Field(0.995, gt=0, lt=1, description="EWMA decay on 1-second log returns. 0.94 would remember only ~16 seconds.")
    realized_weights: RealizedWeights = RealizedWeights()
    ohlc_window_bars: int = Field(120, ge=10, le=720, description="1-minute bars used by Parkinson / Garman–Klass.")
    floor: float = Field(0.05, gt=0, description="Lowest annualized vol the engine will use.")
    cap: float = Field(3.0, gt=0)
    dvol_poll_seconds: float = Field(30.0, ge=5)
    manual_override: float | None = Field(None, gt=0, description="If set, every model uses exactly this annualized vol.")


class SpotConfig(_Model):
    venues: list[Literal["kraken", "coinbase", "bitstamp", "gemini"]] = ["kraken", "coinbase", "bitstamp", "gemini"]
    stale_seconds: float = Field(10.0, gt=0, description="A venue quote older than this is ignored by the median.")
    rest_poll_seconds: float = Field(2.0, ge=1.0)
    history_seconds: int = Field(3 * 3600, ge=600)


class EngineConfig(_Model):
    autostart: bool = Field(True, description="Start the engine on first launch (paper only). Later launches remember the last state.")
    tick_seconds: float = Field(2.0, ge=0.5)
    equity_snapshot_seconds: float = Field(60.0, ge=10)


class AppConfig(_Model):
    assets: list[Literal["BTC", "ETH"]] = ["BTC", "ETH"]
    display_timezone: str = "America/New_York"
    engine: EngineConfig = EngineConfig()
    kalshi: KalshiConfig = KalshiConfig()
    kraken: KrakenConfig = KrakenConfig()
    pricing: PricingConfig = PricingConfig()
    vol: VolConfig = VolConfig()
    spot: SpotConfig = SpotConfig()


class VenueLimits(_Model):
    max_position_per_market_usd: float = Field(..., gt=0, description="Largest position (at cost / notional) in any single market.")
    max_total_exposure_usd: float = Field(..., gt=0, description="Largest total exposure across the venue.")
    max_exposure_per_event_usd: float | None = Field(
        None, gt=0, description="Kalshi only: largest total cost basis in contracts on the same coin that settle at the same time. "
        "They are close to one bet, however many strikes it is spread over.")


class RiskConfig(_Model):
    kalshi: VenueLimits = VenueLimits(max_position_per_market_usd=50, max_total_exposure_usd=400, max_exposure_per_event_usd=50)
    kraken_spot: VenueLimits = VenueLimits(max_position_per_market_usd=6000, max_total_exposure_usd=9000)
    kraken_futures: VenueLimits = VenueLimits(max_position_per_market_usd=8000, max_total_exposure_usd=12000)
    max_daily_loss_usd: float = Field(150.0, gt=0, description="Realized + unrealized loss for the UTC day that auto-pauses every strategy.")
    max_orders_per_minute: int = Field(30, ge=1)
    stale_data_seconds: float = Field(15.0, gt=0, description="No trading if any model input is older than this.")
    loss_cooldown_trigger_usd: float = Field(25.0, gt=0, description="A single realized loss this large starts a cooldown.")
    loss_cooldown_seconds: float = Field(300.0, ge=0)


class NewsFeed(_Model):
    name: str
    url: str
    enabled: bool = True


class SentimentConfig(_Model):
    enabled: bool = Field(False, description="Tag headlines bullish / bearish / neutral with an LLM. Needs ANTHROPIC_API_KEY.")
    model: str = Field("claude-haiku-5-5", description="Claude model used for tagging. Labelling a headline is a small job, so the smallest model is the default.")
    max_headlines_per_run: int = Field(20, ge=1, le=100)


class NewsConfig(_Model):
    enabled: bool = True
    poll_seconds: float = Field(180.0, ge=30)
    max_age_hours: float = Field(48.0, gt=0)
    feeds: list[NewsFeed] = [
        NewsFeed(name="CoinDesk", url="https://www.coindesk.com/arc/outboundfeeds/rss/"),
        NewsFeed(name="Cointelegraph", url="https://cointelegraph.com/rss"),
        NewsFeed(name="The Block", url="https://www.theblock.co/rss.xml"),
        NewsFeed(name="Decrypt", url="https://decrypt.co/feed"),
    ]
    coin_keywords: dict[str, list[str]] = {
        "BTC": ["bitcoin", "btc", "satoshi", "microstrategy", "strategy inc", "halving"],
        "ETH": ["ethereum", "ether", "eth", "vitalik"],
        "SOL": ["solana", "sol"],
        "XRP": ["xrp", "ripple"],
        "MACRO": ["fed", "fomc", "cpi", "inflation", "rate cut", "rate hike", "sec", "etf", "treasury", "tariff"],
    }
    sentiment: SentimentConfig = SentimentConfig()


class StrategySeed(_Model):
    id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_-]{1,47}$")
    type: str
    name: str
    autostart: bool = False
    params: dict[str, Any] = {}


class StrategiesConfig(_Model):
    seeds: list[StrategySeed] = []


SECTIONS: dict[str, type[_Model]] = {
    "app": AppConfig,
    "risk": RiskConfig,
    "news": NewsConfig,
    "strategies": StrategiesConfig,
}


# --------------------------------------------------------------------------- store


class ConfigStore:
    """Loads ``config/*.yaml``, validates, and swaps sections atomically on update."""

    def __init__(self, config_dir: Path) -> None:
        self.dir = Path(config_dir)
        self.app = AppConfig()
        self.risk = RiskConfig()
        self.news = NewsConfig()
        self.strategies = StrategiesConfig()
        self.errors: dict[str, str] = {}
        self.reload()

    def _path(self, section: str) -> Path:
        return self.dir / f"{section}.yaml"

    def reload(self) -> None:
        for section, model in SECTIONS.items():
            path = self._path(section)
            if not path.is_file():
                continue
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                setattr(self, section, model.model_validate(raw))
                self.errors.pop(section, None)
            except Exception as exc:  # noqa: BLE001 - keep defaults, surface the error in the UI
                self.errors[section] = str(exc)

    def get(self, section: str) -> _Model:
        if section not in SECTIONS:
            raise KeyError(section)
        return getattr(self, section)

    def update(self, section: str, data: dict[str, Any]) -> _Model:
        """Validate ``data`` as a full replacement for ``section``; persist and hot-swap."""
        if section not in SECTIONS:
            raise KeyError(section)
        validated = SECTIONS[section].model_validate(data)
        self.dir.mkdir(parents=True, exist_ok=True)
        text = "# Edited from the CryptoSchole Settings page. Safe to edit by hand.\n" + yaml.safe_dump(
            validated.model_dump(mode="json"), sort_keys=False, allow_unicode=True
        )
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            os.replace(tmp, self._path(section))
        except OSError:
            # Read-only config dir (e.g. baked into an image): keep the change in memory.
            Path(tmp).unlink(missing_ok=True)
        setattr(self, section, validated)
        self.errors.pop(section, None)
        return validated


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Recursive dict merge used for PATCH-style settings updates."""
    out = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out
