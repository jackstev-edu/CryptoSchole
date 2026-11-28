"""Guarded Kalshi HTTP client.

Production hosts are READ-ONLY: only GET is ever sent to them, and never with
credentials. Any state-changing method is allowed only to the demo exchange.
The guard runs twice: once in ``request()`` and again in an httpx request hook,
so code that reaches for the underlying client cannot bypass it.
"""

from __future__ import annotations

import asyncio
import email.utils
import random
from typing import Any
from urllib.parse import urlsplit

import httpx
import structlog

from .. import clock
from ..safety import LiveTradingForbidden
from .kalshi_auth import KalshiSigner

log = structlog.get_logger(__name__)

PROD_HOSTS = frozenset({"external-api.kalshi.com", "api.elections.kalshi.com"})
DEMO_HOSTS = frozenset({"external-api.demo.kalshi.co", "demo-api.kalshi.co"})
PROD_BASE = "https://external-api.kalshi.com/trade-api/v2"
DEMO_BASE = "https://external-api.demo.kalshi.co/trade-api/v2"
PROD_WS = "wss://external-api-ws.kalshi.com/trade-api/ws/v2"
DEMO_WS = "wss://external-api-ws.demo.kalshi.co/trade-api/ws/v2"
DEMO_WS_HOSTS = frozenset({"external-api-ws.demo.kalshi.co", "demo-api.kalshi.co"})

READ_ONLY_METHODS = frozenset({"GET", "HEAD"})


def guard_request(method: str, url: str, *, signed: bool = False) -> None:
    """Raise ``LiveTradingForbidden`` unless this request is provably harmless.

    * unknown hosts: refused outright;
    * production: GET/HEAD only, and never signed (no production credentials exist here);
    * demo: anything.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    verb = method.upper()
    if parts.scheme != "https":
        raise LiveTradingForbidden(f"Kalshi requests must use https, got {parts.scheme!r}")
    if host in DEMO_HOSTS:
        return
    if host in PROD_HOSTS:
        if verb not in READ_ONLY_METHODS:
            raise LiveTradingForbidden(
                f"{verb} to Kalshi production host {host} is forbidden. "
                "CryptoSchole only reads production market data; orders exist only on the demo exchange."
            )
        if signed:
            raise LiveTradingForbidden("signed requests to Kalshi production are forbidden")
        return
    raise LiveTradingForbidden(f"{host!r} is not a known Kalshi host")


class KalshiHTTPError(RuntimeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"Kalshi HTTP {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class KalshiHTTP:
    """Minimal async client for one base URL (production read-only, or demo)."""

    def __init__(
        self,
        base_url: str = PROD_BASE,
        *,
        signer: KalshiSigner | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
        max_retries: int = 4,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        host = (urlsplit(self.base_url).hostname or "").lower()
        if host not in PROD_HOSTS and host not in DEMO_HOSTS:
            raise LiveTradingForbidden(f"{host!r} is not a known Kalshi host")
        self.is_demo = host in DEMO_HOSTS
        if signer is not None and not self.is_demo:
            raise LiveTradingForbidden("credentials may only be attached to the Kalshi demo client")
        self._signer = signer
        self._path_prefix = urlsplit(self.base_url).path  # "/trade-api/v2"
        self.max_retries = max_retries
        self.clock_skew: float | None = None
        self.last_ok: float | None = None
        self.last_error: str | None = None
        self.backoff_until = 0.0
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
            headers={"User-Agent": "cryptoschole/0.1 (paper trading)", "Accept": "application/json"},
            event_hooks={"request": [self._hook]},
        )

    async def _hook(self, request: httpx.Request) -> None:
        guard_request(request.method, str(request.url), signed="KALSHI-ACCESS-SIGNATURE" in request.headers)

    async def aclose(self) -> None:
        await self._client.aclose()

    def _note_skew(self, response: httpx.Response) -> None:
        header = response.headers.get("Date")
        if not header:
            return
        try:
            server = email.utils.parsedate_to_datetime(header).timestamp()
        except (TypeError, ValueError):
            return
        self.clock_skew = clock.now() - server
        if abs(self.clock_skew) > 5:
            log.warning("kalshi.clock_skew", skew_seconds=round(self.clock_skew, 1),
                        hint="Kalshi signatures tolerate 30s; sync your system clock")

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | list[tuple[str, Any]] | None = None,
        json: Any = None,
        auth: bool = False,
    ) -> Any:
        verb = method.upper()
        url = f"{self.base_url}{path}"
        if auth and self._signer is None:
            raise KalshiHTTPError(401, "no_credentials", "Kalshi demo key is not configured")
        guard_request(verb, url, signed=auth)

        attempt = 0
        while True:
            wait = self.backoff_until - clock.now()
            if wait > 0:
                await asyncio.sleep(min(wait, 30.0))
            headers = self._signer.headers(verb, f"{self._path_prefix}{path}") if auth and self._signer else {}
            try:
                response = await self._client.request(verb, url, params=params, json=json, headers=headers)
            except httpx.HTTPError as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                if verb in READ_ONLY_METHODS and attempt < self.max_retries:
                    await asyncio.sleep(_backoff(attempt))
                    attempt += 1
                    continue
                raise KalshiHTTPError(0, "network", self.last_error) from exc

            self._note_skew(response)
            if response.status_code == 429 or (response.status_code >= 500 and verb in READ_ONLY_METHODS):
                delay = _backoff(attempt)
                self.backoff_until = clock.now() + delay
                self.last_error = f"HTTP {response.status_code}"
                if attempt < self.max_retries:
                    log.warning("kalshi.backoff", status=response.status_code, delay=round(delay, 2), path=path)
                    attempt += 1
                    continue
            if response.status_code >= 400:
                code, message = "http_error", response.text[:300]
                try:
                    err = response.json().get("error", {})
                    code, message = err.get("code", code), err.get("message", message)
                except Exception:  # noqa: BLE001
                    pass
                self.last_error = f"HTTP {response.status_code} {code}"
                raise KalshiHTTPError(response.status_code, code, message)
            self.last_ok = clock.now()
            self.last_error = None
            if response.status_code == 204 or not response.content:
                return None
            return response.json()

    async def get(self, path: str, *, params: Any = None, auth: bool = False) -> Any:
        return await self.request("GET", path, params=params, auth=auth)

    # ---- public market data (no auth) ------------------------------------------

    async def get_series(self, series_ticker: str) -> dict[str, Any]:
        return (await self.get(f"/series/{series_ticker}"))["series"]

    async def list_series(self, category: str = "Crypto") -> list[dict[str, Any]]:
        return (await self.get("/series", params={"category": category})).get("series") or []

    async def list_markets(self, **params: Any) -> list[dict[str, Any]]:
        """All pages of GET /markets for the given filters."""
        out: list[dict[str, Any]] = []
        cursor = ""
        limit = int(params.pop("limit", 1000))
        max_pages = int(params.pop("max_pages", 5))
        for _ in range(max_pages):
            query = {k: v for k, v in params.items() if v is not None}
            query["limit"] = limit
            if cursor:
                query["cursor"] = cursor
            page = await self.get("/markets", params=query)
            out.extend(page.get("markets") or [])
            cursor = page.get("cursor") or ""
            if not cursor:
                break
        return out

    async def get_market(self, ticker: str) -> dict[str, Any]:
        return (await self.get(f"/markets/{ticker}"))["market"]

    async def get_event(self, event_ticker: str) -> dict[str, Any]:
        return await self.get(f"/events/{event_ticker}")

    async def get_orderbook(self, ticker: str, depth: int = 0) -> dict[str, Any]:
        params = {"depth": depth} if depth else None
        return (await self.get(f"/markets/{ticker}/orderbook", params=params)).get("orderbook_fp") or {}

    async def get_orderbooks(self, tickers: list[str]) -> list[dict[str, Any]]:
        """Batch order books (max 100 tickers per request). Returns the raw entries."""
        out: list[dict[str, Any]] = []
        for i in range(0, len(tickers), 100):
            chunk = tickers[i : i + 100]
            page = await self.get("/markets/orderbooks", params=[("tickers", t) for t in chunk])
            out.extend(page.get("orderbooks") or [])
        return out

    async def get_trades(self, ticker: str, *, min_ts: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"ticker": ticker, "limit": limit}
        if min_ts is not None:
            params["min_ts"] = int(min_ts)
        return (await self.get("/markets/trades", params=params)).get("trades") or []

    async def get_candlesticks(
        self, series_ticker: str, ticker: str, start_ts: int, end_ts: int, period_interval: int = 1
    ) -> list[dict[str, Any]]:
        params = {"start_ts": int(start_ts), "end_ts": int(end_ts), "period_interval": period_interval}
        return (await self.get(f"/series/{series_ticker}/markets/{ticker}/candlesticks", params=params)).get("candlesticks") or []


def _backoff(attempt: int, base: float = 0.5, cap: float = 30.0) -> float:
    """Exponential backoff with full jitter."""
    return random.uniform(0.5, 1.0) * min(cap, base * (2**attempt))
