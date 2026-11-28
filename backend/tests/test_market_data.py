"""Market data layer: spot proxy, vol service, Kraken WS parsing, order books, Kalshi discovery, pricing service."""

from __future__ import annotations

import json
import math
from decimal import Decimal as Dec

import httpx
import pytest

from cryptoschole.clients.kalshi_http import PROD_BASE, KalshiHTTP
from cryptoschole.clients.kraken_ws import backoff_delay, parse_ticker_message
from cryptoschole.clients.public_data import Bar, PublicData, Quote
from cryptoschole.execution.orderbook import OrderBook, WalkFill, filled_qty, vwap
from cryptoschole.pricing import binary
from cryptoschole.pricing.fees import FeeSchedule
from cryptoschole.services.kalshi_data import (
    EventState,
    KalshiData,
    asset_of,
    parse_market,
    parse_settlement_method,
)
from cryptoschole.services.pricing import PricingService
from cryptoschole.services.spot import SpotService
from cryptoschole.services.vol import VolService

from .conftest import T0, kalshi_market

# ----------------------------------------------------------------------------- spot proxy


def test_proxy_is_the_median_of_fresh_venues(config, bus, fake_clock) -> None:
    spot = SpotService(config, bus, data=None)
    for venue, mid in (("kraken", 59000.0), ("coinbase", 58990.0), ("bitstamp", 59004.0)):
        spot.on_quote(Quote(venue, "BTC", mid - 0.5, mid + 0.5, 0.0))
    assert spot.price("BTC") == 59000.0
    spot.on_quote(Quote("gemini", "BTC", 59009.5, 59010.5, 0.0))  # even count → mean of the middle two
    assert spot.price("BTC") == pytest.approx(59002.0)
    # one venue goes wild: the median barely moves (this is why it is a median, not a mean)
    spot.on_quote(Quote("coinbase", "BTC", 10.0, 11.0, 0.0))
    assert spot.price("BTC") == pytest.approx(59002.0)
    assert spot.price("ETH") is None


def test_stale_venues_drop_out_and_staleness_is_visible(config, bus, fake_clock) -> None:
    spot = SpotService(config, bus, data=None)
    spot.on_quote(Quote("kraken", "BTC", 59000, 59001, 0.0))
    fake_clock.advance(6)
    spot.on_quote(Quote("coinbase", "BTC", 59100, 59101, 0.0))
    assert spot.price("BTC") == pytest.approx((59000.5 + 59100.5) / 2)
    fake_clock.advance(6)  # kraken is now 12 s old (> stale_seconds = 10)
    assert spot.price("BTC") == pytest.approx(59100.5)
    assert spot.age("BTC") == pytest.approx(6.0)
    fake_clock.advance(20)
    assert spot.price("BTC") is None and spot.age("BTC") == pytest.approx(26.0)
    spot.on_quote(Quote("kraken", "BTC", 0.0, 59001, 0.0))  # garbage is ignored
    assert spot.price("BTC") is None


def test_window_mean_bars_and_listeners(config, bus, fake_clock) -> None:
    spot = SpotService(config, bus, data=None)
    samples, bars = [], []
    spot.sample_listeners.append(lambda a, ts, p: samples.append((ts, p)))
    spot.bar_listeners.append(lambda a, b: bars.append(b))
    start = int(T0) - int(T0) % 60
    for i in range(130):
        spot.record_sample("BTC", start + i, 59000.0 + i)
    spot.record_sample("BTC", start + 129, 1.0)  # duplicate second is ignored
    assert len(samples) == 130
    mean, n = spot.window_mean("BTC", start + 60, start + 120)
    assert n == 60 and mean == pytest.approx(59000.0 + 89.5)
    assert spot.window_mean("BTC", start + 500, start + 560) == (None, 0)
    assert spot.window_mean("ETH", 0, 1) == (None, 0)
    assert [(b.ts, b.open, b.high, b.low, b.close) for b in bars] == [
        (start, 59000.0, 59059.0, 59000.0, 59059.0), (start + 60, 59060.0, 59119.0, 59060.0, 59119.0)]
    assert spot.recent_bars("BTC", 5)[-1].ts == start + 120  # the forming bar is included
    assert len(spot.closed_bars("BTC", 5)) == 2


async def test_public_data_parsers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert request.method == "GET"
        if "coinbase" in url:
            return httpx.Response(200, json={"ask": "59160.24", "bid": "59160.23", "price": "59160.23", "time": "2026-11-28T12:47:14.095114811Z"})
        if "bitstamp" in url:
            return httpx.Response(200, json={"timestamp": "1795870038", "bid": "59167.17", "ask": "59167.18"})
        if "gemini" in url:
            return httpx.Response(200, json={"bid": "59158.98000", "ask": "59158.99000", "last": "59168.54"})
        if "Ticker" in url:
            return httpx.Response(200, json={"error": [], "result": {
                "XETHZUSD": {"a": ["1646.88000", "1", "1.000"], "b": ["1646.78000", "5", "5.000"]},
                "XXBTZUSD": {"a": ["59166.90000", "3", "3.000"], "b": ["59166.80000", "1", "1.000"]}}})
        if "OHLC" in url:
            return httpx.Response(200, json={"error": [], "result": {"XXBTZUSD": [
                [1795869780, "59165.6", "59179.3", "59160.3", "59165.2", "59171.2", "0.93757417", 71],
                [1795869840, "59165.1", "59175.8", "59165.1", "59175.8", "59169.6", "0.07108229", 72]], "last": 1795869780}})
        if "volatility_index" in url:
            return httpx.Response(200, json={"jsonrpc": "2.0", "result": {"data": [[1795869960000, 53.23, 53.23, 53.23, 53.23], [1795870020000, 53.23, 53.25, 53.22, 53.24]], "continuation": None}})
        return httpx.Response(404)

    data = PublicData(transport=httpx.MockTransport(handler))
    assert (await data.coinbase_ticker("BTC")).mid == pytest.approx(59160.235)
    assert (await data.bitstamp_ticker("BTC")).bid == 59167.17
    assert (await data.gemini_ticker("BTC")).ask == 59158.99
    quotes = {q.asset: q for q in await data.kraken_tickers(["BTC", "ETH"])}
    assert quotes["BTC"].mid == pytest.approx(59166.85) and quotes["ETH"].bid == 1646.78
    bars = await data.kraken_ohlc("BTC")
    assert bars[0] == Bar(1795869780, 59165.6, 59179.3, 59160.3, 59165.2, 0.93757417)
    assert await data.deribit_dvol("BTC") == (pytest.approx(0.5324), 1795870020.0)
    await data.aclose()


def test_kraken_ws_ticker_parsing_and_backoff() -> None:
    update = json.dumps({"channel": "ticker", "type": "update", "data": [{"symbol": "BTC/USD", "bid": 59166.8, "bid_qty": 1.0, "ask": 59166.9, "ask_qty": 3.0, "last": 59166.8}]})
    (quote,) = parse_ticker_message(update)
    assert (quote.venue, quote.asset, quote.bid, quote.ask) == ("kraken", "BTC", 59166.8, 59166.9)
    assert parse_ticker_message('{"channel":"heartbeat"}') == []
    assert parse_ticker_message('{"method":"subscribe","success":true}') == []
    assert parse_ticker_message("not json") == []
    assert parse_ticker_message(json.dumps({"channel": "ticker", "data": [{"symbol": "DOGE/USD", "bid": 1, "ask": 2}]})) == []
    # exponential with jitter, capped
    for attempt, ceiling in ((0, 0.5), (3, 4.0), (20, 30.0)):
        for _ in range(20):
            assert 0.5 * ceiling <= backoff_delay(attempt) <= ceiling


# ----------------------------------------------------------------------------- vol service


def test_vol_service_blends_dvol_with_realized(config, bus, fake_clock) -> None:
    spot = SpotService(config, bus, data=None)
    vol = VolService(config, bus, data=None, spot=spot)
    assert vol.sigma("BTC", 3600).source == "floor"  # nothing known yet

    vol.dvol["BTC"] = (0.55, fake_clock())
    only_implied = vol.sigma("BTC", 3600)
    assert only_implied.source == "implied" and only_implied.sigma == 0.55

    # feed 400 one-second samples of a path with ~80% vol
    import random

    rng = random.Random(5)
    step = 0.8 / math.sqrt(365 * 24 * 3600)
    price = 59000.0
    start = int(fake_clock())
    for i in range(400):
        price *= math.exp(step * rng.gauss(0, 1))
        spot.record_sample("BTC", start + i, price)
    comps = vol.components("BTC")
    assert comps["ewma_1s"] == pytest.approx(0.8, rel=0.35)
    blended = vol.sigma("BTC", 3600)
    assert blended.source == "blend" and blended.implied_weight == pytest.approx(0.125)  # 0.5 × 1h/4h
    assert blended.sigma == pytest.approx(0.125 * 0.55 + 0.875 * blended.realized)
    assert vol.sigma("BTC", 8 * 3600).implied_weight == 0.5

    fake_clock.advance(16 * 60)  # DVOL older than 15 minutes is no longer trusted
    assert vol.implied("BTC") is None and vol.sigma("BTC", 3600).source == "realized"
    config.app.vol.manual_override = 0.42
    assert vol.sigma("BTC", 3600).sigma == 0.42


def test_one_second_ewma_skips_gaps(config, bus, fake_clock) -> None:
    spot = SpotService(config, bus, data=None)
    vol = VolService(config, bus, data=None, spot=spot)
    t = int(fake_clock())
    spot.record_sample("BTC", t, 59000.0)
    spot.record_sample("BTC", t + 1, 59001.0)
    spot.record_sample("BTC", t + 300, 61000.0)  # a 5-minute outage: this jump is not a 1 s return
    assert vol.ewma_1s["BTC"].count == 1


# ----------------------------------------------------------------------------- order book

BOOK = {"orderbook_fp": {
    "yes_dollars": [["0.3000", "50.00"], ["0.3300", "100.00"], ["0.3400", "853.23"]],
    "no_dollars": [["0.5000", "400.00"], ["0.6400", "200.00"], ["0.6500", "265.61"], ["0.0000", "9"], ["0.2", "0"]],
}}


def test_asks_are_derived_from_the_opposite_bids() -> None:
    book = OrderBook.from_api(BOOK)
    assert book.best_bid("yes") == Dec("0.34") and book.best_bid("no") == Dec("0.65")
    assert book.best_ask("yes") == Dec("0.35")  # 1 − best NO bid
    assert book.best_ask("no") == Dec("0.66")   # 1 − best YES bid
    assert book.asks("yes") == [(Dec("0.35"), Dec("265.61")), (Dec("0.36"), Dec("200.00")), (Dec("0.50"), Dec("400.00"))]
    assert book.mid() == Dec("0.345") and book.spread() == Dec("0.01")
    assert book.best_ask_size("yes") == Dec("265.61") and book.depth("yes", 2) == Dec("465.61")
    assert all(isinstance(p, Dec) for p, _ in book.yes_bids)
    empty = OrderBook.from_api({})
    assert empty.best_ask("yes") is None and empty.mid() is None and empty.walk_buy("yes", Dec(5)) == []


def test_walking_the_book_for_taker_fills() -> None:
    book = OrderBook.from_api(BOOK)
    fills = book.walk_buy("yes", Dec("300"))
    assert fills == [WalkFill(Dec("0.35"), Dec("265.61")), WalkFill(Dec("0.36"), Dec("34.39"))]
    assert filled_qty(fills) == Dec("300")
    assert vwap(fills) == (Dec("0.35") * Dec("265.61") + Dec("0.36") * Dec("34.39")) / Dec("300")
    # a limit caps how deep we go: partial fill
    limited = book.walk_buy("yes", Dec("300"), limit=Dec("0.35"))
    assert limited == [WalkFill(Dec("0.35"), Dec("265.61"))]
    assert book.walk_buy("yes", Dec("10"), limit=Dec("0.34")) == []
    # buying NO walks the YES bids; selling YES hits the YES bids
    assert book.walk_buy("no", Dec("900")) == [WalkFill(Dec("0.66"), Dec("853.23")), WalkFill(Dec("0.67"), Dec("46.77"))]
    assert book.walk_sell("yes", Dec("900"), limit=Dec("0.33")) == [WalkFill(Dec("0.34"), Dec("853.23")), WalkFill(Dec("0.33"), Dec("46.77"))]
    assert vwap([]) is None


def test_consuming_liquidity_prevents_double_fills() -> None:
    book = OrderBook.from_api(BOOK)
    first = book.walk_buy("yes", Dec("300"))
    book.consume("yes", "buy", first)
    assert book.best_ask("yes") == Dec("0.36") and book.best_ask_size("yes") == Dec("165.61")
    sold = book.walk_sell("yes", Dec("853.23"))
    book.consume("yes", "sell", sold)
    assert book.best_bid("yes") == Dec("0.33")


# ----------------------------------------------------------------------------- Kalshi parsing


def test_settlement_method_is_parsed_from_rules_text() -> None:
    hourly = parse_settlement_method(kalshi_market()["rules_primary"], kalshi_market()["rules_secondary"])
    assert hourly == {"method": "mean", "window_seconds": 60.0, "trimmed": False, "index": "BRTI", "relative_strike": False}
    updown = parse_settlement_method(
        "If the simple average of the sixty seconds of CF Benchmarks' BRTI before 7:45 AM EST on Nov 28, 2026 is at least the simple "
        "average of the sixty seconds of CF Benchmarks' BRTI before 7:30 AM EST on November 28, 2026, then the market resolves to Yes.")
    assert updown["relative_strike"] and updown["window_seconds"] == 60.0
    trimmed = parse_settlement_method("The average of the 60 seconds of ETHUSD_RTI, after removing the top and bottom 20% of values (trimmed mean).")
    assert trimmed["trimmed"] and trimmed["method"] == "trimmed_mean" and trimmed["index"] == "ETHUSD_RTI"
    assert asset_of("Bitcoin price Above/below") == "BTC" and asset_of("ETH 15 min") == "ETH"
    assert asset_of("Bitcoin Cash price Above/below") is None and asset_of("Solana range") is None


def test_parse_market_shapes() -> None:
    fees = FeeSchedule()
    above = parse_market(kalshi_market(), "KXBTCD", "BTC", fees)
    assert above.kind == "above" and above.interval() == pytest.approx((58999.995, math.inf))
    assert above.yes_bid == Dec("0.4000") and above.yes_ask == Dec("0.4100") and above.mid() == pytest.approx(0.405)
    assert above.best("no") == (Dec("0.5900"), Dec("0.6000"))
    assert above.settlement["window_seconds"] == 60.0

    bucket = parse_market(kalshi_market("KXBTC-26NOV2808-B59050", strike_type="between", floor=59000.0, cap=59099.99), "KXBTC", "BTC", fees)
    assert bucket.kind == "range" and bucket.interval() == pytest.approx((58999.995, 59099.995)) and bucket.strike == pytest.approx(59049.995)
    low_tail = parse_market(kalshi_market("KXBTC-26NOV2808-T52200", strike_type="less", floor=None, cap=52200.0), "KXBTC", "BTC", fees)
    assert low_tail.kind == "range" and low_tail.interval() == pytest.approx((0.0, 52199.995))

    tbd = parse_market(kalshi_market("KXBTC15M-26NOV280745-45", strike_type="greater_or_equal", floor=None,
                                     rules="... is at least the simple average of the sixty seconds of CF Benchmarks' BRTI before 7:30 AM ..."), "KXBTC15M", "BTC", fees)
    assert tbd.kind == "updown" and not tbd.strike_known and tbd.interval() is None
    tbd.floor_strike = 59220.92
    assert tbd.strike_known and tbd.interval()[0] == pytest.approx(59220.915)

    one_sided = parse_market(kalshi_market(yes_bid="0.0000", yes_ask="0.0100"), "KXBTCD", "BTC", fees)
    assert one_sided.yes_bid is None and one_sided.mid() is None  # no bid → no mid
    assert parse_market(kalshi_market(strike_type="custom"), "KXBTCD", "BTC", fees) is None
    assert parse_market(kalshi_market(close_time=""), "KXBTCD", "BTC", fees) is None


# ----------------------------------------------------------------------------- Kalshi service


def _kalshi_service(config, bus, db, handler, spot=59040.0, sigma=0.6) -> KalshiData:
    http = KalshiHTTP(PROD_BASE, transport=httpx.MockTransport(handler), max_retries=0)
    return KalshiData(config, bus, http, lambda asset: spot, lambda asset, tau: sigma, db)


async def test_discovery_tracking_books_and_settlement(config, bus, db, fake_clock) -> None:
    config.app.kalshi.series_seeds = ["KXBTCD"]
    config.app.kalshi.discover_series = False
    config.app.assets = ["BTC"]
    close = fake_clock() + 1800
    iso = __import__("cryptoschole.clock", fromlist=["iso"]).iso
    strikes = [58000 + 100 * i - 0.01 for i in range(1, 22)]  # 58099.99 … 60099.99
    state = {"settled": False}
    seen: list[str] = []

    def market(k: float) -> dict:
        settled = state["settled"]
        return kalshi_market(f"KXBTCD-E-T{k:.2f}", event="KXBTCD-E", floor=k, close_time=iso(close), open_time=iso(close - 3600),
                             status="finalized" if settled else "active",
                             result=("yes" if 59051.20 > k else "no") if settled else "",
                             expiration_value="59051.20" if settled else "")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        path = request.url.path
        seen.append(path)
        if path.endswith("/series/KXBTCD"):
            return httpx.Response(200, json={"series": {"ticker": "KXBTCD", "title": "Bitcoin price Above/below", "frequency": "hourly", "fee_type": "quadratic", "fee_multiplier": 1}})
        if path.endswith("/events"):
            return httpx.Response(200, json={"events": [
                {"event_ticker": "KXBTCD-E", "strike_date": iso(close), "title": "BTC price?"},
                {"event_ticker": "KXBTCD-LATER", "strike_date": iso(close + 3600), "title": "next hour"},
                {"event_ticker": "KXBTCD-FAR", "strike_date": iso(close + 9 * 3600), "title": "5pm"}], "cursor": ""})
        if path.endswith("/markets/orderbooks"):
            tickers = request.url.params.get_list("tickers")
            return httpx.Response(200, json={"orderbooks": [{"ticker": t, **BOOK} for t in tickers]})
        if path.endswith("/markets"):
            assert request.url.params["event_ticker"] == "KXBTCD-E"
            return httpx.Response(200, json={"markets": [market(k) for k in strikes], "cursor": ""})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": path}})

    svc = _kalshi_service(config, bus, db, handler)
    await svc.discover()
    assert list(svc.events) == ["KXBTCD-E"]  # nearest expiry only (events_per_series = 1)
    event = svc.events["KXBTCD-E"]
    assert len(event.markets) == 21 and svc.series["KXBTCD"]["fees"].taker_rate == Dec("0.07")

    # ±4σ at 60% vol over 30 min ≈ ±$1,070 → the strikes near 59,040 are tracked, far ones are not
    tracked = sorted(m.floor_strike for m in svc.tracked_markets())
    assert 58999.99 in tracked and 59099.99 in tracked
    assert len(tracked) == 21 or tracked[0] > 57900
    config.app.kalshi.max_strikes_per_event = 6
    svc.select_tracked(event)
    assert len(svc.tracked_markets()) == 6
    assert {round(m.floor_strike) for m in svc.tracked_markets()} == {58800, 58900, 59000, 59100, 59200, 59300}
    # a position far from the money must stay tracked so it can be marked and settled
    svc.interest = lambda: {"KXBTCD-E-T60099.99"}
    svc.select_tracked(event)
    assert svc.find("KXBTCD-E-T60099.99").tracked

    await svc.refresh_books()
    held = svc.find("KXBTCD-E-T58999.99")
    assert held.book is not None and held.best("yes") == (Dec("0.34"), Dec("0.35"))
    assert svc.age() == pytest.approx(0.0)

    # expiry → the event moves to "awaiting settlement"; results arrive later
    results: list = []
    svc.settlement_listeners.append(lambda ev, markets: results.append((ev.event_ticker, {m.ticker: m.result for m in markets})))
    fake_clock.advance(1800 + 30)
    await svc.check_settlements()
    assert "KXBTCD-E" in svc.closed and results == []  # Kalshi has not published yet
    state["settled"] = True
    fake_clock.advance(60)
    await svc.check_settlements()
    (name, outcome), = results
    assert name == "KXBTCD-E" and outcome["KXBTCD-E-T58999.99"] == "yes" and outcome["KXBTCD-E-T59099.99"] == "no"
    assert svc.closed == {} and held.expiration_value == 59051.20
    assert all(not p.startswith("/trade-api/v2/portfolio") for p in seen)


async def test_series_discovery_filters_to_short_dated_btc_eth(config, bus, db, fake_clock) -> None:
    config.app.kalshi.series_seeds = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series"):
            assert request.url.params["category"] == "Crypto"
            return httpx.Response(200, json={"series": [
                {"ticker": "KXBTCD", "title": "Bitcoin price Above/below", "frequency": "hourly", "fee_type": "quadratic", "fee_multiplier": 1},
                {"ticker": "KXETH15M", "title": "ETH 15 min", "frequency": "fifteen_min", "fee_type": "quadratic", "fee_multiplier": 1},
                {"ticker": "KXBCHD", "title": "Bitcoin Cash price Above/below", "frequency": "hourly"},
                {"ticker": "BTCD", "title": "Bitcoin price Above/below", "frequency": "daily"},
                {"ticker": "KXSOLD", "title": "Solana price", "frequency": "hourly"}]})
        return httpx.Response(200, json={"events": [], "cursor": ""})

    svc = _kalshi_service(config, bus, db, handler)
    await svc.discover()
    assert set(svc.series) == {"KXBTCD", "KXETH15M"}
    assert svc.series["KXETH15M"]["asset"] == "ETH"


# ----------------------------------------------------------------------------- pricing service


def test_pricing_service_quote_and_snapshot(config, stub_spot, stub_vol, fake_clock) -> None:
    pricing = PricingService(config, stub_spot, stub_vol)
    market = parse_market(kalshi_market(close_time=__import__("cryptoschole.clock", fromlist=["iso"]).iso(fake_clock() + 1800)), "KXBTCD", "BTC", FeeSchedule())
    quote = pricing.quote(market)
    expected = binary.prob_above(59000.0, 58999.995, 0.6, 1800.0)
    assert quote.p("lognormal") == pytest.approx(expected)
    assert quote.p("student_t") != quote.p("lognormal") and quote.p("market") == pytest.approx(0.405)
    assert quote.greeks.delta == pytest.approx(binary.interval_greeks(59000.0, 58999.995, math.inf, 0.6, 1800.0).delta)
    snap = quote.snapshot("lognormal")
    for key in ("S", "K_lo", "tau_s", "sigma", "sigma_source", "p_model", "yes_bid", "yes_ask", "averaging_window_s", "delta"):
        assert snap[key] is not None, key
    assert snap["K_hi"] is None and snap["yes_ask"] == "0.4100" and snap["model"] == "lognormal"
    json.dumps(snap)  # must be serializable as-is

    stub_spot.prices.pop("BTC")
    assert pricing.quote(market) is None  # no spot → no quote → no trade


def test_pricing_service_uses_observed_average_inside_the_final_window(config, stub_spot, stub_vol, fake_clock) -> None:
    pricing = PricingService(config, stub_spot, stub_vol)
    iso = __import__("cryptoschole.clock", fromlist=["iso"]).iso
    close = fake_clock() + 20
    market = parse_market(kalshi_market(close_time=iso(close)), "KXBTCD", "BTC", FeeSchedule())
    stub_spot.means[("BTC", close - 60, fake_clock())] = (58950.0, 40)  # 40 s observed, well below the strike
    quote = pricing.quote(market)
    assert quote.obs_mean == 58950.0 and quote.obs_seconds == 40
    assert quote.p("lognormal") == pytest.approx(binary.prob_above(59000.0, 58999.995, 0.6, 20.0, obs_mean=58950.0))
    assert quote.p("lognormal") < 0.01 and quote.greeks.clamped


def test_pricing_service_handles_unpublished_up_down_strike(config, stub_spot, stub_vol, fake_clock) -> None:
    pricing = PricingService(config, stub_spot, stub_vol)
    iso = __import__("cryptoschole.clock", fromlist=["iso"]).iso
    open_ts = fake_clock() - 10
    market = parse_market(kalshi_market("KXBTC15M-X-45", strike_type="greater_or_equal", floor=None, open_time=iso(open_ts), close_time=iso(open_ts + 900),
                                        rules="... is at least the simple average of the sixty seconds ..."), "KXBTC15M", "BTC", FeeSchedule())
    stub_spot.means[("BTC", open_ts - 60, open_ts)] = (59030.0, 60)
    quote = pricing.quote(market)
    assert quote.strike_state == "estimated" and quote.lo == 59030.0 and quote.p("lognormal") < 0.5
    market.floor_strike = 58990.0  # Kalshi publishes the real strike
    quote = pricing.quote(market)
    assert quote.strike_state == "known" and quote.p("lognormal") > 0.5
    assert isinstance(EventState("E", "S", "BTC", 0.0).kind, str)


async def test_positions_in_markets_that_expired_during_a_restart_are_recovered_and_settled(config, bus, db, fake_clock) -> None:
    """After a restart the expired event is no longer 'open', so it must be looked up by ticker."""
    from cryptoschole import clock as clk

    closed_at = fake_clock() - 300  # expired five minutes ago, while the app was down
    raw = kalshi_market("KXBTC15M-OLD-15", event="KXBTC15M-OLD", strike_type="greater_or_equal", floor=59288.85, close_time=clk.iso(closed_at),
                        open_time=clk.iso(closed_at - 900), status="finalized", result="yes", expiration_value="59301.10",
                        rules="... is at least the simple average of the sixty seconds ...")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if path.endswith("/markets/KXBTC15M-OLD-15"):
            return httpx.Response(200, json={"market": raw})
        if path.endswith("/markets/GONE-1"):
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "no such market"}})
        if path.endswith("/series/KXBTC15M"):
            return httpx.Response(200, json={"series": {"ticker": "KXBTC15M", "title": "BTC 15 min", "frequency": "fifteen_min", "fee_type": "quadratic", "fee_multiplier": 1}})
        if path.endswith("/markets"):
            return httpx.Response(200, json={"markets": [raw], "cursor": ""})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": path}})

    svc = _kalshi_service(config, bus, db, handler)
    svc.interest = lambda: {"KXBTC15M-OLD-15", "GONE-1"}  # an open position and a market Kalshi no longer knows
    settled: list = []
    svc.settlement_listeners.append(lambda ev, markets: settled.append((ev.event_ticker, [(m.ticker, m.result, m.expiration_value) for m in markets])))

    await svc.check_settlements()
    assert settled == [("KXBTC15M-OLD", [("KXBTC15M-OLD-15", "yes", 59301.10)])]
    assert svc.series["KXBTC15M"]["asset"] == "BTC" and svc.closed == {}

    # a market that cannot be found is retried a few times, then left alone instead of being asked for forever
    for _ in range(6):
        await svc.check_settlements()
    assert "GONE-1" in svc._unrecoverable
    before = len(calls)
    await svc.check_settlements()
    assert len(calls) == before
