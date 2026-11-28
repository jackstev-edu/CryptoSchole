"""Shadow fills against the real book shape, pessimistic maker fills, and exact portfolio accounting."""

from __future__ import annotations

from decimal import Decimal as Dec

from cryptoschole import clock
from cryptoschole.engine.strategies.base import KALSHI, OrderIntent
from cryptoschole.execution.orderbook import OrderBook


def intent(symbol: str, qty: str, *, side: str = "yes", action: str = "buy", limit: str | None = None, **kw) -> OrderIntent:
    return OrderIntent(strategy_id="s1", venue=KALSHI, symbol=symbol, action=action, side=side, qty=Dec(qty), order_type="limit",
                       limit_price=None if limit is None else Dec(limit), **kw)


async def test_taker_buy_fills_at_the_ask_and_pays_the_rounded_fee(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    result = await world.adapter.execute(intent(market.ticker, "12", limit="0.41", edge=0.043, p_model=0.47), decision_id=7)
    assert result.status == "filled"
    (fill,) = result.fills
    assert (fill.qty, fill.price, fill.fee, fill.liquidity, fill.mode, fill.decision_id) == (Dec("12"), Dec("0.41"), Dec("0.21"), "taker", "shadow", 7)
    assert market.book.best_ask_size("yes") == Dec("488.00")  # the liquidity we took is gone

    (pos,) = world.portfolio.positions()
    assert (pos.qty, pos.cost, pos.fees, pos.avg_price) == (Dec("12"), Dec("4.92"), Dec("0.21"), Dec("0.41"))
    assert pos.entry_edge == 0.043 and pos.entry_p_model == 0.47 and pos.series_ticker == "KXBTCD"
    assert world.portfolio.cash() == Dec("1000") - Dec("4.92") - Dec("0.21")
    assert world.portfolio.exposure() == Dec("4.92") and world.portfolio.open_tickers() == {market.ticker}


async def test_taker_walks_several_levels_and_respects_the_limit(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    market.book = OrderBook.from_api({"yes_dollars": [["0.40", "50"]], "no_dollars": [["0.59", "10"], ["0.58", "20"]]})
    capped = await world.adapter.execute(intent(market.ticker, "25", limit="0.41"))
    assert capped.status == "partial" and capped.filled == Dec("10")  # only the 41¢ level is within the limit

    market.book = OrderBook.from_api({"yes_dollars": [["0.40", "50"]], "no_dollars": [["0.59", "10"], ["0.58", "20"]]})
    full = await world.adapter.execute(intent(market.ticker, "25", limit="0.42"))
    (fill,) = full.fills
    assert full.status == "filled" and fill.qty == Dec("25")
    assert fill.price == Dec("0.416")  # (10×0.41 + 15×0.42) / 25
    assert fill.fee == Dec("0.43")  # 0.07 × (10×0.41×0.59 + 15×0.42×0.58) = 0.42511 → rounded up once
    assert [(Dec(p), Dec(q)) for p, q in fill.raw["levels"]] == [(Dec("0.41"), Dec("10")), (Dec("0.42"), Dec("15"))]
    assert market.book.asks("yes") == [(Dec("0.42"), Dec("5"))]

    nothing = await world.adapter.execute(intent(market.ticker, "5", limit="0.30"))
    assert nothing.status == "unfilled" and nothing.fills == []


async def test_buying_no_takes_the_yes_bids(world) -> None:
    market = world.add_market(58999.99, "0.6000", "0.6100")
    result = await world.adapter.execute(intent(market.ticker, "10", side="no", limit="0.40"))
    (fill,) = result.fills
    assert fill.side == "no" and fill.price == Dec("0.40")  # NO ask = 1 − YES bid
    assert fill.fee == Dec("0.17")  # 0.07 × 10 × 0.4 × 0.6 = 0.168 → 17¢


async def test_no_fill_without_a_fresh_book_or_open_market(world, fake_clock) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    fake_clock.advance(20)  # book is now older than max_book_age
    stale = await world.adapter.execute(intent(market.ticker, "5", limit="0.41"))
    assert stale.status == "unfilled" and "fresh order book" in stale.message
    market.book = None
    assert (await world.adapter.execute(intent(market.ticker, "5", limit="0.41"))).status == "unfilled"
    assert (await world.adapter.execute(intent("NOPE", "5"))).status == "rejected"
    assert (await world.adapter.execute(intent(market.ticker, "0.001"))).status == "rejected"
    fake_clock.advance(3600)
    assert (await world.adapter.execute(intent(market.ticker, "5"))).message == "market is closed"
    assert world.portfolio.positions() == []


async def test_sell_realizes_pnl_and_settlement_pays_one_dollar(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    await world.adapter.execute(intent(market.ticker, "12", limit="0.41"))
    sold = await world.adapter.execute(intent(market.ticker, "5", action="sell", reduce_only=True))
    (fill,) = sold.fills
    assert fill.action == "sell" and fill.price == Dec("0.40") and fill.fee == Dec("0.09")  # 0.07×5×0.4×0.6 = 0.084 → 9¢
    (pos,) = world.portfolio.positions()
    assert pos.qty == Dec("7") and pos.cost == Dec("2.87")
    # realized so far: −0.21 entry fee, then 5×(0.40 − 0.41) − 0.09
    assert pos.realized_pnl == Dec("-0.21") + Dec("-0.05") - Dec("0.09")
    too_many = await world.adapter.execute(intent(market.ticker, "50", action="sell"))
    assert too_many.filled == Dec("7")  # can never sell more than is held
    assert world.portfolio.positions() == []

    market2 = world.add_market(59099.99, "0.2000", "0.2100")
    await world.adapter.execute(intent(market2.ticker, "10", limit="0.21"))
    await world.adapter.execute(intent(market2.ticker, "10", side="no", limit="0.80"))
    cash_before = world.portfolio.cash()
    settled = world.portfolio.settle(market2.ticker, "yes")
    by_side = {p.side: p for p in settled}
    assert by_side["yes"].payout == Dec("10") and by_side["no"].payout == Dec("0")
    assert by_side["yes"].realized_pnl == Dec("10") - Dec("2.10") - by_side["yes"].fees
    assert by_side["no"].realized_pnl == -Dec("8.00") - by_side["no"].fees
    assert by_side["yes"].status == "settled" and by_side["yes"].meta["won"] is True and by_side["no"].meta["won"] is False
    assert world.portfolio.cash() == cash_before + Dec("10")  # the payout arrives; costs were already paid


async def test_summary_marks_open_positions_and_tracks_cash_exactly(world) -> None:
    market = world.add_market(58999.99, "0.4000", "0.4100")
    await world.adapter.execute(intent(market.ticker, "10", limit="0.41"))
    summary = world.portfolio.summary(lambda pos: Dec("0.45"))
    fee = 0.17  # ceil(0.07 × 10 × 0.41 × 0.59 = 0.16933)
    assert summary.cash == 1000 - 4.10 - fee
    assert summary.market_value == 4.50 and round(summary.unrealized, 9) == 0.40
    assert round(summary.equity, 6) == round(1000 - fee + 0.40, 6)
    assert round(summary.day_pnl, 6) == round(0.40, 6)  # unrealized only: the fee lives on an open position
    unmarked = world.portfolio.summary(lambda pos: None)
    assert unmarked.unrealized == 0.0  # no mark → carried at cost


# ----------------------------------------------------------------------------- maker orders


def trade(trade_id: str, yes: str, count: str, ts: float) -> dict:
    return {"trade_id": trade_id, "ticker": "x", "yes_price_dollars": yes, "no_price_dollars": str(Dec(1) - Dec(yes)), "count_fp": count,
            "created_time": clock.iso(ts), "taker_side": "no", "is_block_trade": False}


async def test_maker_order_rests_and_fills_only_when_a_trade_prints_through(world, fake_clock) -> None:
    market = world.add_market(58999.99, "0.3900", "0.4100")
    placed = await world.adapter.execute(intent(market.ticker, "20", limit="0.40", post_only=True, ttl_seconds=600, edge=0.05, p_model=0.47), 3)
    assert placed.status == "placed" and placed.fills == [] and world.portfolio.positions() == []
    assert world.adapter.resting_tickers() == {market.ticker}
    t0 = fake_clock()

    # a trade AT our price does not fill us: we are assumed to be last in the queue
    world.trades[:] = [trade("a", "0.4000", "500", t0 + 5), trade("old", "0.3000", "500", t0 - 60)]
    fake_clock.advance(10)
    assert await world.adapter.poll_resting() == []

    # a trade THROUGH our price (YES sold at 39¢ < our 40¢ bid) fills, up to the size that printed
    world.trades.append(trade("b", "0.3900", "5", t0 + 12))
    fake_clock.advance(5)
    (fill,) = await world.adapter.poll_resting()
    assert (fill.qty, fill.price, fill.liquidity, fill.fee) == (Dec("5"), Dec("0.40"), "maker", Dec("0"))  # plain quadratic series: makers pay nothing
    assert await world.adapter.poll_resting() == []  # the same print is never used twice

    world.trades.append(trade("c", "0.3500", "100", t0 + 20))
    fake_clock.advance(10)
    (fill2,) = await world.adapter.poll_resting()
    assert fill2.qty == Dec("15") and fill2.price == Dec("0.40")  # filled at OUR limit, not the better print
    (pos,) = world.portfolio.positions()
    assert pos.qty == Dec("20") and pos.avg_price == Dec("0.40") and pos.entry_edge == 0.05
    assert world.adapter.resting() == []


async def test_maker_order_rules(world, fake_clock) -> None:
    market = world.add_market(58999.99, "0.3900", "0.4100")
    crossing = await world.adapter.execute(intent(market.ticker, "5", limit="0.41", post_only=True))
    assert crossing.status == "rejected" and "cross" in crossing.message
    assert (await world.adapter.execute(intent(market.ticker, "5", post_only=True))).status == "rejected"  # needs a limit
    assert (await world.adapter.execute(intent(market.ticker, "5", limit="0.405", post_only=True))).message == "resting 5.00 @ $0.400"  # snapped down to the tick

    await world.adapter.execute(intent(market.ticker, "5", limit="0.39", post_only=True, ttl_seconds=30))
    fake_clock.advance(31)
    await world.adapter.poll_resting()
    assert [o.price for o in world.adapter.resting()] == [Dec("0.40")]  # the 30 s order expired unfilled
    assert await world.adapter.cancel_all() == 1 and world.adapter.resting() == []
