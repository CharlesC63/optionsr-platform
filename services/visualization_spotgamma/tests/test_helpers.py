"""Tests for shared parsing helpers."""

from __future__ import annotations

from datetime import UTC, datetime

from optionsr_service_visualization_spotgamma.panels._helpers import (
    now_utc,
    parse_dt,
    to_float,
    to_int,
)


def test_now_utc_returns_aware_datetime() -> None:
    ts = now_utc()
    assert ts.tzinfo is not None


def test_to_float_handles_none_and_garbage() -> None:
    assert to_float(None) == 0.0
    assert to_float("") == 0.0
    assert to_float("not-a-number", default=1.5) == 1.5
    assert to_float("3.14") == 3.14
    assert to_float(2) == 2.0


def test_to_int_handles_none_and_garbage() -> None:
    assert to_int(None) == 0
    assert to_int("") == 0
    assert to_int("nope", default=7) == 7
    assert to_int("3.9") == 3
    assert to_int(5.5) == 5


def test_parse_dt_iso_with_z() -> None:
    parsed = parse_dt("2026-05-05T14:00:00Z")
    assert parsed is not None
    assert parsed.tzinfo is not None


def test_parse_dt_naive_isoformat() -> None:
    parsed = parse_dt("2026-05-05T14:00:00")
    assert parsed is not None
    assert parsed.tzinfo is UTC


def test_parse_dt_already_datetime() -> None:
    aware = datetime(2026, 1, 1, tzinfo=UTC)
    naive = datetime(2026, 1, 1)
    assert parse_dt(aware) == aware
    assert parse_dt(naive).tzinfo is UTC


def test_parse_dt_returns_none_on_invalid() -> None:
    assert parse_dt(None) is None
    assert parse_dt("") is None
    assert parse_dt("not-a-date") is None
