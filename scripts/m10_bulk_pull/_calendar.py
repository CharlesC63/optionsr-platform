"""Trading calendar helpers.

We don't pull a full exchange-calendars dependency for the M10 pull — the
backfill is bounded to NYSE/NASDAQ and a Mon–Fri filter plus a static
holiday list is sufficient. ThetaData's response is empty on holidays
anyway so a missed holiday only costs one API round trip.
"""

from __future__ import annotations

from datetime import date, timedelta

# Static set of NYSE full-day closures from 2016-01-01 forward. Conservative
# — when in doubt we include the date because over-including just costs an
# empty API call. Half-day early closes (e.g. day after Thanksgiving) are
# *not* listed; for EOD pulls those are still trading days.
_HOLIDAYS: frozenset[date] = frozenset(
    {
        date(y, m, d)
        for y, m, d in [
            # New Year's Day (observed)
            (2016, 1, 1), (2017, 1, 2), (2018, 1, 1), (2019, 1, 1), (2020, 1, 1),
            (2021, 1, 1), (2022, 1, 17), (2023, 1, 2), (2024, 1, 1), (2025, 1, 1),
            (2026, 1, 1),
            # MLK Day
            (2016, 1, 18), (2017, 1, 16), (2018, 1, 15), (2019, 1, 21),
            (2020, 1, 20), (2021, 1, 18), (2022, 1, 17), (2023, 1, 16),
            (2024, 1, 15), (2025, 1, 20), (2026, 1, 19),
            # Presidents Day
            (2016, 2, 15), (2017, 2, 20), (2018, 2, 19), (2019, 2, 18),
            (2020, 2, 17), (2021, 2, 15), (2022, 2, 21), (2023, 2, 20),
            (2024, 2, 19), (2025, 2, 17), (2026, 2, 16),
            # Good Friday
            (2016, 3, 25), (2017, 4, 14), (2018, 3, 30), (2019, 4, 19),
            (2020, 4, 10), (2021, 4, 2), (2022, 4, 15), (2023, 4, 7),
            (2024, 3, 29), (2025, 4, 18), (2026, 4, 3),
            # Memorial Day
            (2016, 5, 30), (2017, 5, 29), (2018, 5, 28), (2019, 5, 27),
            (2020, 5, 25), (2021, 5, 31), (2022, 5, 30), (2023, 5, 29),
            (2024, 5, 27), (2025, 5, 26), (2026, 5, 25),
            # Juneteenth (since 2022)
            (2022, 6, 20), (2023, 6, 19), (2024, 6, 19), (2025, 6, 19), (2026, 6, 19),
            # Independence Day
            (2016, 7, 4), (2017, 7, 4), (2018, 7, 4), (2019, 7, 4), (2020, 7, 3),
            (2021, 7, 5), (2022, 7, 4), (2023, 7, 4), (2024, 7, 4), (2025, 7, 4),
            (2026, 7, 3),
            # Labor Day
            (2016, 9, 5), (2017, 9, 4), (2018, 9, 3), (2019, 9, 2), (2020, 9, 7),
            (2021, 9, 6), (2022, 9, 5), (2023, 9, 4), (2024, 9, 2), (2025, 9, 1),
            (2026, 9, 7),
            # Thanksgiving
            (2016, 11, 24), (2017, 11, 23), (2018, 11, 22), (2019, 11, 28),
            (2020, 11, 26), (2021, 11, 25), (2022, 11, 24), (2023, 11, 23),
            (2024, 11, 28), (2025, 11, 27), (2026, 11, 26),
            # Christmas
            (2016, 12, 26), (2017, 12, 25), (2018, 12, 25), (2019, 12, 25),
            (2020, 12, 25), (2021, 12, 24), (2022, 12, 26), (2023, 12, 25),
            (2024, 12, 25), (2025, 12, 25), (2026, 12, 25),
        ]
    }
)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in _HOLIDAYS


def trading_days(start: date, end: date) -> list[date]:
    """Inclusive range of trading days. Returns empty if start > end."""
    if start > end:
        return []
    out: list[date] = []
    cur = start
    while cur <= end:
        if is_trading_day(cur):
            out.append(cur)
        cur += timedelta(days=1)
    return out


def year_bounds(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


__all__ = ["is_trading_day", "trading_days", "year_bounds"]
