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


def is_cross_site(headers: Mapping[str, str]) -> bool:
    """True when a browser says this request was started by a DIFFERENT site.

    ``Sec-Fetch-Site`` is set by every current browser and cannot be forged by page
    scripts. Older browsers are covered by comparing ``Origin`` with the host we were
    reached on (directly or through a forwarding proxy such as Codespaces). Requests
    with neither header (curl, scripts) are not browser cross-site requests.
    """
    site = (headers.get("sec-fetch-site") or "").lower()
    if site:
        return site not in ("same-origin", "none")
    origin = headers.get("origin")
    if not origin or origin == "null":
        return origin == "null"
    origin_host = origin.split("://", 1)[-1].split("/", 1)[0].lower()
    hosts = {h.strip().lower() for h in (headers.get("host", ""), headers.get("x-forwarded-host", "")) if h.strip()}
    return origin_host not in hosts
