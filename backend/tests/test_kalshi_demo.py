"""Optional Kalshi DEMO mode: V2 order requests, fills, cancels, and the WebSocket book with gap resync."""

from __future__ import annotations

import json
from decimal import Decimal as Dec

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from cryptoschole.clients.kalshi_auth import KalshiSigner
from cryptoschole.clients.kalshi_http import DEMO_BASE, PROD_BASE, PROD_WS, KalshiHTTP
from cryptoschole.clients.kalshi_ws import BookKeeper, KalshiOrderbookStream, guard_ws_url
from cryptoschole.engine.strategies.base import KALSHI, OrderIntent
from cryptoschole.execution.kalshi_demo import KalshiDemoAdapter, build_order
from cryptoschole.execution.orderbook import OrderBook
from cryptoschole.safety import LiveTradingForbidden


@pytest.fixture
def signer() -> KalshiSigner:
    key = ed25519.Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return KalshiSigner("demo-key", pem)


def intent(symbol: str, qty: str, *, side: str = "yes", action: str = "buy", limit: str | None = "0.41", **kw) -> OrderIntent:
    return OrderIntent(strategy_id="edge", venue=KALSHI, symbol=symbol, action=action, side=side, qty=Dec(qty), order_type="limit",
                       limit_price=None if limit is None else Dec(limit), **kw)


def test_v2_order_bodies() -> None:
    """Single-book V2 shape: buy YES = bid at the YES price; buy NO = ask at 1 − the NO price."""
    yes = build_order(intent("T", "12"), Dec("0.41"), "cid-1")
    assert yes == {"ticker": "T", "client_order_id": "cid-1", "side": "bid", "count": "12.00", "price": "0.4100",
                   "time_in_force": "immediate_or_cancel", "self_trade_prevention_type": "taker_at_cross", "post_only": False}
    no = build_order(intent("T", "10.5", side="no"), Dec("0.40"))
    assert no["side"] == "ask" and no["price"] == "0.6000" and no["count"] == "10.50" and len(no["client_order_id"]) == 36
    sell_yes = build_order(intent("T", "3", action="sell"), Dec("0.55"))
    assert sell_yes["side"] == "ask" and sell_yes["price"] == "0.5500"
    sell_no = build_order(intent("T", "3", side="no", action="sell"), Dec("0.55"))
    assert sell_no["side"] == "bid" and sell_no["price"] == "0.4500"
    maker = build_order(intent("T", "3", post_only=True), Dec("0.40"))
    assert maker["post_only"] is True and maker["time_in_force"] == "good_till_canceled"
    assert isinstance(yes["price"], str) and isinstance(yes["count"], str)  # fixed-point strings, never floats or cents


async def test_demo_adapter_places_signed_v2_orders_and_books_the_fill(world, signer) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST" and request.url.path.endswith("/portfolio/events/orders"):
            return httpx.Response(201, json={"order_id": "3b23c1c7", "client_order_id": "x", "fill_count": "10.00", "remaining_count": "2.00",
                                             "average_fill_price": "0.4050", "average_fee_paid": "0.0170", "ts_ms": 1715793600123})
        if request.method == "DELETE":
            return httpx.Response(204)
        if request.url.path.endswith("/portfolio/balance"):
            return httpx.Response(200, json={"balance": 100000})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "x"}})

    http = KalshiHTTP(DEMO_BASE, signer=signer, transport=httpx.MockTransport(handler), max_retries=0)
    adapter = KalshiDemoAdapter(world.db, world.portfolio, world.kalshi, http)
    result = await adapter.execute(intent(market.ticker, "12", edge=0.04, p_model=0.47), decision_id=9)

    post = seen[0]
    assert post.url.host == "external-api.demo.kalshi.co" and post.url.path == "/trade-api/v2/portfolio/events/orders"
    assert {"KALSHI-ACCESS-KEY", "KALSHI-ACCESS-TIMESTAMP", "KALSHI-ACCESS-SIGNATURE"} <= {k.upper() for k in post.headers}
    body = json.loads(post.content)
    assert body["ticker"] == market.ticker and body["side"] == "bid" and body["count"] == "12.00" and body["price"] == "0.4100"

    (fill,) = result.fills
    assert result.status == "partial" and result.order_id == "3b23c1c7"
    assert (fill.mode, fill.qty, fill.price, fill.fee, fill.decision_id) == ("demo", Dec("10.00"), Dec("0.4050"), Dec("0.17"), 9)
    (pos,) = world.portfolio.positions()
    assert pos.mode == "demo" and pos.qty == Dec("10.00") and pos.entry_edge == 0.04
    assert adapter.resting_tickers() == {market.ticker}  # 2 contracts still resting on the demo book
    assert await adapter.balance() == {"balance": 100000}

    assert await adapter.cancel_all() == 1
    assert seen[-1].method == "DELETE" and seen[-1].url.host == "external-api.demo.kalshi.co" and adapter.resting_tickers() == set()
    await http.aclose()


async def test_demo_adapter_explains_refusals_and_never_wraps_production(world, signer) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"code": "market_not_found", "message": "market not found"}})

    http = KalshiHTTP(DEMO_BASE, signer=signer, transport=httpx.MockTransport(handler), max_retries=0)
    adapter = KalshiDemoAdapter(world.db, world.portfolio, world.kalshi, http)
    refused = await adapter.execute(intent(market.ticker, "5"))
    assert refused.status == "rejected" and "the demo exchange lists different markets than production" in refused.message
    assert world.portfolio.positions() == []
    assert (await adapter.execute(intent("UNKNOWN", "5"))).status == "rejected"
    await http.aclose()

    prod = KalshiHTTP(PROD_BASE, transport=httpx.MockTransport(handler))
    with pytest.raises(LiveTradingForbidden):
        KalshiDemoAdapter(world.db, world.portfolio, world.kalshi, prod)
    await prod.aclose()


# ----------------------------------------------------------------------------- WebSocket books

SNAPSHOT = {"type": "orderbook_snapshot", "sid": 2, "seq": 2, "msg": {
    "market_ticker": "FED-23DEC-T3.00", "clock": 4182057,
    "yes_dollars_fp": [["0.0800", "300.00"], ["0.2200", "333.00"]], "no_dollars_fp": [["0.5400", "20.00"], ["0.5600", "146.00"]]}}


def delta(seq: int, price: str, change: str, side: str = "yes", ticker: str = "FED-23DEC-T3.00") -> dict:
    return {"type": "orderbook_delta", "sid": 2, "seq": seq, "msg": {"market_ticker": ticker, "price_dollars": price, "delta_fp": change, "side": side}}


def test_book_keeper_applies_the_documented_messages() -> None:
    keeper = BookKeeper()
    assert keeper.apply({"type": "subscribed", "id": 1, "msg": {"channel": "orderbook_delta", "sid": 2}}) == "ignored"
    assert keeper.apply(SNAPSHOT) == "snapshot"
    book = keeper.book("FED-23DEC-T3.00")
    assert book.best_bid("yes") == Dec("0.22") and book.best_ask("yes") == Dec("0.44") and book.best_bid_size("no") == Dec("146.00")

    assert keeper.apply(delta(3, "0.2200", "-133.00")) == "delta"
    assert keeper.apply(delta(4, "0.2300", "50.00")) == "delta"
    assert keeper.apply(delta(5, "0.5600", "-146.00", side="no")) == "delta"  # level removed when it reaches zero
    book = keeper.book("FED-23DEC-T3.00")
    assert book.yes_bids[:2] == [(Dec("0.23"), Dec("50.00")), (Dec("0.22"), Dec("200.00"))]
    assert book.best_bid("no") == Dec("0.54") and keeper.gaps == 0 and keeper.book("OTHER") is None


def test_sequence_gap_marks_books_stale_until_a_snapshot_arrives() -> None:
    keeper = BookKeeper()
    keeper.apply(SNAPSHOT)
    keeper.apply(delta(3, "0.2200", "-1.00"))
    assert keeper.apply(delta(5, "0.2200", "-1.00")) == "gap"  # seq 4 never arrived
    assert keeper.gaps == 1 and keeper.book("FED-23DEC-T3.00") is None  # do not trade on a book with a hole in it
    assert keeper.apply(delta(6, "0.2200", "-1.00")) == "gap"  # still untrusted: deltas are not applied
    assert keeper.levels["FED-23DEC-T3.00"]["yes"][Dec("0.22")] == Dec("332.00")

    fresh = {**SNAPSHOT, "seq": 7}
    assert keeper.apply(fresh) == "snapshot"
    assert keeper.book("FED-23DEC-T3.00").best_bid_size("yes") == Dec("333.00")
    assert keeper.apply(delta(8, "0.2200", "-3.00")) == "delta"


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))


async def test_stream_resyncs_from_rest_and_requests_a_snapshot_after_a_gap(signer) -> None:
    rest_calls: list[list[str]] = []

    async def rest_snapshot(tickers: list[str]) -> dict[str, OrderBook]:
        rest_calls.append(tickers)
        return {t: OrderBook.from_api({"yes_dollars": [["0.2100", "10.00"]], "no_dollars": [["0.7000", "5.00"]]}) for t in tickers}

    stream = KalshiOrderbookStream(signer, lambda: ["FED-23DEC-T3.00"], rest_snapshot=rest_snapshot)
    ws = FakeSocket()
    assert await stream.handle(ws, json.dumps(SNAPSHOT)) == "snapshot"
    assert await stream.handle(ws, json.dumps(delta(3, "0.2200", "-1.00"))) == "delta"
    assert await stream.handle(ws, "not json") == "ignored"
    assert ws.sent == [] and rest_calls == []

    assert await stream.handle(ws, json.dumps(delta(9, "0.2200", "-1.00"))) == "gap"
    assert rest_calls == [["FED-23DEC-T3.00"]]
    # the REST snapshot is usable immediately…
    assert stream.books.book("FED-23DEC-T3.00").best_bid("yes") == Dec("0.21")
    # …and a consistent snapshot was requested on the socket
    (command,) = ws.sent
    assert command["cmd"] == "update_subscription" and command["params"] == {
        "channels": ["orderbook_delta"], "market_tickers": ["FED-23DEC-T3.00"], "action": "get_snapshot"}


def test_websocket_is_demo_only(signer) -> None:
    guard_ws_url("wss://external-api-ws.demo.kalshi.co/trade-api/ws/v2")
    for url in (PROD_WS, "wss://api.elections.kalshi.com/trade-api/ws/v2", "ws://external-api-ws.demo.kalshi.co/trade-api/ws/v2", "wss://evil.example/ws"):
        with pytest.raises(LiveTradingForbidden):
            guard_ws_url(url)
    with pytest.raises(LiveTradingForbidden):
        KalshiOrderbookStream(signer, lambda: [], url=PROD_WS)
