"""Tests for kill criteria — velocity, concentration, capacity."""

from __future__ import annotations

import datetime

import pytest
from monitor.kill_criteria import (
    CapacityKillChecker,
    CapacityState,
    ConcentrationKillChecker,
    KillCriteriaEngine,
    SlippageRecord,
    VelocityKillChecker,
    VelocityState,
)


class TestVelocityKillChecker:
    def test_no_kill_on_strong_performance(self) -> None:
        """Strong quarterly performance should not trigger velocity kill."""
        checker = VelocityKillChecker(min_annual_pct=30.0, required_quarters=2)
        event = checker.update_quarter("sleeve-A", "2026-Q1", 80.0)
        assert event is None

    def test_kill_after_two_weak_quarters(self) -> None:
        """Two consecutive weak quarters should trigger velocity kill."""
        checker = VelocityKillChecker(min_annual_pct=30.0, required_quarters=2)
        checker.update_quarter("sleeve-A", "2026-Q1", 20.0)
        event = checker.update_quarter("sleeve-A", "2026-Q2", 15.0)
        assert event is not None
        assert event.kill_type == "velocity_kill"
        assert event.sleeve_id == "sleeve-A"

    def test_no_kill_after_one_weak_quarter(self) -> None:
        checker = VelocityKillChecker(min_annual_pct=30.0, required_quarters=2)
        event = checker.update_quarter("sleeve-A", "2026-Q1", 20.0)
        assert event is None

    def test_counter_resets_after_strong_quarter(self) -> None:
        """Strong quarter should reset the consecutive miss counter."""
        checker = VelocityKillChecker(min_annual_pct=30.0, required_quarters=2)
        checker.update_quarter("sleeve-A", "2026-Q1", 20.0)  # weak
        checker.update_quarter("sleeve-A", "2026-Q2", 60.0)  # strong — reset
        event = checker.update_quarter("sleeve-A", "2026-Q3", 10.0)  # weak again
        assert event is None  # only 1 consecutive weak after reset

    def test_velocity_state_round_trip(self) -> None:
        state = VelocityState(
            sleeve_id="sleeve-B",
            quarterly_returns=[("2026-Q1", 25.0), ("2026-Q2", 20.0)],
            below_threshold_quarters=2,
        )
        restored = VelocityState.from_dict(state.to_dict())
        assert restored.sleeve_id == "sleeve-B"
        assert restored.below_threshold_quarters == 2
        assert len(restored.quarterly_returns) == 2

    def test_get_state_returns_none_for_unknown(self) -> None:
        checker = VelocityKillChecker()
        assert checker.get_state("nonexistent") is None

    def test_kill_event_description_contains_sleeve(self) -> None:
        checker = VelocityKillChecker(min_annual_pct=30.0, required_quarters=2)
        checker.update_quarter("sleeve-X", "2026-Q1", 5.0)
        event = checker.update_quarter("sleeve-X", "2026-Q2", 5.0)
        assert event is not None
        assert "sleeve-X" in event.description

    def test_multiple_sleeves_independent(self) -> None:
        """Weak quarters for sleeve-A should not affect sleeve-B."""
        checker = VelocityKillChecker(min_annual_pct=30.0, required_quarters=2)
        checker.update_quarter("sleeve-A", "2026-Q1", 5.0)
        checker.update_quarter("sleeve-A", "2026-Q2", 5.0)
        # sleeve-B has strong performance
        event_b = checker.update_quarter("sleeve-B", "2026-Q1", 80.0)
        assert event_b is None


class TestConcentrationKillChecker:
    def test_no_kill_when_balanced(self) -> None:
        checker = ConcentrationKillChecker(max_pnl_share_pct=60.0, required_months=6)
        events = checker.update_month({"sleeve-A": 500.0, "sleeve-B": 500.0}, "2026-01")
        assert events == []

    def test_kill_after_six_months_concentrated(self) -> None:
        checker = ConcentrationKillChecker(max_pnl_share_pct=60.0, required_months=6)
        for i in range(1, 7):
            events = checker.update_month(
                {"sleeve-A": 900.0, "sleeve-B": 100.0},
                f"2026-{i:02d}",
            )
        assert any(e.sleeve_id == "sleeve-A" for e in events)

    def test_no_kill_after_five_concentrated_months(self) -> None:
        checker = ConcentrationKillChecker(max_pnl_share_pct=60.0, required_months=6)
        kill_triggered = False
        for i in range(1, 6):
            events = checker.update_month(
                {"sleeve-A": 900.0, "sleeve-B": 100.0},
                f"2026-{i:02d}",
            )
            if events:
                kill_triggered = True
        assert not kill_triggered

    def test_counter_resets_after_balanced_month(self) -> None:
        checker = ConcentrationKillChecker(max_pnl_share_pct=60.0, required_months=6)
        for i in range(1, 6):
            checker.update_month({"sleeve-A": 900.0, "sleeve-B": 100.0}, f"2026-{i:02d}")
        # Balanced month resets counter
        checker.update_month({"sleeve-A": 500.0, "sleeve-B": 500.0}, "2026-06")
        # One more concentrated month — should not trigger yet
        events = checker.update_month({"sleeve-A": 900.0, "sleeve-B": 100.0}, "2026-07")
        assert not any(e.kill_type == "concentration_kill" for e in events)

    def test_zero_total_pnl_returns_empty(self) -> None:
        checker = ConcentrationKillChecker()
        events = checker.update_month({"sleeve-A": 0.0, "sleeve-B": 0.0}, "2026-01")
        assert events == []

    def test_kill_event_metadata(self) -> None:
        checker = ConcentrationKillChecker(max_pnl_share_pct=60.0, required_months=2)
        checker.update_month({"sleeve-A": 900.0, "sleeve-B": 100.0}, "2026-01")
        events = checker.update_month({"sleeve-A": 900.0, "sleeve-B": 100.0}, "2026-02")
        kill = next(e for e in events if e.sleeve_id == "sleeve-A")
        assert kill.metadata["threshold_pct"] == 60.0
        assert kill.metadata["share_pct"] > 60.0


class TestCapacityKillChecker:
    def test_no_kill_within_threshold(self) -> None:
        checker = CapacityKillChecker(max_ratio=1.5, required_days=3)
        for i in range(10):
            event = checker.update_day("sleeve-A", datetime.date(2026, 5, i + 1), 1.0, 1.0)
            assert event is None

    def test_kill_after_consecutive_excess_days(self) -> None:
        checker = CapacityKillChecker(max_ratio=1.5, required_days=3)
        event = None
        for i in range(3):
            event = checker.update_day(
                "sleeve-A",
                datetime.date(2026, 5, i + 1),
                realized_slippage=3.0,  # 3x modeled
                modeled_slippage=1.0,
            )
        assert event is not None
        assert event.kill_type == "capacity_kill"
        assert event.sleeve_id == "sleeve-A"

    def test_counter_resets_after_normal_day(self) -> None:
        checker = CapacityKillChecker(max_ratio=1.5, required_days=3)
        # Two excess days
        checker.update_day("sleeve-A", datetime.date(2026, 5, 1), 3.0, 1.0)
        checker.update_day("sleeve-A", datetime.date(2026, 5, 2), 3.0, 1.0)
        # Normal day — resets counter
        checker.update_day("sleeve-A", datetime.date(2026, 5, 3), 1.0, 1.0)
        # Two more excess — still not at 3 consecutive
        checker.update_day("sleeve-A", datetime.date(2026, 5, 4), 3.0, 1.0)
        event = checker.update_day("sleeve-A", datetime.date(2026, 5, 5), 3.0, 1.0)
        assert event is None

    def test_zero_modeled_slippage_not_fatal(self) -> None:
        checker = CapacityKillChecker(max_ratio=1.5, required_days=3)
        event = checker.update_day("sleeve-A", datetime.date(2026, 5, 1), 1.0, 0.0)
        assert event is None  # ratio is None, no alarm

    def test_capacity_state_round_trip(self) -> None:
        state = CapacityState(sleeve_id="sleeve-B", consecutive_excess_days=5)
        restored = CapacityState.from_dict(state.to_dict())
        assert restored.sleeve_id == "sleeve-B"
        assert restored.consecutive_excess_days == 5

    def test_slippage_record_ratio_computed(self) -> None:
        record = SlippageRecord(datetime.date.today(), 3.0, 2.0)
        assert record.ratio == pytest.approx(1.5)

    def test_compute_daily_slippage_aggregates(self) -> None:
        checker = CapacityKillChecker()
        reports = [
            {
                "total_slippage_dollars": "10.0000",
                "modeled_slippage": "5.0000",
                "quantity": 2,
            },
            {
                "total_slippage_dollars": "8.0000",
                "modeled_slippage": "4.0000",
                "quantity": 1,
            },
        ]
        realized, modeled = checker.compute_daily_slippage(reports)
        assert realized == pytest.approx(18.0)
        # modeled_slippage is multiplied by quantity: 5.0*2 + 4.0*1 = 14.0
        assert modeled == pytest.approx(5.0 * 2 + 4.0 * 1)

    def test_get_state_returns_none_for_unknown(self) -> None:
        checker = CapacityKillChecker()
        assert checker.get_state("nonexistent") is None


class TestKillCriteriaEngine:
    def test_engine_wires_all_three_checkers(self, kill_engine: KillCriteriaEngine) -> None:
        """Engine should expose velocity, concentration, and capacity checkers."""
        assert hasattr(kill_engine, "velocity")
        assert hasattr(kill_engine, "concentration")
        assert hasattr(kill_engine, "capacity")

    def test_engine_velocity_kill_fires(self, kill_engine: KillCriteriaEngine) -> None:
        kill_engine.velocity.update_quarter("sleeve-A", "2026-Q1", 5.0)
        event = kill_engine.velocity.update_quarter("sleeve-A", "2026-Q2", 5.0)
        assert event is not None
        assert event.kill_type == "velocity_kill"
