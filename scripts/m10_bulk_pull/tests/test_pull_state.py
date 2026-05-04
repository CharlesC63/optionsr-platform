"""Resume / progress state tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.m10_bulk_pull.pull_state import PullState, WorkUnit


def _make_state(tmp_path: Path) -> PullState:
    return PullState(tmp_path / "state.sqlite")


def test_seed_is_idempotent(tmp_path: Path) -> None:
    s = _make_state(tmp_path)
    units = [WorkUnit("AAPL", "theta_eod", 2024), WorkUnit("AAPL", "theta_eod", 2025)]
    assert s.seed(units) == 2
    # Re-seeding does nothing.
    assert s.seed(units) == 0
    assert s.summary() == {"pending": 2}


def test_pending_work_filters_completed(tmp_path: Path) -> None:
    s = _make_state(tmp_path)
    a = WorkUnit("AAPL", "theta_eod", 2024)
    b = WorkUnit("AAPL", "theta_eod", 2025)
    s.seed([a, b])
    s.mark_started(a)
    s.mark_completed(a, row_count=123)
    pending = s.pending_work()
    assert pending == [b]


def test_pending_work_data_type_filter(tmp_path: Path) -> None:
    s = _make_state(tmp_path)
    a = WorkUnit("AAPL", "theta_eod", 2024)
    b = WorkUnit("AAPL", "massive_daily", 0)
    s.seed([a, b])
    assert s.pending_work("theta_eod") == [a]
    assert s.pending_work("massive_daily") == [b]


def test_mark_failed_records_error(tmp_path: Path) -> None:
    s = _make_state(tmp_path)
    u = WorkUnit("NVDA", "theta_eod", 2024)
    s.seed([u])
    s.mark_started(u)
    s.mark_failed(u, "kaboom")
    assert s.summary() == {"failed": 1}
    assert s.is_completed(u) is False


def test_mark_started_increments_attempts(tmp_path: Path) -> None:
    s = _make_state(tmp_path)
    u = WorkUnit("NVDA", "theta_eod", 2024)
    s.mark_started(u)
    s.mark_started(u)
    s.mark_started(u)
    # Inspect via raw SQL.
    with s._conn() as cx:  # noqa: SLF001
        row = cx.execute(
            "SELECT attempts FROM pull_state WHERE ticker='NVDA'"
        ).fetchone()
    assert row[0] == 3


def test_completed_unit_skipped_on_resume(tmp_path: Path) -> None:
    s = _make_state(tmp_path)
    u = WorkUnit("SPY", "theta_eod", 2024)
    s.mark_started(u)
    s.mark_completed(u, row_count=10)
    assert s.is_completed(u)
    # Re-seed — should be a no-op for completed units.
    assert s.seed([u]) == 0


def test_summary_groups_by_status(tmp_path: Path) -> None:
    s = _make_state(tmp_path)
    a = WorkUnit("AAPL", "theta_eod", 2024)
    b = WorkUnit("MSFT", "theta_eod", 2024)
    c = WorkUnit("NVDA", "theta_eod", 2024)
    s.seed([a, b, c])
    s.mark_started(a)
    s.mark_completed(a, 1)
    s.mark_started(b)
    s.mark_failed(b, "x")
    summary = s.summary()
    assert summary.get("completed") == 1
    assert summary.get("failed") == 1
    assert summary.get("pending") == 1
