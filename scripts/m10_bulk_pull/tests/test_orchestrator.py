"""Tests for the orchestrator CLI overrides.

Covers narrow-window mode (``--symbols`` + ``--start`` + ``--end``),
year-range backward compat, the intraday intersection rule when the
universe is overridden, and the dry-run path.
"""

from __future__ import annotations

from datetime import date

import pytest
from click.testing import CliRunner

from scripts.m10_bulk_pull.orchestrator import build_plan, main
from scripts.m10_bulk_pull.thetadata_intraday import INTRADAY_SYMBOLS
from scripts.m10_bulk_pull.universe import FULL_UNIVERSE, TOP_5_INTRADAY


# ---------------------------------------------------------------------------
# build_plan() — direct unit tests
# ---------------------------------------------------------------------------

def test_narrow_window_uses_symbols_override() -> None:
    """``symbols=`` restricts the plan to exactly those tickers."""
    plan = build_plan(2024, 2024, symbols=["SPY", "QQQ"])
    planned = sorted({u.ticker for u in plan.theta_eod})
    assert planned == ["QQQ", "SPY"]
    # Massive units are still emitted in year-range mode, but limited
    # to the override universe.
    assert sorted({u.ticker for u in plan.massive_units}) == ["QQQ", "SPY"]
    # No narrow units when only the symbol override is set (no dates).
    assert plan.narrow_units == []


def test_narrow_window_uses_date_overrides() -> None:
    """When start/end are given, the plan switches to narrow units.

    Each symbol becomes one :class:`NarrowUnit` covering exactly the
    [start, end] window — no full-year fan-out, no year-keyed
    ``theta_eod`` units.
    """
    start = date(2024, 11, 4)
    end = date(2024, 11, 8)
    plan = build_plan(2024, 2024, symbols=["SPY"], start_date=start, end_date=end)

    assert plan.theta_eod == []  # year units are not emitted in narrow mode
    assert plan.massive_units == []  # gap-fill skips Massive
    assert len(plan.narrow_units) == 1
    nu = plan.narrow_units[0]
    assert nu.ticker == "SPY"
    assert nu.start == start
    assert nu.end == end


def test_year_range_still_works() -> None:
    """Backward compat: no overrides → full universe × full year range."""
    plan = build_plan(2016, 2026)
    expected_years = 2026 - 2016 + 1
    assert len(plan.theta_eod) == len(FULL_UNIVERSE) * expected_years
    # Every ticker should appear with every year in the year-range plan.
    pairs = {(u.ticker, u.year) for u in plan.theta_eod}
    assert pairs == {(t, y) for t in FULL_UNIVERSE for y in range(2016, 2027)}
    # Intraday days in default mode are sized by TOP_5_INTRADAY × trading days,
    # not by INTRADAY_SYMBOLS — preserving v4 semantics exactly.
    assert {t for t, _ in plan.theta_intraday_days} == set(TOP_5_INTRADAY)
    # Massive is fully populated.
    assert len(plan.massive_units) > 0
    # No narrow units in year-range mode.
    assert plan.narrow_units == []


def test_intraday_intersection_with_symbols_override() -> None:
    """``--symbols AAPL FOO --include-intraday`` → only AAPL gets intraday.

    In narrow-window mode the intraday calendar is intersected with
    :data:`INTRADAY_SYMBOLS` so a typo or a non-liquid name in the
    override list doesn't trigger the slow greeks/all minute path.
    """
    # FOO is not in INTRADAY_SYMBOLS — must be filtered out.
    assert "FOO" not in INTRADAY_SYMBOLS
    assert "AAPL" in INTRADAY_SYMBOLS

    plan = build_plan(
        2024, 2024,
        symbols=["AAPL", "FOO"],
        start_date=date(2024, 11, 4),
        end_date=date(2024, 11, 8),
    )
    intraday_tickers = {t for t, _ in plan.theta_intraday_days}
    assert intraday_tickers == {"AAPL"}
    # Narrow units, however, still include FOO — the symbol override is
    # honored verbatim for the EOD path; only the intraday fan-out is
    # gated.
    assert {u.ticker for u in plan.narrow_units} == {"AAPL", "FOO"}


def test_narrow_window_validates_date_order() -> None:
    """start > end should raise rather than silently emit an empty plan."""
    with pytest.raises(Exception):
        build_plan(
            2024, 2024,
            symbols=["SPY"],
            start_date=date(2024, 11, 8),
            end_date=date(2024, 11, 4),
        )


# ---------------------------------------------------------------------------
# CLI dry-run smoke tests
# ---------------------------------------------------------------------------

def test_dry_run_prints_narrow_window(tmp_path, monkeypatch) -> None:
    """``--dry-run`` with a narrow window prints a smaller plan size.

    Asserts the plan summary line names the narrow shape (``Plan
    (narrow): symbols=...``) and that the symbol count matches the
    override.
    """
    # Sandbox the data root so the orchestrator's Paths.ensure() doesn't
    # touch the operator's home directory.
    monkeypatch.setenv("OPTIONSR_DATA_ROOT", str(tmp_path))

    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "--dry-run",
            "--symbols", "SPY",
            "--start", "2024-11-04",
            "--end", "2024-11-08",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Plan (narrow): symbols=1" in result.output
    assert "2024-11-04..2024-11-08" in result.output
    assert "--dry-run set; exiting." in result.output


def test_dry_run_year_range_backward_compat(tmp_path, monkeypatch) -> None:
    """``--dry-run`` with only the year range still prints the original plan.

    Cron path regression guard — the operator's nightly job runs with
    just ``--start-year``/``--end-year`` and must continue to see the
    full-universe full-year plan summary.
    """
    monkeypatch.setenv("OPTIONSR_DATA_ROOT", str(tmp_path))

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--dry-run", "--start-year", "2024", "--end-year", "2024"],
    )
    assert result.exit_code == 0, result.output
    # v4-shaped summary line: "Plan: theta_eod=N  intraday_days=M  massive=K"
    assert result.output.startswith("Plan: theta_eod=")
    expected_eod = len(FULL_UNIVERSE) * 1  # 41 tickers × 1 year
    assert f"theta_eod={expected_eod}" in result.output
