"""Direct unit tests for parsing + ranking helpers."""

from __future__ import annotations

from datetime import UTC, datetime

from optionsr_service_scanner_optionsr.scanners._helpers import (
    now_utc,
    rank_rows,
    to_float,
    to_int,
)


def test_now_utc_is_timezone_aware() -> None:
    ts = now_utc()
    assert ts.tzinfo is not None


def test_to_float_handles_none_and_strings() -> None:
    assert to_float(None) == 0.0
    assert to_float("") == 0.0
    assert to_float("1.5") == 1.5
    assert to_float("not-a-number", default=-1.0) == -1.0
    assert to_float(2) == 2.0


def test_to_int_handles_none_and_strings() -> None:
    assert to_int(None) == 0
    assert to_int("") == 0
    assert to_int("3") == 3
    assert to_int("3.7") == 3
    assert to_int("oops", default=-1) == -1


def test_rank_rows_clips_at_50_by_default() -> None:
    raw = [(f"T{i:03d}", float(i), {}, {}) for i in range(60)]
    out = rank_rows(raw, descending=True)
    assert len(out) == 50
    # Highest scores first; ranks are 1-based and contiguous.
    assert out[0].rank == 1
    assert out[0].score == 59.0
    assert out[-1].rank == 50


def test_rank_rows_breaks_ties_alphabetically() -> None:
    raw = [
        ("ZZZ", 1.0, {}, {}),
        ("AAA", 1.0, {}, {}),
        ("MMM", 1.0, {}, {}),
    ]
    out = rank_rows(raw, descending=True)
    assert [r.ticker for r in out] == ["AAA", "MMM", "ZZZ"]


def test_rank_rows_ascending() -> None:
    raw = [("A", 5.0, {}, {}), ("B", 1.0, {}, {})]
    out = rank_rows(raw, descending=False)
    assert out[0].ticker == "B"


def test_rank_rows_preserves_breakdown_and_links() -> None:
    raw = [("SPY", 1.0, {"k": 1.0}, {"panel": "/p"})]
    out = rank_rows(raw, as_of_ts=datetime(2026, 1, 1, tzinfo=UTC))
    assert out[0].score_breakdown == {"k": 1.0}
    assert out[0].links == {"panel": "/p"}
    assert out[0].as_of_ts == datetime(2026, 1, 1, tzinfo=UTC)
