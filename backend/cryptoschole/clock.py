"""Time helpers. UTC everywhere internally; America/New_York only for display."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
SECONDS_PER_YEAR = 365.0 * 24 * 3600


def now() -> float:
    """Unix time in seconds (float). Single seam so tests can monkeypatch it."""
    return time.time()


def utcnow() -> datetime:
    return datetime.fromtimestamp(now(), tz=UTC)


def to_ts(value: str | datetime | float | int | None) -> float | None:
    """Parse an ISO-8601 string / datetime / number into Unix seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Python accepts at most 6 fractional digits; some venues send 9.
    if "." in text:
        head, _, tail = text.partition(".")
        digits = ""
        rest = ""
        for i, ch in enumerate(tail):
            if ch.isdigit():
                digits += ch
            else:
                rest = tail[i:]
                break
        text = f"{head}.{digits[:6]}{rest}"
    parsed = datetime.fromisoformat(text)
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=UTC).isoformat().replace("+00:00", "Z")


def ny_label(ts: float) -> str:
    """Human label in New York time, e.g. 'Nov 28, 8:00 AM ET'."""
    d = datetime.fromtimestamp(ts, tz=NY)
    hour = d.hour % 12 or 12
    return f"{d.strftime('%b')} {d.day}, {hour}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'} ET"


def years(seconds: float) -> float:
    return seconds / SECONDS_PER_YEAR
