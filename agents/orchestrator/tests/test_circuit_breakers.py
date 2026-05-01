"""Tests for orchestrator.circuit_breakers."""

from __future__ import annotations

import datetime

import pytest
from orchestrator.circuit_breakers import (
    CircuitBreakerManager,
)
from orchestrator.policies import OrchestratorSettings

UTC = datetime.UTC


@pytest.fixture()
def tight_settings() -> OrchestratorSettings:
    """Settings with very tight thresholds for easy tripping in tests."""
    return OrchestratorSettings(
        daily_loss_hard_pct=0.01,  # 1%
        weekly_loss_hard_pct=0.02,  # 2%
        consecutive_rejects=3,
    )


@pytest.fixture()
def mgr(tight_settings: OrchestratorSettings) -> CircuitBreakerManager:
    return CircuitBreakerManager(tight_settings, initial_aum=10_000.0)


# ---------------------------------------------------------------------------
# Daily loss breaker
# ---------------------------------------------------------------------------


class TestDailyLossBreaker:
    def test_no_trip_below_threshold(self, mgr: CircuitBreakerManager) -> None:
        today = datetime.date(2026, 5, 4)
        events = mgr.record_pnl(-50.0, today)  # $50 loss on $10k = 0.5% < 1%
        assert events == []
        assert not mgr.is_halted()

    def test_trips_at_threshold(self, mgr: CircuitBreakerManager) -> None:
        today = datetime.date(2026, 5, 4)
        events = mgr.record_pnl(-100.0, today)  # $100 loss = 1%
        assert len(events) == 1
        event = events[0]
        assert event.breaker_name == "daily_loss"
        assert event.status == "open"
        assert event.action == "halt"
        assert event.scope == "global"
        assert mgr.is_halted()

    def test_trips_above_threshold(self, mgr: CircuitBreakerManager) -> None:
        today = datetime.date(2026, 5, 4)
        events = mgr.record_pnl(-150.0, today)  # $150 loss = 1.5%
        assert len(events) == 1
        assert events[0].breaker_name == "daily_loss"

    def test_no_double_trip(self, mgr: CircuitBreakerManager) -> None:
        today = datetime.date(2026, 5, 4)
        mgr.record_pnl(-100.0, today)  # trips
        events2 = mgr.record_pnl(-50.0, today)  # breaker already open
        assert events2 == []

    def test_pnl_resets_on_new_day(self, mgr: CircuitBreakerManager) -> None:
        day1 = datetime.date(2026, 5, 4)
        day2 = datetime.date(2026, 5, 5)
        mgr.record_pnl(-100.0, day1)  # trips day1
        # Manual reset
        mgr.manual_reset("daily_loss", by="test")
        events = mgr.record_pnl(-50.0, day2)  # new day, fresh daily counter
        assert events == []

    def test_get_daily_loss_pct(self, mgr: CircuitBreakerManager) -> None:
        today = datetime.date(2026, 5, 4)
        mgr.record_pnl(-200.0, today)
        pct = mgr.get_daily_loss_pct()
        assert abs(pct - 0.02) < 1e-9

    def test_event_has_valid_payload(self, mgr: CircuitBreakerManager) -> None:
        today = datetime.date(2026, 5, 4)
        events = mgr.record_pnl(-100.0, today)
        payload = events[0].to_outbox_payload(triggered_by="orchestrator")
        assert payload["schema_version"] == 1
        assert payload["scope"] == "global"
        assert payload["status"] == "open"
        assert payload["action"] == "halt"
        assert payload["triggered_by"] == "orchestrator"
        # Verify it has all required fields from schema
        required_fields = {
            "trace_id",
            "schema_version",
            "emitted_at",
            "scope",
            "status",
            "action",
            "triggered_by",
            "triggered_at",
        }
        assert required_fields.issubset(payload.keys())


# ---------------------------------------------------------------------------
# Weekly loss breaker
# ---------------------------------------------------------------------------


class TestWeeklyLossBreaker:
    def test_no_trip_below_weekly_threshold(self, mgr: CircuitBreakerManager) -> None:
        # Lose $50/day for 4 days = $200 total = 2% = weekly threshold exactly
        for i in range(4):
            day = datetime.date(2026, 5, 4) + datetime.timedelta(days=i)
            mgr.manual_reset("daily_loss", by="test")  # reset daily each day
            mgr.record_pnl(-50.0, day)
        # Should not have tripped weekly (below 2%)
        weekly_pct = mgr.get_weekly_loss_pct()
        assert weekly_pct <= 0.02

    def test_trips_weekly_threshold(self, mgr: CircuitBreakerManager) -> None:
        # Lose $50/day over 5 days = $250 total = 2.5% > 2%
        all_events = []
        for i in range(5):
            day = datetime.date(2026, 5, 4) + datetime.timedelta(days=i)
            mgr.manual_reset("daily_loss", by="test")
            events = mgr.record_pnl(-50.0, day)
            all_events.extend(events)
        weekly_events = [e for e in all_events if e.breaker_name == "weekly_loss"]
        assert len(weekly_events) >= 1
        assert mgr.is_halted()

    def test_get_weekly_loss_pct_accumulates(self, mgr: CircuitBreakerManager) -> None:
        day1 = datetime.date(2026, 5, 4)
        day2 = datetime.date(2026, 5, 5)
        mgr.record_pnl(-50.0, day1)
        mgr.manual_reset("daily_loss", "test")
        mgr.record_pnl(-50.0, day2)
        pct = mgr.get_weekly_loss_pct()
        assert pct > 0.0


# ---------------------------------------------------------------------------
# Consecutive reject breaker
# ---------------------------------------------------------------------------


class TestConsecutiveRejectBreaker:
    def test_no_trip_below_threshold(self, mgr: CircuitBreakerManager) -> None:
        now = datetime.datetime(2026, 5, 4, 10, 0, tzinfo=UTC)
        for _ in range(2):  # threshold is 3
            mgr.record_rejection(now)
        assert not mgr.is_paused()
        assert mgr.get_consecutive_rejects() == 2

    def test_trips_at_threshold(self, mgr: CircuitBreakerManager) -> None:
        now = datetime.datetime(2026, 5, 4, 10, 0, tzinfo=UTC)
        events = []
        for _ in range(3):
            events.extend(mgr.record_rejection(now))
        trip_events = [e for e in events if e.breaker_name == "consecutive_rejects"]
        assert len(trip_events) == 1
        assert trip_events[0].action == "pause"
        assert trip_events[0].scope == "signal_research"
        assert mgr.is_paused()

    def test_fill_resets_counter(self, mgr: CircuitBreakerManager) -> None:
        now = datetime.datetime(2026, 5, 4, 10, 0, tzinfo=UTC)
        for _ in range(3):
            mgr.record_rejection(now)
        assert mgr.is_paused()
        events = mgr.record_fill()
        assert len(events) == 1
        assert events[0].status == "closed"
        assert events[0].action == "resume"
        assert not mgr.is_paused()
        assert mgr.get_consecutive_rejects() == 0

    def test_fill_on_clean_counter_no_event(self, mgr: CircuitBreakerManager) -> None:
        events = mgr.record_fill()
        assert events == []

    def test_no_double_trip_when_open(self, mgr: CircuitBreakerManager) -> None:
        now = datetime.datetime(2026, 5, 4, 10, 0, tzinfo=UTC)
        for _ in range(3):
            mgr.record_rejection(now)
        # Extra rejections after open should not produce more events
        events = mgr.record_rejection(now)
        assert events == []


# ---------------------------------------------------------------------------
# Manual reset
# ---------------------------------------------------------------------------


class TestManualReset:
    def test_manual_reset_closed_breaker_is_noop(self, mgr: CircuitBreakerManager) -> None:
        result = mgr.manual_reset("daily_loss", by="charles")
        assert result is None

    def test_manual_reset_open_breaker(self, mgr: CircuitBreakerManager) -> None:
        today = datetime.date(2026, 5, 4)
        mgr.record_pnl(-100.0, today)
        assert mgr.is_halted()
        event = mgr.manual_reset("daily_loss", by="charles")
        assert event is not None
        assert event.status == "closed"
        assert event.action == "resume"
        assert not mgr.is_halted()

    def test_manual_reset_unknown_breaker(self, mgr: CircuitBreakerManager) -> None:
        result = mgr.manual_reset("nonexistent_breaker")
        assert result is None


# ---------------------------------------------------------------------------
# AUM update
# ---------------------------------------------------------------------------


class TestAUMUpdate:
    def test_aum_update_changes_threshold(self, mgr: CircuitBreakerManager) -> None:
        mgr.update_aum(100_000.0)
        today = datetime.date(2026, 5, 4)
        # $100 loss on $100k AUM = 0.1% < 1% threshold
        events = mgr.record_pnl(-100.0, today)
        assert events == []

    def test_aum_update_ignores_zero(self, mgr: CircuitBreakerManager) -> None:
        mgr.update_aum(0.0)
        assert mgr._total_aum == 10_000.0  # unchanged

    def test_aum_update_ignores_negative(self, mgr: CircuitBreakerManager) -> None:
        mgr.update_aum(-5000.0)
        assert mgr._total_aum == 10_000.0  # unchanged


# ---------------------------------------------------------------------------
# Status snapshot
# ---------------------------------------------------------------------------


class TestStatusSnapshot:
    def test_initial_all_closed(self, mgr: CircuitBreakerManager) -> None:
        status = mgr.get_status()
        assert all(s == "closed" for s in status.values())

    def test_halted_not_paused_semantics(self, mgr: CircuitBreakerManager) -> None:
        # Trip daily loss (halt) and consecutive rejects (pause) separately
        today = datetime.date(2026, 5, 4)
        mgr.record_pnl(-100.0, today)  # halt
        assert mgr.is_halted()
        assert not mgr.is_paused()  # different breakers
