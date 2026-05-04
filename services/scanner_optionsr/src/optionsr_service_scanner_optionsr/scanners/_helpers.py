"""Shared parsing + ranking helpers used by every scanner."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from optionsr_service_scanner_optionsr.schemas import ScanResult

MAX_ROWS = 50


def now_utc() -> datetime:
    """Server timestamp for response envelopes."""
    return datetime.now(tz=UTC)


def to_float(value: Any, default: float = 0.0) -> float:
    """Coerce raw values to ``float``; tolerant of strings and ``None``."""
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def to_int(value: Any, default: int = 0) -> int:
    """Coerce raw values to ``int``; tolerant of strings and ``None``."""
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def rank_rows(
    rows: list[tuple[str, float, dict[str, float], dict[str, str]]],
    *,
    descending: bool = True,
    limit: int = MAX_ROWS,
    as_of_ts: datetime | None = None,
) -> list[ScanResult]:
    """Sort, clip, and box ``(ticker, score, breakdown, links)`` tuples.

    Sorting is stable and uses the ticker as a secondary key so ties
    resolve deterministically (alphabetical). Limit defaults to the
    contract-mandated 50.
    """
    ts = as_of_ts or now_utc()
    sign = -1.0 if descending else 1.0
    sorted_rows = sorted(rows, key=lambda r: (sign * r[1], r[0]))
    out: list[ScanResult] = []
    for idx, (ticker, score, breakdown, links) in enumerate(sorted_rows[:limit], start=1):
        out.append(
            ScanResult(
                rank=idx,
                ticker=ticker,
                score=float(score),
                score_breakdown=breakdown,
                as_of_ts=ts,
                links=links,
            )
        )
    return out
