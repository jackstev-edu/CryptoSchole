"""The ONLY door to Kraken: a guarded wrapper around the official ``kraken`` CLI.

Every invocation is checked against an argv allowlist *before* a process is
spawned. The allowlist is deny-by-default: paper trading, paper workspaces and
public market data are reachable; nothing else is. The child process gets an
environment with every ``KRAKEN_*`` variable removed, so even a stray credential
could not be picked up.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import Mapping, Sequence
from typing import Any

import structlog

from ..safety import LiveTradingForbidden, SafetyViolation, scrub_env

log = structlog.get_logger(__name__)

# --- allowlist -----------------------------------------------------------------

SPOT_PAPER_SUBCOMMANDS = frozenset(
    {"balance", "buy", "sell", "orders", "cancel", "cancel-all", "history", "status"}
)
FUTURES_PAPER_SUBCOMMANDS = frozenset(
    {
        "init", "reset", "balance", "status", "buy", "sell", "orders", "order-status", "edit-order",
        "cancel", "cancel-all", "batch-order", "positions", "fills", "history", "leverage", "set-leverage",
    }
)  # fmt: skip
WORKSPACE_SUBCOMMANDS = frozenset({"create", "status", "reset"})
PUBLIC_COMMANDS = frozenset(
    {"ticker", "ohlc", "orderbook", "orderbook-grouped", "trades", "spreads", "pairs", "assets", "status", "server-time"}
)
FUTURES_PUBLIC_SUBCOMMANDS = frozenset(
    {"instruments", "tickers", "ticker", "orderbook", "history", "feeschedules", "instrument-status", "historical-funding-rates"}
)

#: Words that must never appear as a command token, whatever the position.
FORBIDDEN_TOKENS = frozenset(
    {
        "order", "promote", "withdraw", "withdrawal", "withdrawals", "deposit", "deposits", "earn",
        "subaccount", "subaccounts", "auth", "login", "logout", "transfer", "wallet", "stake", "unstake",
        "config", "mcp", "shell", "ws", "session", "accounts", "set-key", "keys",
    }
)  # fmt: skip

#: Flags that could select a live scope or inject credentials.
FORBIDDEN_FLAG_PREFIXES = ("--api-key", "--api-secret", "--otp", "--workspace", "--profile", "--config", "--key", "--secret")

#: Mutating commands whose JSON must carry a paper ``mode`` marker.
_MODE_REQUIRED = {
    ("paper", "buy"): "paper",
    ("paper", "sell"): "paper",
    ("paper", "cancel"): "paper",
    ("paper", "cancel-all"): "paper",
    ("futures", "paper", "buy"): "futures_paper",
    ("futures", "paper", "sell"): "futures_paper",
    ("futures", "paper", "cancel"): "futures_paper",
    ("futures", "paper", "cancel-all"): "futures_paper",
    ("futures", "paper", "init"): "futures_paper",
    ("futures", "paper", "edit-order"): "futures_paper",
}


class KrakenCLIError(RuntimeError):
    """The CLI ran and returned an error envelope (``{"error": category, "message": ...}``)."""

    def __init__(self, category: str, message: str, argv: Sequence[str] = ()) -> None:
        super().__init__(f"kraken-cli {category}: {message}")
        self.category = category
        self.message = message
        self.argv = tuple(argv)

    @property
    def retryable(self) -> bool:
        return self.category in {"network", "rate_limit", "timeout", "websocket"}


class KrakenCLIUnavailable(RuntimeError):
    """The ``kraken`` binary is not installed (expected on native Windows)."""


def _positionals(argv: Sequence[str]) -> list[str]:
    """Command tokens with flags (and the ``-o json`` pair) removed."""
    out: list[str] = []
    skip = False
    for token in argv:
        if skip:
            skip = False
            continue
        if token in ("-o", "--output"):
            skip = True
            continue
        if token.startswith("-"):
            continue
        out.append(token)
    return out


def validate_argv(argv: Sequence[str]) -> tuple[str, ...]:
    """Return the command path if ``argv`` is allowed; raise ``LiveTradingForbidden`` otherwise.

    ``argv`` excludes the binary name, e.g. ``["paper", "buy", "BTCUSD", "0.01"]``.
    """
    if not argv:
        raise LiveTradingForbidden("empty kraken command")
    if any(not isinstance(token, str) for token in argv):
        raise LiveTradingForbidden("kraken arguments must be strings")

    for token in argv:
        lowered = token.lower()
        if any(lowered == p or lowered.startswith(p + "=") for p in FORBIDDEN_FLAG_PREFIXES):
            raise LiveTradingForbidden(f"flag {token!r} is not allowed")
    for i, token in enumerate(argv):
        if token == "--mode" or token.startswith("--mode="):
            value = token.split("=", 1)[1] if "=" in token else (argv[i + 1] if i + 1 < len(argv) else "")
            if value != "paper":
                raise LiveTradingForbidden(f"--mode {value!r} is not allowed; only --mode paper exists here")

    if list(argv) == ["--version"]:
        return ("--version",)

    pos = _positionals(argv)
    if not pos:
        raise LiveTradingForbidden(f"kraken command not allowed: {' '.join(argv)}")
    head = pos[0]

    # The command path is at most the first three tokens; the rest are operands
    # (pairs, sizes, order ids). Forbidden words are checked on the path only so
    # an operand can never be mistaken for a command, and vice versa.
    def deny(reason: str) -> LiveTradingForbidden:
        return LiveTradingForbidden(f"kraken command not allowed ({reason}): {' '.join(argv)}")

    if head in FORBIDDEN_TOKENS:
        raise deny(f"'{head}' can reach a real account")

    if head == "paper":
        sub = pos[1] if len(pos) > 1 else ""
        if sub not in SPOT_PAPER_SUBCOMMANDS:
            raise deny(f"'paper {sub}' is not on the allowlist")
        return ("paper", sub)

    if head == "futures":
        sub = pos[1] if len(pos) > 1 else ""
        if sub == "paper":
            sub2 = pos[2] if len(pos) > 2 else ""
            if sub2 not in FUTURES_PAPER_SUBCOMMANDS:
                raise deny(f"'futures paper {sub2}' is not on the allowlist")
            return ("futures", "paper", sub2)
        if sub in FUTURES_PUBLIC_SUBCOMMANDS:
            return ("futures", sub)
        raise deny(f"'futures {sub}' is not paper trading or public market data")

    if head == "workspace":
        sub = pos[1] if len(pos) > 1 else ""
        if sub not in WORKSPACE_SUBCOMMANDS:
            raise deny(f"'workspace {sub}' is not on the allowlist")
        if sub == "create":
            modes = [argv[i + 1] for i, t in enumerate(argv[:-1]) if t == "--mode"]
            modes += [t.split("=", 1)[1] for t in argv if t.startswith("--mode=")]
            if modes != ["paper"]:
                raise deny("workspace create requires exactly '--mode paper'")
        return ("workspace", sub)

    if head in PUBLIC_COMMANDS:
        return (head,)

    raise deny(f"'{head}' is not on the allowlist")


def parse_output(stdout: str) -> Any:
    """Parse CLI stdout. The result is the last line that is valid JSON."""
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line or line[0] not in "{[":
            continue
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    raise KrakenCLIError("parse", f"no JSON in output: {text[:200]}")


class KrakenCLI:
    """Async wrapper. One instance is shared by every Kraken adapter."""

    def __init__(
        self,
        binary: str = "kraken",
        *,
        workspace: str = "cryptoschole",
        timeout: float = 30.0,
        base_env: Mapping[str, str] | None = None,
    ) -> None:
        self.binary = binary
        self.workspace = workspace
        self.timeout = timeout
        self._base_env = base_env
        # kraken-cli keeps state in files; serialize commands per scope.
        self._locks = {"spot": asyncio.Lock(), "futures": asyncio.Lock(), "public": asyncio.Semaphore(4)}

    def available(self) -> bool:
        return shutil.which(self.binary) is not None or os.path.isfile(self.binary)

    def child_env(self, *, use_workspace: bool) -> dict[str, str]:
        env = scrub_env(self._base_env if self._base_env is not None else os.environ)
        if use_workspace:
            env["KRAKEN_WORKSPACE"] = self.workspace
        return env

    @staticmethod
    def _scope(path: tuple[str, ...]) -> str:
        if path[0] in ("paper", "workspace"):
            return "spot"
        if path[:2] == ("futures", "paper"):
            return "futures"
        return "public"

    async def _spawn(self, argv: Sequence[str], env: dict[str, str]) -> tuple[int, str, str]:
        """Run the binary. Separated out so tests can replace it without spawning anything."""
        try:
            proc = await asyncio.create_subprocess_exec(
                self.binary,
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except (FileNotFoundError, PermissionError, NotImplementedError) as exc:
            raise KrakenCLIUnavailable(f"kraken-cli not available: {exc}") from exc
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=self.timeout)
        except TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise KrakenCLIError("timeout", f"no response within {self.timeout:.0f}s", argv) from exc
        return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    async def run(self, *args: str) -> Any:
        """Validate, run ``kraken <args> -o json`` and return parsed JSON.

        Raises ``LiveTradingForbidden`` before spawning anything if the command is
        not on the allowlist, ``KrakenCLIError`` for error envelopes, and
        ``SafetyViolation`` if a mutating command's response lacks its paper marker.
        """
        argv = [str(a) for a in args]
        path = validate_argv(argv)
        full = [*argv] if path == ("--version",) else [*argv, "-o", "json"]
        scope = self._scope(path)
        # Spot paper + workspace commands run inside the paper workspace.
        # Futures paper state is global, so KRAKEN_WORKSPACE must be unset there.
        env = self.child_env(use_workspace=scope == "spot")

        async with self._locks[scope]:
            code, stdout, stderr = await self._spawn(full, env)

        if path == ("--version",):
            return stdout.strip()
        try:
            data = parse_output(stdout)
        except KrakenCLIError:
            if code != 0:
                raise KrakenCLIError("io", (stderr or stdout).strip()[:300] or f"exit {code}", argv) from None
            raise
        if isinstance(data, dict) and "error" in data and isinstance(data.get("error"), str):
            raise KrakenCLIError(data["error"], str(data.get("message", "")), argv)
        if code != 0:
            raise KrakenCLIError("io", (stderr or "").strip()[:300] or f"exit {code}", argv)

        expected = _MODE_REQUIRED.get(path)
        if expected is not None:
            mode = data.get("mode") if isinstance(data, dict) else None
            if mode != expected:
                raise SafetyViolation(
                    f"kraken {' '.join(path)} answered with mode={mode!r}; expected {expected!r}. "
                    "Refusing to continue: this must only ever be paper trading."
                )
        return data
