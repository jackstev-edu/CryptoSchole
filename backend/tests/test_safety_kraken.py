"""Proof that no Kraken live-money path is reachable through the CLI wrapper."""

from __future__ import annotations

import pytest

from cryptoschole.clients.kraken_cli import KrakenCLI, KrakenCLIError, parse_output, validate_argv
from cryptoschole.safety import (
    LiveTradingForbidden,
    SafetyViolation,
    assert_no_kraken_credentials,
    find_kraken_credentials,
    scrub_env,
)

FORBIDDEN = [
    ["order", "buy", "BTCUSD", "0.01"],
    ["order", "sell", "BTCUSD", "0.01", "--type", "market"],
    ["order", "cancel", "OQABCD"],
    ["futures", "order", "buy", "PF_XBTUSD", "1"],
    ["futures", "order", "sell", "PF_XBTUSD", "1"],
    ["futures", "set-leverage", "PF_XBTUSD", "5"],
    ["futures", "accounts"],
    ["futures", "cancel-all"],
    ["workspace", "promote", "cryptoschole"],
    ["workspace", "create", "x", "--capital", "100", "--mode", "live"],
    ["workspace", "create", "x", "--capital", "100", "--mode=live"],
    ["workspace", "create", "x", "--capital", "100"],
    ["workspace", "create", "x", "--mode", "paper", "--mode", "live"],
    ["workspace", "delete", "x"],
    ["withdraw", "BTC", "addr", "1"],
    ["withdrawal", "status"],
    ["deposit", "methods", "BTC"],
    ["earn", "allocate", "x", "1"],
    ["subaccount", "create", "a", "b"],
    ["subaccounts"],
    ["auth", "login"],
    ["balance"],
    ["open-orders"],
    ["trades-history"],
    ["cancel-all"],
    ["mcp"],
    ["ws", "add-order"],
    ["paper", "buy", "BTCUSD", "0.01", "--workspace", "prod"],
    ["paper", "buy", "BTCUSD", "0.01", "--api-key", "abc"],
    ["paper", "buy", "BTCUSD", "0.01", "--api-secret=abc"],
    ["paper", "promote"],
    ["paper", "init"],
    ["--mode", "live", "paper", "buy", "BTCUSD", "1"],
    [],
]

ALLOWED = [
    (["paper", "buy", "BTCUSD", "0.01"], ("paper", "buy")),
    (["paper", "sell", "BTCUSD", "0.004", "--type", "limit", "--price", "90000"], ("paper", "sell")),
    (["paper", "balance"], ("paper", "balance")),
    (["paper", "status"], ("paper", "status")),
    (["paper", "orders"], ("paper", "orders")),
    (["paper", "history"], ("paper", "history")),
    (["paper", "cancel", "PAPER-00003"], ("paper", "cancel")),
    (["paper", "cancel-all"], ("paper", "cancel-all")),
    (["futures", "paper", "init", "--balance", "10000"], ("futures", "paper", "init")),
    (["futures", "paper", "sell", "PF_XBTUSD", "0.01", "--leverage", "5", "--type", "market"], ("futures", "paper", "sell")),
    (["futures", "paper", "positions"], ("futures", "paper", "positions")),
    (["futures", "paper", "cancel-all"], ("futures", "paper", "cancel-all")),
    (["workspace", "create", "cryptoschole", "--capital", "10000", "--mode", "paper"], ("workspace", "create")),
    (["workspace", "status"], ("workspace", "status")),
    (["workspace", "reset", "--yes"], ("workspace", "reset")),
    (["ticker", "BTCUSD"], ("ticker",)),
    (["ohlc", "BTCUSD", "--interval", "1"], ("ohlc",)),
    (["futures", "instruments"], ("futures", "instruments")),
    (["futures", "ticker", "PF_XBTUSD"], ("futures", "ticker")),
    (["--version"], ("--version",)),
]


@pytest.mark.parametrize("argv", FORBIDDEN, ids=lambda a: " ".join(a) or "<empty>")
def test_forbidden_commands_raise(argv: list[str]) -> None:
    with pytest.raises(LiveTradingForbidden):
        validate_argv(argv)


@pytest.mark.parametrize(("argv", "path"), ALLOWED, ids=lambda a: " ".join(a) if isinstance(a, list) else "")
def test_allowed_commands(argv: list[str], path: tuple[str, ...]) -> None:
    assert validate_argv(argv) == path


class _Recorder(KrakenCLI):
    """KrakenCLI whose process spawn is replaced by a canned reply."""

    def __init__(self, reply: str = "{}", code: int = 0, **kwargs) -> None:
        super().__init__(**kwargs)
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.reply, self.code = reply, code

    async def _spawn(self, argv, env):  # type: ignore[override]
        self.calls.append((list(argv), env))
        return self.code, self.reply, ""


async def test_forbidden_command_never_spawns_a_process() -> None:
    cli = _Recorder()
    for argv in (["order", "buy", "BTCUSD", "1"], ["futures", "order", "buy", "PF_XBTUSD", "1"],
                 ["workspace", "promote", "x"], ["withdraw", "BTC", "a", "1"], ["deposit", "status"],
                 ["earn", "strategies"], ["subaccount", "transfer", "a", "b", "1"]):
        with pytest.raises(LiveTradingForbidden):
            await cli.run(*argv)
    assert cli.calls == []


async def test_child_env_is_scrubbed_and_workspace_scoped() -> None:
    env = {"PATH": "/bin", "KRAKEN_API_KEY": "k", "KRAKEN_API_SECRET": "s", "KRAKEN_FUTURES_API_KEY": "f",
           "KRAKEN_WORKSPACE": "prod-live", "HOME": "/root"}
    cli = _Recorder(reply='{"mode":"paper","action":"market_order_filled"}', base_env=env, workspace="cryptoschole")
    await cli.run("paper", "buy", "BTCUSD", "0.01")
    argv, child = cli.calls[0]
    assert argv == ["paper", "buy", "BTCUSD", "0.01", "-o", "json"]
    assert child["KRAKEN_WORKSPACE"] == "cryptoschole"  # ours, never the inherited one
    assert not any(k.startswith("KRAKEN_") and k != "KRAKEN_WORKSPACE" for k in child)

    cli.reply = '{"mode":"futures_paper","action":"order_placed"}'
    await cli.run("futures", "paper", "sell", "PF_XBTUSD", "0.01", "--type", "market")
    _, child = cli.calls[1]
    assert "KRAKEN_WORKSPACE" not in child  # futures paper state is global


async def test_mutation_without_paper_marker_is_a_safety_violation() -> None:
    cli = _Recorder(reply='{"action":"order_placed","txid":"OQABCD-1EFGH","mode":"live"}')
    with pytest.raises(SafetyViolation):
        await cli.run("paper", "buy", "BTCUSD", "0.01")
    cli.reply = '{"action":"order_placed"}'
    with pytest.raises(SafetyViolation):
        await cli.run("futures", "paper", "buy", "PF_XBTUSD", "0.01")


async def test_error_envelope_becomes_exception() -> None:
    cli = _Recorder(reply='{"error":"validation","message":"Insufficient USD balance."}', code=1)
    with pytest.raises(KrakenCLIError) as info:
        await cli.run("paper", "buy", "BTCUSD", "999")
    assert info.value.category == "validation" and not info.value.retryable


def test_parse_output_takes_last_json_line() -> None:
    noisy = '{"level":"WARN","fields":{"message":"no active session"}}\n{"action":"market_order_filled","mode":"paper"}\n'
    assert parse_output(noisy)["action"] == "market_order_filled"


def test_credentials_in_environment_refuse_startup() -> None:
    for name in ("KRAKEN_API_KEY", "KRAKEN_API_SECRET", "KRAKEN_FUTURES_API_KEY", "KRAKEN_FUTURES_API_SECRET",
                 "KRAKEN_OAUTH_TOKEN"):
        with pytest.raises(LiveTradingForbidden):
            assert_no_kraken_credentials({name: "x"})
    assert_no_kraken_credentials({"KRAKEN_API_KEY": "", "KRAKEN_WORKSPACE": "cryptoschole", "PATH": "/bin"})
    assert find_kraken_credentials({"kraken_api_key": "x"}) == ["kraken_api_key"]
    assert scrub_env({"KRAKEN_API_KEY": "x", "PATH": "/bin"}) == {"PATH": "/bin"}
