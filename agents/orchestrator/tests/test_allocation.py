"""Tests for orchestrator.allocation."""

from __future__ import annotations

import datetime

import pytest
from orchestrator.allocation import (
    AllocationEngine,
    SleeveStats,
    _current_quarter,
    _first_day_of_next_quarter,
)
from orchestrator.policies import (
    KELLY_TIER_FRACTIONS,
    OrchestratorSettings,
)


@pytest.fixture()
def engine() -> AllocationEngine:
    return AllocationEngine(OrchestratorSettings(ratchet_ev_threshold=0.10))


# ---------------------------------------------------------------------------
# Quarter helpers
# ---------------------------------------------------------------------------


class TestQuarterHelpers:
    def test_q1(self) -> None:
        assert _current_quarter(datetime.date(2026, 1, 15)) == "2026Q1"

    def test_q2(self) -> None:
        assert _current_quarter(datetime.date(2026, 5, 4)) == "2026Q2"

    def test_q3(self) -> None:
        assert _current_quarter(datetime.date(2026, 8, 1)) == "2026Q3"

    def test_q4(self) -> None:
        assert _current_quarter(datetime.date(2026, 11, 30)) == "2026Q4"

    def test_next_quarter_q1_to_q2(self) -> None:
        d = _first_day_of_next_quarter(datetime.date(2026, 2, 15))
        assert d == datetime.date(2026, 4, 1)

    def test_next_quarter_q4_to_q1_next_year(self) -> None:
        d = _first_day_of_next_quarter(datetime.date(2026, 11, 1))
        assert d == datetime.date(2027, 1, 1)


# ---------------------------------------------------------------------------
# Tier evaluation
# ---------------------------------------------------------------------------


class TestTierEvaluation:
    def test_research_tier_no_trades(self, engine: AllocationEngine) -> None:
        s = SleeveStats(sleeve_id="A", kelly_tier="research", n_live_trades=0)
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        line = result.lines[0]
        assert line.kelly_tier == "research"
        assert line.kelly_fraction == KELLY_TIER_FRACTIONS["research"]

    def test_auto_upgrade_to_validated(self, engine: AllocationEngine) -> None:
        s = SleeveStats(
            sleeve_id="A",
            kelly_tier="research",
            n_live_trades=100,
            sharpe_rolling_63d=0.5,
        )
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        line = result.lines[0]
        assert line.kelly_tier == "validated"
        assert line.kelly_fraction == KELLY_TIER_FRACTIONS["validated"]

    def test_no_upgrade_insufficient_trades(self, engine: AllocationEngine) -> None:
        s = SleeveStats(
            sleeve_id="A",
            kelly_tier="research",
            n_live_trades=50,  # need 100
            sharpe_rolling_63d=2.0,
        )
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        assert result.lines[0].kelly_tier == "research"

    def test_no_upgrade_insufficient_sharpe(self, engine: AllocationEngine) -> None:
        s = SleeveStats(
            sleeve_id="A",
            kelly_tier="validated",
            n_live_trades=300,  # enough for "proven"
            sharpe_rolling_63d=1.0,  # need 1.5 for "proven"
        )
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        assert result.lines[0].kelly_tier == "validated"

    def test_auto_upgrade_to_proven(self, engine: AllocationEngine) -> None:
        s = SleeveStats(
            sleeve_id="A",
            kelly_tier="validated",
            n_live_trades=260,
            sharpe_rolling_63d=1.6,
        )
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        assert result.lines[0].kelly_tier == "proven"
        assert result.lines[0].kelly_fraction == KELLY_TIER_FRACTIONS["proven"]

    def test_auto_upgrade_to_high_conviction(self, engine: AllocationEngine) -> None:
        s = SleeveStats(
            sleeve_id="A",
            kelly_tier="proven",
            n_live_trades=510,
            sharpe_rolling_63d=2.1,
        )
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        assert result.lines[0].kelly_tier == "high_conviction"

    def test_ceiling_at_high_conviction(self, engine: AllocationEngine) -> None:
        s = SleeveStats(
            sleeve_id="A",
            kelly_tier="high_conviction",
            n_live_trades=1000,
            sharpe_rolling_63d=5.0,
        )
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        assert result.lines[0].kelly_tier == "high_conviction"

    def test_suspended_sleeve_stays_research(self, engine: AllocationEngine) -> None:
        s = SleeveStats(
            sleeve_id="A",
            kelly_tier="proven",
            status="suspended",
            n_live_trades=500,
            sharpe_rolling_63d=2.0,
        )
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        assert result.lines[0].kelly_tier == "research"
        assert result.lines[0].status == "suspended"

    def test_paused_sleeve_stays_research(self, engine: AllocationEngine) -> None:
        s = SleeveStats(
            sleeve_id="A",
            kelly_tier="validated",
            status="paused",
        )
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        assert result.lines[0].kelly_tier == "research"


# ---------------------------------------------------------------------------
# Max capital cap
# ---------------------------------------------------------------------------


class TestMaxCapitalCap:
    def test_max_capital_25pct(self, engine: AllocationEngine) -> None:
        s = SleeveStats(sleeve_id="A", kelly_tier="research")
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        assert result.lines[0].max_capital_pct == 0.25


# ---------------------------------------------------------------------------
# Ratchet evaluation
# ---------------------------------------------------------------------------


class TestRatchetEvaluation:
    def test_ratchet_not_triggered_small_delta(self, engine: AllocationEngine) -> None:
        sleeves = [SleeveStats(sleeve_id="A", ev_per_dollar=0.10)]
        engine._sleeve_ev_prev["A"] = 0.10
        triggered = engine.evaluate_ratchet(sleeves)
        assert not triggered

    def test_ratchet_triggered_large_delta(self, engine: AllocationEngine) -> None:
        sleeves = [SleeveStats(sleeve_id="A", ev_per_dollar=0.30)]
        engine._sleeve_ev_prev["A"] = 0.10  # delta = 0.20 >= threshold 0.10
        triggered = engine.evaluate_ratchet(sleeves)
        assert triggered

    def test_ratchet_not_triggered_first_observation(self, engine: AllocationEngine) -> None:
        # No previous EV — no ratchet on first call
        sleeves = [SleeveStats(sleeve_id="A", ev_per_dollar=0.30)]
        triggered = engine.evaluate_ratchet(sleeves)
        assert not triggered

    def test_ratchet_skips_none_ev(self, engine: AllocationEngine) -> None:
        sleeves = [SleeveStats(sleeve_id="A", ev_per_dollar=None)]
        engine._sleeve_ev_prev["A"] = 0.10
        triggered = engine.evaluate_ratchet(sleeves)
        assert not triggered


# ---------------------------------------------------------------------------
# AllocationResult.to_outbox_payload
# ---------------------------------------------------------------------------


class TestAllocationPayload:
    def test_payload_schema_conformance(self, engine: AllocationEngine) -> None:
        s = SleeveStats(sleeve_id="A", kelly_tier="research")
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        payload = result.to_outbox_payload()

        required = {
            "trace_id",
            "schema_version",
            "emitted_at",
            "review_quarter",
            "effective_date",
            "total_capital",
            "allocations",
        }
        assert required.issubset(payload.keys())
        assert payload["schema_version"] == 1
        allocs = payload["allocations"]
        assert isinstance(allocs, list)
        assert len(allocs) >= 1
        first = allocs[0]  # type: ignore[index]
        assert "sleeve_id" in first
        assert "kelly_tier" in first
        assert "kelly_fraction" in first

    def test_total_capital_decimal_string_format(self, engine: AllocationEngine) -> None:
        s = SleeveStats(sleeve_id="A")
        result = engine.compute_allocation([s], 12_345.67, datetime.date(2026, 5, 4))
        payload = result.to_outbox_payload()
        assert payload["total_capital"] == "12345.67"

    def test_kelly_fraction_4dp_decimal_string(self, engine: AllocationEngine) -> None:
        s = SleeveStats(sleeve_id="A", kelly_tier="research")
        result = engine.compute_allocation([s], 10_000.0, datetime.date(2026, 5, 4))
        payload = result.to_outbox_payload()
        fraction_str = payload["allocations"][0]["kelly_fraction"]  # type: ignore[index]
        assert "." in fraction_str
        assert len(fraction_str.split(".")[1]) >= 2

    def test_multiple_sleeves(self, engine: AllocationEngine) -> None:
        sleeves = [
            SleeveStats(sleeve_id="A"),
            SleeveStats(sleeve_id="B3"),
            SleeveStats(sleeve_id="D"),
        ]
        result = engine.compute_allocation(sleeves, 10_000.0, datetime.date(2026, 5, 4))
        assert len(result.lines) == 3
        payload = result.to_outbox_payload()
        assert len(payload["allocations"]) == 3  # type: ignore[arg-type]
