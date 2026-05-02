"""Tests for the daily halt evaluator."""

from __future__ import annotations

import pytest
from optionsr_safety import DailyHalt


def test_within_threshold_no_halt() -> None:
    halt = DailyHalt(threshold_pct=0.02)
    decision = halt.evaluate(day_open_equity_usd=6000.0, current_equity_usd=5950.0)
    assert decision.halt is False
    assert decision.threshold_usd == pytest.approx(120.0)
    assert decision.daily_pnl_usd == pytest.approx(-50.0)
    assert decision.reason == "within threshold"


def test_at_threshold_triggers_halt() -> None:
    halt = DailyHalt(threshold_pct=0.02)
    decision = halt.evaluate(day_open_equity_usd=6000.0, current_equity_usd=5880.0)
    assert decision.halt is True
    assert "breached" in decision.reason


def test_beyond_threshold_triggers_halt() -> None:
    halt = DailyHalt(threshold_pct=0.02)
    decision = halt.evaluate(day_open_equity_usd=6000.0, current_equity_usd=5500.0)
    assert decision.halt is True


def test_invalid_threshold_pct_rejected() -> None:
    with pytest.raises(ValueError):
        DailyHalt(threshold_pct=0.0)
    with pytest.raises(ValueError):
        DailyHalt(threshold_pct=1.5)


def test_invalid_day_open_equity_rejected() -> None:
    halt = DailyHalt()
    with pytest.raises(ValueError):
        halt.evaluate(day_open_equity_usd=0.0, current_equity_usd=100.0)
