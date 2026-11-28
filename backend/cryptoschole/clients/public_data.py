"""Keyless public market data: spot tickers (four venues), Kraken OHLC, Deribit DVOL, RSS.

Read-only by construction: this client only ever issues GET requests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from .. import clock

KRAKEN_REST = "https://api.kraken.com/0/public"
KRAKEN_PAIRS = {"BTC": "XBTUSD", "ETH": "ETHUSD"}
COINBASE_REST = "https://api.exchange.coinbase.com"
BITSTAMP_REST = "https://www.bitstamp.net/api/v2"
GEMINI_REST = "https://api.gemini.com/v1"
DERIBIT_REST = "https://www.deribit.com/api/v2"


@dataclass(frozen=True)
class Quote:
    venue: str
    asset: str
    bid: float
    ask: float
    ts: float

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)


@dataclass(frozen=True)
class Bar:
    ts: int  # bar start (unix seconds)
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class PublicData:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 8.0) -> None:
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
            headers={"User-Agent": "cryptoschole/0.1 (paper trading; public data only)", "Accept": "application/json"},
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        response = await self._client.get(url, params=params)
        response.raise_for_status()
        return response.json()

    async def get_text(self, url: str) -> str:
        """Raw text GET (RSS). A browser-like UA is needed by some publishers' CDNs."""
        response = await self._client.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; cryptoschole-rss/0.1)", "Accept": "application/rss+xml, application/xml, text/xml, */*"})
        response.raise_for_status()
        return response.text

    # ---- spot tickers -------------------------------------------------------------

    async def kraken_tickers(self, assets: list[str]) -> list[Quote]:
        pairs = ",".join(KRAKEN_PAIRS[a] for a in assets if a in KRAKEN_PAIRS)
        data = await self._get(f"{KRAKEN_REST}/Ticker", {"pair": pairs})
        if data.get("error"):
            raise RuntimeError(f"kraken: {data['error']}")
        now = clock.now()
        out = []
        for key, row in (data.get("result") or {}).items():
            asset = "BTC" if "XBT" in key or "BTC" in key else "ETH" if "ETH" in key else None
            if asset:
                out.append(Quote("kraken", asset, float(row["b"][0]), float(row["a"][0]), now))
        return out

    async def coinbase_ticker(self, asset: str) -> Quote:
        data = await self._get(f"{COINBASE_REST}/products/{asset}-USD/ticker")
        return Quote("coinbase", asset, float(data["bid"]), float(data["ask"]), clock.to_ts(data.get("time")) or clock.now())

    async def bitstamp_ticker(self, asset: str) -> Quote:
        data = await self._get(f"{BITSTAMP_REST}/ticker/{asset.lower()}usd/")
        return Quote("bitstamp", asset, float(data["bid"]), float(data["ask"]), float(data.get("timestamp") or clock.now()))

    async def gemini_ticker(self, asset: str) -> Quote:
        data = await self._get(f"{GEMINI_REST}/pubticker/{asset.lower()}usd")
        return Quote("gemini", asset, float(data["bid"]), float(data["ask"]), clock.now())

    # ---- history ------------------------------------------------------------------

    async def kraken_ohlc(self, asset: str, interval_minutes: int = 1, since: int | None = None) -> list[Bar]:
        """Up to 720 most recent bars. The last (still forming) bar is included."""
        params: dict[str, Any] = {"pair": KRAKEN_PAIRS[asset], "interval": interval_minutes}
        if since is not None:
            params["since"] = int(since)
        data = await self._get(f"{KRAKEN_REST}/OHLC", params)
        if data.get("error"):
            raise RuntimeError(f"kraken: {data['error']}")
        rows = next((v for k, v in (data.get("result") or {}).items() if k != "last"), [])
        return [Bar(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[6])) for r in rows]

    # ---- implied vol --------------------------------------------------------------

    async def deribit_dvol(self, currency: str, lookback_seconds: int = 600) -> tuple[float, float] | None:
        """Latest DVOL (30-day implied vol index) as (annualized fraction, timestamp)."""
        now_ms = int(clock.now() * 1000)
        data = await self._get(
            f"{DERIBIT_REST}/public/get_volatility_index_data",
            {"currency": currency, "start_timestamp": now_ms - lookback_seconds * 1000, "end_timestamp": now_ms, "resolution": 60},
        )
        rows = (data.get("result") or {}).get("data") or []
        if not rows:
            return None
        ts_ms, _open, _high, _low, close = rows[-1][:5]
        return float(close) / 100.0, float(ts_ms) / 1000.0

    async def deribit_dvol_history(self, currency: str, start_ts: float, end_ts: float, resolution: int = 3600) -> list[tuple[float, float]]:
        data = await self._get(
            f"{DERIBIT_REST}/public/get_volatility_index_data",
            {"currency": currency, "start_timestamp": int(start_ts * 1000), "end_timestamp": int(end_ts * 1000), "resolution": resolution},
        )
        rows = (data.get("result") or {}).get("data") or []
        return [(float(r[0]) / 1000.0, float(r[4]) / 100.0) for r in rows]
