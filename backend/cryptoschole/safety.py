"""Safety primitives. Everything that could ever touch real money funnels through here.

Two rules, enforced in code and proven in tests:

1. Kraken: only paper commands and public market data are reachable, and the
   process refuses to start when any Kraken credential is in the environment.
2. Kalshi: only GET requests may reach production hosts. Anything that mutates
   state may only go to the demo exchange.
"""

from __future__ import annotations

from collections.abc import Mapping


class LiveTradingForbidden(RuntimeError):
    """Raised when code attempts anything that could place a real-money order."""


class SafetyViolation(RuntimeError):
    """Raised when a venue response does not look like paper/demo trading."""


class KillSwitchEngaged(RuntimeError):
    """Raised when an order is attempted while the kill switch is latched."""


#: Explicit credential variables documented by kraken-cli.
KRAKEN_CREDENTIAL_VARS = (
    "KRAKEN_API_KEY",
    "KRAKEN_API_SECRET",
    "KRAKEN_FUTURES_API_KEY",
    "KRAKEN_FUTURES_API_SECRET",
)

_SECRET_WORDS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "OTP")


def find_kraken_credentials(env: Mapping[str, str]) -> list[str]:
    """Return the names of Kraken credential variables that are set (non-empty)."""
    found = []
    for name, value in env.items():
        if not value:
            continue
        upper = name.upper()
        if upper in KRAKEN_CREDENTIAL_VARS:
            found.append(name)
        elif upper.startswith("KRAKEN_") and any(word in upper for word in _SECRET_WORDS):
            found.append(name)
    return sorted(found)


def assert_no_kraken_credentials(env: Mapping[str, str]) -> None:
    """Refuse to run when a Kraken credential is present.

    CryptoSchole only ever uses Kraken's paper engine, which needs no account.
    A credential in the environment can only make a mistake more expensive.
    """
    found = find_kraken_credentials(env)
    if found:
        raise LiveTradingForbidden(
            "Kraken credentials are present in the environment ("
            + ", ".join(found)
            + "). CryptoSchole is paper-only and refuses to start with them set. "
            "Remove them from .env / your shell and launch again."
        )


def scrub_env(env: Mapping[str, str]) -> dict[str, str]:
    """Environment for a kraken-cli child process: no Kraken variables survive.

    ``KRAKEN_WORKSPACE`` is re-added explicitly by the wrapper when (and only
    when) a paper-workspace command needs it.
    """
    return {k: v for k, v in env.items() if not k.upper().startswith("KRAKEN_")}
