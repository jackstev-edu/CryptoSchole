"""Kraken paper adapter against recorded kraken-cli 0.5.1 output, the simulator, and the account mirror."""

from __future__ import annotations

import json
from decimal import Decimal as Dec

import pytest
from sqlmodel import select

from cryptoschole.clients.kraken_cli import KrakenCLI
from cryptoschole.db import Fill
from cryptoschole.execution.kraken_paper import KrakenPaper, fmt_qty
from cryptoschole.execution.sim_kraken import SimKraken
from cryptoschole.safety import LiveTradingForbidden, SafetyViolation
from cryptoschole.services.kraken_account import KrakenAccount

# Replies captured from the real kraken-cli 0.5.1 paper engine (28 Nov 2026).
RECORDED = {
    "--version": "kraken 0.5.1",
    "workspace create": {"workspace_version": "1.0", "cli_version": "0.5.1", "name": "cryptoschole", "capital": "10000", "currency": "USD", "mode": "paper", "fee_rate": "0.0026"},
    "workspace status": {"starting_balance": 10000.0, "current_value": 10000.0, "unrealized_pnl": 0.0, "fee_rate": 0.0026, "total_trades": 0, "open_orders": 0, "mode": "paper", "workspace": "cryptoschole"},
    "paper buy": {"action": "market_order_filled", "trade_id": "PAPER-00002", "order_id": "PAPER-00001", "side": "buy", "pair": "BTCUSD", "volume": 0.01, "price": 59165.0, "fee": 1.53829, "cost": 591.65, "mode": "paper", "session": "none", "workspace": "cryptoschole"},
    "paper sell": {"action": "limit_order_placed", "order_id": "PAPER-00003", "side": "sell", "pair": "BTCUSD", "volume": 0.004, "price": 90000.0, "mode": "paper", "session": "none", "workspace": "cryptoschole"},
    "paper status": {"starting_balance": 10000.0, "current_value": 9998.46071, "unrealized_pnl": -1.53929, "fee_rate": 0.0026, "total_trades": 1, "open_orders": 1, "mode": "paper", "workspace": "cryptoschole"},
    "paper balance": {"workspace": "cryptoschole", "mode": "paper", "balances": {"BTC": {"total": "0.01", "reserved": "0.004", "available": "0.006"}, "USD": {"total": "9406.81171000000", "reserved": "0", "available": "9406.81171000000"}}},
    "paper orders": {"open_orders": [{"id": "PAPER-00003", "pair": "BTCUSD", "side": "sell", "type": "limit", "volume": 0.004, "price": 90000.0}], "count": 1, "mode": "paper"},
    "paper history": {"trades": [{"id": "PAPER-00002", "order_id": "PAPER-00001", "status": "filled", "pair": "BTCUSD", "side": "buy", "volume": 0.01, "price": 59165.0, "fee": 1.53829, "cost": 591.65}], "filled_count": 1, "mode": "paper"},
    "paper cancel-all": {"action": "all_orders_cancelled", "cancelled_count": 1, "mode": "paper"},
    "futures paper init": {"action": "initialized", "starting_collateral": 10000.0, "currency": "USD", "fee_rate": 0.0005, "mode": "futures_paper"},
    "futures paper sell": {"action": "order_placed", "order_id": "FP-00001", "symbol": "PF_XBTUSD", "side": "short", "status": "filled", "fills": [{"fill_id": "FP-00002", "side": "short", "size": 0.01, "price": 59174.0, "fee": 0.29587, "realized_pnl": None}], "message": None, "mode": "futures_paper"},
    "futures paper positions": {"positions": [{"symbol": "PF_XBTUSD", "side": "short", "size": 0.01, "entry_price": 59174.0, "mark_price": 59173.86, "liquidation_price": 69825.32, "unrealized_pnl": 0.0014, "leverage": 5.0}], "count": 1, "mode": "futures_paper"},
    "futures paper status": {"starting_collateral": 10000.0, "collateral": 9999.70413, "equity": 9999.797, "unrealized_pnl": 0.093, "pnl": -0.2026, "total_fills": 1, "open_orders": 0, "positions": 1, "mode": "futures_paper"},
    "futures paper cancel-all": {"action": "all_orders_cancelled", "cancelled_count": 0, "mode": "futures_paper"},
    "workspace reset": {"workspace": "cryptoschole", "mode": "paper", "capital": "10000"},
    "futures paper reset": {"action": "reset", "starting_collateral": 10000.0, "mode": "futures_paper"},
    "futures instruments": {"result": "success", "instruments": [
        {"symbol": "PF_XBTUSD", "tickSize": 1, "contractSize": 1, "contractValueTradePrecision": 4},
        {"symbol": "PF_ETHUSD", "tickSize": 0.1, "contractSize": 1, "contractValueTradePrecision": 3}]},
}


class RecordedCLI(KrakenCLI):
    """KrakenCLI that answers from RECORDED instead of spawning a process. The allowlist still runs."""

    def __init__(self, overrides: dict | None = None) -> None:
        super().__init__("kraken", workspace="cryptoschole")
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str]] = []
        self.overrides = overrides or {}

    async def _spawn(self, argv, env):  # type: ignore[override]
        self.calls.append(list(argv))
        self.envs.append(env)
        words = [a for a in argv if not a.startswith("-") and a != "json"]
        for n in (3, 2, 1):
            key = " ".join(words[:n]) if argv != ["--version"] else "--version"
            source = self.overrides if key in self.overrides else RECORDED
            if key in source:
                reply = source[key]
                if isinstance(reply, tuple):
                    return reply[0], json.dumps(reply[1]), ""
                return 0, reply if isinstance(reply, str) else json.dumps(reply), ""
        return 1, json.dumps({"error": "validation", "message": f"unrecorded: {' '.join(argv)}"}), ""


async def test_setup_creates_and_verifies_the_paper_accounts() -> None:
    cli = RecordedCLI()
    venue = KrakenPaper(cli, spot_capital=10000, futures_balance=10000)
    await venue.ensure_ready()
    assert venue.ready and venue.version == "kraken 0.5.1"
    assert ["workspace", "create", "cryptoschole", "--capital", "10000", "--mode", "paper", "-o", "json"] in cli.calls
    assert ["futures", "paper", "init", "--balance", "10000", "-o", "json"] in cli.calls

    # already-created accounts are fine (this is every launch after the first)
    again = RecordedCLI({
        "workspace create": (1, {"error": "validation", "message": "Validation error: Workspace 'cryptoschole' already exists."}),
        "futures paper init": (1, {"error": "validation", "message": "Validation error: Futures paper account already initialized. Use 'kraken futures paper reset' to start over."}),
    })
    venue2 = KrakenPaper(again)
    await venue2.ensure_ready()
    assert venue2.ready


async def test_setup_refuses_a_workspace_that_is_not_paper() -> None:
    live = RecordedCLI({"workspace status": {**RECORDED["workspace status"], "mode": "live"}})
    with pytest.raises(SafetyViolation):
        await KrakenPaper(live).ensure_ready()
    not_paper_futures = RecordedCLI({"futures paper status": {"equity": 1.0, "mode": "live"}})
    with pytest.raises(SafetyViolation):
        await KrakenPaper(not_paper_futures).ensure_ready()


async def test_spot_orders_parse_recorded_replies() -> None:
    cli = RecordedCLI()
    venue = KrakenPaper(cli)
    filled = await venue.spot_order("BTCUSD", "buy", 0.01)
    assert cli.calls[-1] == ["paper", "buy", "BTCUSD", "0.01", "-o", "json"]
    assert cli.envs[-1]["KRAKEN_WORKSPACE"] == "cryptoschole"
    (fill,) = filled.fills
    assert filled.status == "filled" and (fill.venue, fill.symbol, fill.action, fill.qty, fill.price, fill.fee) == ("kraken_spot", "BTCUSD", "buy", 0.01, 59165.0, 1.53829)
    assert fill.order_id == "PAPER-00001" and fill.trade_id == "PAPER-00002"

    resting = await venue.spot_order("BTCUSD", "sell", 0.004, "limit", 90000.0)
    assert cli.calls[-1] == ["paper", "sell", "BTCUSD", "0.004", "--type", "limit", "--price", "90000", "-o", "json"]
    assert resting.status == "placed" and resting.fills == [] and resting.order_id == "PAPER-00003"

    assert (await venue.spot_balances())["BTC"] == {"total": 0.01, "reserved": 0.004, "available": 0.006}
    assert (await venue.spot_status())["current_value"] == 9998.46071
    assert (await venue.spot_orders())[0]["id"] == "PAPER-00003" and (await venue.spot_history())[0]["id"] == "PAPER-00002"
    assert await venue.spot_cancel_all() == 1

    broke = KrakenPaper(RecordedCLI({"paper buy": (1, {"error": "validation", "message": "Validation error: Insufficient USD balance. Available: 9406.81, Required: 59259510.17"})}))
    refused = await broke.spot_order("BTCUSD", "buy", 999)
    assert refused.status == "rejected" and "Insufficient USD balance" in refused.message
    flaky = KrakenPaper(RecordedCLI({"paper buy": (1, {"error": "network", "message": "connection reset"})}))
    assert (await flaky.spot_order("BTCUSD", "buy", 0.01)).status == "error"
    assert (await venue.spot_order("BTCUSD", "short", 1)).status == "rejected"
    assert (await venue.spot_order("BTCUSD", "buy", 1, "limit")).status == "rejected"


async def test_futures_orders_positions_and_instruments() -> None:
    cli = RecordedCLI()
    venue = KrakenPaper(cli, leverage=5)
    result = await venue.futures_order("PF_XBTUSD", "sell", 0.01)
    assert cli.calls[-1] == ["futures", "paper", "sell", "PF_XBTUSD", "0.01", "--leverage", "5", "--type", "market", "-o", "json"]
    assert "KRAKEN_WORKSPACE" not in cli.envs[-1]  # futures paper state is global
    (fill,) = result.fills
    assert result.status == "filled" and (fill.venue, fill.action, fill.qty, fill.price, fill.fee, fill.trade_id) == ("kraken_futures", "sell", 0.01, 59174.0, 0.29587, "FP-00002")
    (pos,) = await venue.futures_positions()
    assert pos["side"] == "short" and pos["size"] == 0.01
    assert (await venue.futures_status())["equity"] == 9999.797 and await venue.futures_cancel_all() == 0
    # minimum order size comes from the instrument's trade precision, not a hardcoded guess
    assert await venue.instruments() == {"PF_XBTUSD": {"tick": 1.0, "min_size": 0.0001, "contract_size": 1.0},
                                         "PF_ETHUSD": {"tick": 0.1, "min_size": 0.001, "contract_size": 1.0}}


async def test_a_reply_without_the_paper_marker_is_refused() -> None:
    venue = KrakenPaper(RecordedCLI({"paper buy": {**RECORDED["paper buy"], "mode": "live"}}))
    with pytest.raises(SafetyViolation):
        await venue.spot_order("BTCUSD", "buy", 0.01)
    venue = KrakenPaper(RecordedCLI({"futures paper sell": {k: v for k, v in RECORDED["futures paper sell"].items() if k != "mode"}}))
    with pytest.raises(SafetyViolation):
        await venue.futures_order("PF_XBTUSD", "sell", 0.01)


async def test_the_adapter_can_only_ever_send_allowlisted_commands() -> None:
    cli = RecordedCLI()
    venue = KrakenPaper(cli)
    await venue.ensure_ready()
    await venue.spot_order("BTCUSD", "buy", 0.01)
    await venue.futures_order("PF_XBTUSD", "sell", 0.01)
    await venue.reset_spot()
    await venue.reset_futures()
    heads = {" ".join(c[:3]) if c[0] == "futures" else " ".join(c[:2]) for c in cli.calls if c != ["--version"]}
    assert heads <= {"workspace create", "workspace status", "workspace reset", "paper buy", "futures paper init", "futures paper status",
                     "futures paper sell", "futures paper reset"}
    with pytest.raises(LiveTradingForbidden):
        await cli.run("order", "buy", "BTCUSD", "0.01")
    assert fmt_qty(0.00001234) == "0.00001234" and fmt_qty(5.0, 1) == "5" and fmt_qty(1e-9) == "0"


# ----------------------------------------------------------------------------- simulator


async def test_simulator_spot_and_futures_accounting() -> None:
    price = {"BTC": 60000.0, "ETH": 2000.0}
    sim = SimKraken(price.get, spot_capital=10000, futures_balance=10000)
    await sim.ensure_ready()
    buy = await sim.spot_order("BTCUSD", "buy", 0.05)
    assert buy.fills[0].fee == pytest.approx(0.05 * 60000 * 0.0026)
    assert (await sim.spot_balances())["USD"]["total"] == pytest.approx(10000 - 3000 - 7.8)
    price["BTC"] = 61000.0
    assert (await sim.spot_status())["current_value"] == pytest.approx(10000 - 7.8 + 50)
    assert (await sim.spot_order("BTCUSD", "buy", 5)).status == "rejected"  # cannot afford
    assert (await sim.spot_order("BTCUSD", "sell", 1)).status == "rejected"  # cannot sell what it does not hold
    assert (await sim.spot_order("DOGEUSD", "buy", 1)).status == "rejected"

    limit = await sim.spot_order("BTCUSD", "sell", 0.05, "limit", 62000.0)
    assert limit.status == "placed" and len(await sim.spot_orders()) == 1
    price["BTC"] = 62500.0
    assert (await sim.spot_status())["open_orders"] == 0  # the poll filled it, at the limit price
    assert sim.spot_trades[-1]["price"] == 62000.0 and "BTC" not in await sim.spot_balances()

    short = await sim.futures_order("PF_XBTUSD", "sell", 0.1)
    assert short.fills[0].fee == pytest.approx(0.1 * 62500 * 0.0005)
    price["BTC"] = 61500.0
    status = await sim.futures_status()
    assert status["unrealized_pnl"] == pytest.approx(100.0) and status["equity"] == pytest.approx(10000 - 3.125 + 100)
    cover = await sim.futures_order("PF_XBTUSD", "buy", 0.1, reduce_only=True)
    assert cover.fills[0].realized_pnl == pytest.approx(100.0) and await sim.futures_positions() == []
    assert (await sim.futures_order("PF_XBTUSD", "buy", 0.1, reduce_only=True)).status == "rejected"
    flip = await sim.futures_order("PF_XBTUSD", "buy", 0.02)
    await sim.futures_order("PF_XBTUSD", "sell", 0.05)  # through zero: long 0.02 → short 0.03
    (pos,) = await sim.futures_positions()
    assert flip.status == "filled" and pos["side"] == "short" and pos["size"] == pytest.approx(0.03) and pos["entry_price"] == 61500.0
    await sim.reset_futures()
    await sim.reset_spot()
    assert (await sim.futures_status())["equity"] == 10000 and (await sim.spot_status())["current_value"] == 10000


async def test_account_mirror_ledgers_fills_including_resting_limits(config, bus, db) -> None:
    price = {"BTC": 60000.0}
    sim = SimKraken(price.get)
    account = KrakenAccount(config, bus, sim, db)
    await sim.ensure_ready()
    account.instruments = await sim.instruments()
    await account.refresh_spot()
    await account.refresh_futures()
    assert account.spot_equity() == 10000 and account.futures_position("PF_XBTUSD") == 0.0 and account.min_size("PF_ETHUSD") == 0.001

    await account.spot_order("BTCUSD", "buy", 0.02, strategy_id="rep", decision_id=5)
    await account.spot_order("BTCUSD", "sell", 0.02, strategy_id="rep", order_type="limit", price=61000.0)
    assert account.spot_balance("BTC") == pytest.approx(0.02) and len(account.open_orders) == 1
    price["BTC"] = 61500.0
    await account.refresh_spot()  # the poll is what fills the resting limit
    assert account.spot_balance("BTC") == 0.0 and account.open_orders == []

    await account.futures_order("PF_XBTUSD", "sell", 0.03, strategy_id="hedge")
    assert account.futures_position("PF_XBTUSD") == pytest.approx(-0.03)
    with db.session() as s:
        fills = list(s.exec(select(Fill).order_by(Fill.id)).all())
    assert [(f.venue, f.action, f.strategy_id, f.liquidity, f.mode) for f in fills] == [
        ("kraken_spot", "buy", "rep", "taker", "sim"), ("kraken_spot", "sell", "", "maker", "sim"), ("kraken_futures", "sell", "hedge", "taker", "sim")]
    assert fills[0].decision_id == 5 and fills[1].price == Dec("61000.0")

    status = account.status()
    assert status["engine"] == "simulator" and status["ready"] and status["futures"]["positions"][0]["side"] == "short"
    await account.spot_order("BTCUSD", "buy", 0.01, order_type="limit", price=1.0)
    assert await account.cancel_all() == 1
    await account.reset("all")
    assert account.positions == [] and account.spot_equity() == 10000
