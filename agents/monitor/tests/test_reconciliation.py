"""Tests for ReconciliationEngine."""

from __future__ import annotations

from decimal import Decimal

import pytest
from monitor.reconciliation import (
    BrokerSnapshot,
    PositionRecord,
    ReconciliationEngine,
)

from agents.monitor.tests.factories import make_fill_report, make_position_delta

pytestmark = pytest.mark.asyncio


class TestPositionRecord:
    def test_default_pnl_is_zero(self) -> None:
        pos = PositionRecord("t1", "sig1", "sleeve-A", "SPY")
        assert pos.get_internal_pnl() == Decimal("0.0000")

    def test_pnl_from_unrealized(self) -> None:
        pos = PositionRecord("t1", "sig1", "sleeve-A", "SPY")
        pos.unrealized_pnl = "150.5000"
        assert pos.get_internal_pnl() == Decimal("150.5000")

    def test_pnl_falls_back_to_market_value(self) -> None:
        pos = PositionRecord("t1", "sig1", "sleeve-A", "SPY")
        pos.position_market_value = "200.0000"
        assert pos.get_internal_pnl() == Decimal("200.0000")

    def test_apply_fill_report(self) -> None:
        pos = PositionRecord("t1", "sig1", "sleeve-A", "SPY")
        msg = make_fill_report(trade_id="t1", fill_price="12.5000")
        pos.apply_fill_report(msg)
        assert pos.fill_price == "12.5000"
        assert pos.fill_quantity == 1
        assert pos.status in ("filled", "filled")

    def test_apply_position_delta_updates_pnl(self) -> None:
        pos = PositionRecord("t1", "sig1", "sleeve-A", "SPY")
        msg = make_position_delta(trade_id="t1", unrealized_pnl="75.0000")
        pos.apply_position_delta(msg)
        assert pos.unrealized_pnl == "75.0000"
        assert pos.status == "filled"

    def test_apply_position_delta_none_fields_ignored(self) -> None:
        pos = PositionRecord("t1", "sig1", "sleeve-A", "SPY")
        pos.unrealized_pnl = "100.0000"
        msg = make_position_delta(trade_id="t1")
        msg["unrealized_pnl"] = None
        pos.apply_position_delta(msg)
        assert pos.unrealized_pnl == "100.0000"  # unchanged


class TestBrokerSnapshot:
    def test_returns_internal_when_no_override(self) -> None:
        snap = BrokerSnapshot()
        assert snap.get_position_value("t1", Decimal("50.00")) == Decimal("50.00")

    def test_returns_override_when_present(self) -> None:
        snap = BrokerSnapshot(positions={"t1": Decimal("60.00")})
        assert snap.get_position_value("t1", Decimal("50.00")) == Decimal("60.00")


class TestReconciliationEngine:
    async def test_empty_book_gives_clean_result(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        result = await reconciliation_engine.run()
        assert result.reconciliation_status == "clean"
        assert result.total_positions == 0
        assert result.positions_matched == 0
        assert result.positions_divergent == 0

    def test_ingest_fill_report_adds_position(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        reconciliation_engine.ingest_fill_report(make_fill_report(trade_id="t100"))
        assert reconciliation_engine.get_position_count() == 1

    def test_ingest_position_delta_adds_position(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        reconciliation_engine.ingest_position_delta(make_position_delta(trade_id="t200"))
        assert reconciliation_engine.get_position_count() == 1

    def test_duplicate_ingest_does_not_duplicate_position(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        reconciliation_engine.ingest_fill_report(make_fill_report(trade_id="t300"))
        reconciliation_engine.ingest_position_delta(make_position_delta(trade_id="t300"))
        assert reconciliation_engine.get_position_count() == 1

    async def test_clean_reconciliation(self, reconciliation_engine: ReconciliationEngine) -> None:
        """No divergences when broker matches internal."""
        reconciliation_engine.ingest_position_delta(
            make_position_delta(trade_id="t1", unrealized_pnl="100.0000")
        )
        result = await reconciliation_engine.run(broker=BrokerSnapshot())
        assert result.reconciliation_status == "clean"
        assert result.positions_matched >= 1
        assert result.positions_divergent == 0

    async def test_divergent_reconciliation(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        """Divergence > $1 should flag positions_divergent."""
        reconciliation_engine.ingest_position_delta(
            make_position_delta(trade_id="t2", unrealized_pnl="100.0000")
        )
        # Broker reports different value
        broker = BrokerSnapshot(positions={"t2": Decimal("200.0000")})
        result = await reconciliation_engine.run(broker=broker)
        assert result.reconciliation_status == "divergent"
        assert result.positions_divergent == 1
        assert len(result.divergent_positions) == 1
        assert result.divergent_positions[0]["trade_id"] == "t2"

    async def test_small_divergence_not_flagged(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        """Divergence < $1 threshold should not flag divergent."""
        reconciliation_engine.ingest_position_delta(
            make_position_delta(trade_id="t3", unrealized_pnl="100.0000")
        )
        broker = BrokerSnapshot(positions={"t3": Decimal("100.5000")})
        result = await reconciliation_engine.run(broker=broker)
        assert result.reconciliation_status == "clean"
        assert result.positions_divergent == 0

    async def test_to_schema_payload_structure(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        """Schema payload should have all required fields."""
        result = await reconciliation_engine.run()
        payload = result.to_schema_payload(trace_id="00000000-0000-0000-0000-000000000001")
        required = {
            "trace_id",
            "schema_version",
            "emitted_at",
            "report_date",
            "report_ts",
            "reconciliation_status",
            "positions_matched",
            "positions_divergent",
            "total_positions",
            "total_pnl_internal",
            "total_pnl_broker",
        }
        for field in required:
            assert field in payload, f"Missing required field: {field}"

    async def test_pnl_totals_computed(self, reconciliation_engine: ReconciliationEngine) -> None:
        """P&L totals should aggregate across all active positions."""
        for i in range(3):
            reconciliation_engine.ingest_position_delta(
                make_position_delta(trade_id=f"t{i}", unrealized_pnl="100.0000")
            )
        result = await reconciliation_engine.run()
        assert Decimal(result.total_pnl_internal) == Decimal("300.0000")

    def test_missing_trade_id_fill_report_ignored(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        """fill_report without trade_id should not crash."""
        msg = make_fill_report()
        del msg["trade_id"]
        reconciliation_engine.ingest_fill_report(msg)
        assert reconciliation_engine.get_position_count() == 0

    def test_missing_trade_id_position_delta_ignored(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        """position_delta without trade_id should not crash."""
        msg = make_position_delta()
        del msg["trade_id"]
        reconciliation_engine.ingest_position_delta(msg)
        assert reconciliation_engine.get_position_count() == 0

    async def test_per_sleeve_summary_populated(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        """Per-sleeve summary should list unique sleeve IDs."""
        reconciliation_engine.ingest_position_delta(
            make_position_delta(trade_id="t-a", sleeve_id="sleeve-A")
        )
        reconciliation_engine.ingest_position_delta(
            make_position_delta(trade_id="t-b", sleeve_id="sleeve-B")
        )
        result = await reconciliation_engine.run()
        sleeve_ids = {s["sleeve_id"] for s in result.per_sleeve_summary}
        assert "sleeve-A" in sleeve_ids
        assert "sleeve-B" in sleeve_ids

    async def test_cancelled_positions_excluded_from_reconciliation(
        self, reconciliation_engine: ReconciliationEngine
    ) -> None:
        """Cancelled positions should not appear in reconciliation totals."""
        msg = make_position_delta(
            trade_id="t-cancel",
            new_status="cancelled",
            delta_type="cancelled",
        )
        reconciliation_engine.ingest_position_delta(msg)
        result = await reconciliation_engine.run()
        assert result.total_positions == 0
