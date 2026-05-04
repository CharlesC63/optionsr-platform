"""Shared parsing helpers used by panel routers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def now_utc() -> datetime:
    """Server timestamp for response envelopes."""
    return datetime.now(tz=UTC)


def to_float(value: Any, default: float = 0.0) -> float:
    """Coerce raw UW values to ``float``; tolerant of strings and ``None``."""
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def to_int(value: Any, default: int = 0) -> int:
    """Coerce raw UW values to ``int``; tolerant of strings and ``None``."""
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def parse_dt(value: Any) -> datetime | None:
    """Parse a UW timestamp string into a timezone-aware ``datetime``."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value)
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None
