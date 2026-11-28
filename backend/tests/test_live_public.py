"""Opt-in integration test against the REAL public endpoints (read-only, no keys).

    uv run pytest -m live_public

Catches API drift: if Kalshi, Kraken, Coinbase or Deribit change a response shape, this fails first.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from cryptoschole.clients.kalshi_http import PROD_BASE, KalshiHTTP
from cryptoschole.clients.public_data import PublicData
from cryptoschole.execution.orderbook import OrderBook
from cryptoschole.pricing.fees import FeeSchedule
from cryptoschole.services.kalshi_data import parse_market
from cryptoschole.services.news import parse_feed
from cryptoschole.settings import NewsConfig

pytestmark = pytest.mark.live_public


async def test_spot_vol_and_history_sources() -> None:
    data = PublicData()
    try:
        quotes = [await data.coinbase_ticker("BTC"), await data.bitstamp_ticker("BTC"), await data.gemini_ticker("BTC"), *(await data.kraken_tickers(["BTC", "ETH"]))]
        btc = [q.mid for q in quotes if q.asset == "BTC"]
        assert len(btc) == 4 and max(btc) / min(btc) < 1.01  # four venues within 1% of each other
        bars = await data.kraken_ohlc("BTC", 1)
        assert len(bars) > 600 and bars[-1].ts - bars[-2].ts == 60 and bars[-1].high >= bars[-1].low > 0
        dvol = await data.deribit_dvol("BTC")
        assert dvol is not None and 0.1 < dvol[0] < 3.0
    finally:
        await data.aclose()


async def test_kalshi_public_market_data() -> None:
    http = KalshiHTTP(PROD_BASE)
    try:
        series = await http.get_series("KXBTCD")
        assert series["fee_type"] in ("quadratic", "quadratic_with_maker_fees", "quadratic_with_combo_maker_fees", "flat")
        fees = FeeSchedule.from_series(series)
        events = (await http.get("/events", params={"series_ticker": "KXBTCD", "status": "open", "limit": 20}))["events"]
        assert events and all("strike_date" in e for e in events)
        raws = await http.list_markets(event_ticker=events[0]["event_ticker"])
        markets = [m for m in (parse_market(raw, "KXBTCD", "BTC", fees) for raw in raws) if m is not None]
        assert len(markets) > 20 and all(m.kind == "above" and m.interval() is not None and m.settlement["window_seconds"] == 60.0 for m in markets)
        liquid = [m for m in markets if m.yes_bid is not None and m.yes_ask is not None][:3] or markets[:3]
        books = await http.get_orderbooks([m.ticker for m in liquid])
        assert [b["ticker"] for b in books] == [m.ticker for m in liquid]
        book = OrderBook.from_api(books[0])
        for side in ("yes", "no"):
            bid, ask = book.best_bid(side), book.best_ask(side)
            assert bid is None or ask is None or Decimal(0) < bid < ask < Decimal(1)
        trades = await http.get_trades(liquid[0].ticker, limit=5)
        assert all({"yes_price_dollars", "no_price_dollars", "count_fp", "created_time", "trade_id"} <= set(t) for t in trades)
        settled = await http.list_markets(series_ticker="KXBTCD", status="settled", limit=5, max_pages=1)
        assert settled and settled[0]["result"] in ("yes", "no") and float(settled[0]["expiration_value"]) > 0
    finally:
        await http.aclose()


async def test_news_feeds_still_parse() -> None:
    data = PublicData()
    ok = 0
    try:
        for feed in NewsConfig().feeds:
            try:
                items = parse_feed(await data.get_text(feed.url), feed.name)
                ok += bool(items) and all(i.link.startswith("http") and i.title for i in items)
            except Exception:  # noqa: BLE001 - one publisher being down is not a failure of the app
                pass
    finally:
        await data.aclose()
    assert ok >= 2
