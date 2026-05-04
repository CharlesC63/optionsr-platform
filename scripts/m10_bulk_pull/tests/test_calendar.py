"""Trading-calendar tests."""

from __future__ import annotations

from datetime import date

from scripts.m10_bulk_pull._calendar import is_trading_day, trading_days, year_bounds


def test_weekend_is_not_trading() -> None:
    # 2024-06-08 is a Saturday.
    assert not is_trading_day(date(2024, 6, 8))
    # 2024-06-09 is a Sunday.
    assert not is_trading_day(date(2024, 6, 9))


def test_known_holiday_is_not_trading() -> None:
    # Christmas 2024.
    assert not is_trading_day(date(2024, 12, 25))


def test_normal_trading_day() -> None:
    # 2024-06-10 is a Monday, no holiday.
    assert is_trading_day(date(2024, 6, 10))


def test_trading_days_year_bounds_count() -> None:
    days = trading_days(*year_bounds(2024))
    # 2024 had 252 trading days on the NYSE.
    assert 250 <= len(days) <= 253


def test_trading_days_inclusive_range() -> None:
    days = trading_days(date(2024, 6, 10), date(2024, 6, 14))
    assert days == [
        date(2024, 6, 10),
        date(2024, 6, 11),
        date(2024, 6, 12),
        date(2024, 6, 13),
        date(2024, 6, 14),
    ]


def test_trading_days_empty_when_inverted() -> None:
    assert trading_days(date(2024, 12, 31), date(2024, 1, 1)) == []
