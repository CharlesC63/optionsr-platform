"""Sanity-check rule tests for the data-quality validator."""

from __future__ import annotations

import pandas as pd

from scripts.m10_bulk_pull.data_quality import (
    _sanity_checks,
    fraction_failed,
    TickerYearReport,
)


def test_gamma_negative_flagged() -> None:
    df = pd.DataFrame({"gamma": [0.0, 0.1, -0.01], "delta": [0.5, 0.6, 0.4],
                       "iv": [0.2, 0.25, 0.3], "bid": [1.0, 1.0, 1.0],
                       "ask": [1.05, 1.05, 1.05]})
    checks = {c.column: c.fail_count for c in _sanity_checks(df)}
    assert checks["gamma"] == 1
    assert checks["delta"] == 0
    assert checks["iv"] == 0
    assert checks["bid_ask"] == 0


def test_delta_out_of_range_flagged() -> None:
    df = pd.DataFrame({"gamma": [0.0], "delta": [1.5], "iv": [0.2], "bid": [1.0], "ask": [1.0]})
    checks = {c.column: c.fail_count for c in _sanity_checks(df)}
    assert checks["delta"] == 1


def test_iv_out_of_range_flagged() -> None:
    df = pd.DataFrame({"gamma": [0.0], "delta": [0.0], "iv": [10.0], "bid": [1.0], "ask": [1.0]})
    checks = {c.column: c.fail_count for c in _sanity_checks(df)}
    assert checks["iv"] == 1


def test_iv_zero_or_negative_flagged() -> None:
    df = pd.DataFrame({"gamma": [0.0, 0.0], "delta": [0.0, 0.0],
                       "iv": [0.0, -0.5], "bid": [1.0, 1.0], "ask": [1.0, 1.0]})
    checks = {c.column: c.fail_count for c in _sanity_checks(df)}
    assert checks["iv"] == 2


def test_bid_above_ask_flagged() -> None:
    df = pd.DataFrame({"gamma": [0.0], "delta": [0.0], "iv": [0.2], "bid": [1.10], "ask": [1.05]})
    checks = {c.column: c.fail_count for c in _sanity_checks(df)}
    assert checks["bid_ask"] == 1


def test_empty_frame_still_returns_check_objects() -> None:
    checks = _sanity_checks(pd.DataFrame())
    assert {c.column for c in checks} == {"gamma", "delta", "iv", "bid_ask"}
    assert all(c.fail_count == 0 for c in checks)


def test_nan_does_not_count_as_failure() -> None:
    df = pd.DataFrame({"gamma": [None, 0.1], "delta": [None, 0.5],
                       "iv": [None, 0.2], "bid": [None, 1.0], "ask": [None, 1.05]})
    checks = {c.column: c.fail_count for c in _sanity_checks(df)}
    assert all(v == 0 for v in checks.values())


def test_fraction_failed_zero() -> None:
    rep = TickerYearReport("AAPL", 2024, rows=300, expected_min_rows=250, missing_days=[])
    assert fraction_failed([rep]) == 0.0


def test_fraction_failed_partial() -> None:
    a = TickerYearReport("AAPL", 2024, rows=300, expected_min_rows=250, missing_days=[])
    b = TickerYearReport("MSFT", 2024, rows=10, expected_min_rows=250, missing_days=[])
    assert fraction_failed([a, b]) == 0.5


def test_fraction_failed_empty() -> None:
    assert fraction_failed([]) == 0.0
