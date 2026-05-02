"""In-process E2E tests for :class:`risk.agent.RiskAgent`.

Mocks Redis, OutboxClient, and the asyncpg pool. Verifies:

- Allocation updates populate the in-memory sleeve allocations.
- A passing candidate emits a ``trade_approval`` to Execution and reserves BP.
- A failing candidate emits ``trade_rejection`` + ``no_trade_logged`` and
  inserts into the no_trade ledger.
- A ``fill_report`` updates the portfolio and emits ``position_delta``.
- Circuit-breaker handler updates the in-memory map.
- Signal-library updates flip paused / retired sets.
"""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Any
from unittest.mock import MagicMock

import pytest
from risk.agent import RiskAgent
from risk.kelly_sizing import SleeveAllocation

UTC = datetime.UTC

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Allocation
# ---------------------------------------------------------------------------


async def test_apply_allocation_update_populates_sleeves(risk_agent: RiskAgent) -> None:
    payload: dict[str, Any] = {
        "total_capital": 50_000.0,
        "allocations": [
            {
                "sleeve_id": "A",
                "kelly_tier": "validated",
                "kelly_fraction": 0.25,
                "max_capital_pct": 0.25,
                "status": "active",
            },
            {
                "sleeve_id": "MR",
                "kelly_tier": "proven",
                "kelly_fraction": 0.50,
                "max_capital_pct": 0.20,
                "status": "active",
            },
        ],
    }
    await risk_agent.apply_allocation_update(payload)
    assert "A" in risk_agent.sleeve_allocations
    assert risk_agent.sleeve_allocations["A"].kelly_tier == "validated"
    assert risk_agent.portfolio.aum() == 50_000.0


async def test_apply_allocation_update_skips_malformed_entries(
    risk_agent: RiskAgent,
) -> None:
    payload: dict[str, Any] = {
        "total_capital": "not-a-number",  # falls back to current AUM
        "allocations": [
            {"sleeve_id": ""},  # skipped (no id)
            {"sleeve_id": "A", "kelly_fraction": "bad"},  # skipped (parse error)
        ],
    }
    await risk_agent.apply_allocation_update(payload)
    assert "A" not in risk_agent.sleeve_allocations


# ---------------------------------------------------------------------------
# Candidate batch — passing candidate
# ---------------------------------------------------------------------------


async def test_passing_candidate_publishes_trade_approval(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    passing_candidate: dict,
) -> None:
    # Bootstrap allocation
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"

    batch = {
        "trace_id": str(uuid.uuid4()),
        "candidates": [passing_candidate],
    }
    stats = await risk_agent.process_candidate_batch(batch)
    assert stats == {"approved": 1, "rejected": 0}

    # Outbox publish for trade_approval
    publish_calls = [c for c in mock_outbox.publish.call_args_list]
    types = [c.kwargs.get("message_type") for c in publish_calls]
    assert "trade_approval" in types
    # BP reserved
    assert risk_agent.portfolio.snapshot().bp_used_dollars > 0


# ---------------------------------------------------------------------------
# Candidate batch — failing candidate emits rejection
# ---------------------------------------------------------------------------


async def test_failing_candidate_publishes_rejection(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    candidate_factory,
) -> None:
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    bad = candidate_factory(expected_ev_per_dollar="0.001")

    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [bad]}
    )
    assert stats == {"approved": 0, "rejected": 1}
    types = [c.kwargs.get("message_type") for c in mock_outbox.publish.call_args_list]
    assert "trade_rejection" in types
    assert "no_trade_logged" in types


async def test_candidate_with_unknown_sleeve_rejected(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    candidate_factory,
) -> None:
    cand = candidate_factory(sleeve_id="UNKNOWN")
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [cand]}
    )
    assert stats == {"approved": 0, "rejected": 1}


async def test_candidate_blocked_by_circuit_breaker(
    risk_agent: RiskAgent,
    passing_candidate: dict,
) -> None:
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._active_breakers["global"] = json.dumps(
        {"scope": "global", "status": "open", "action": "halt"}
    )
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [passing_candidate]}
    )
    assert stats["rejected"] == 1


async def test_processing_error_logged_as_internal_rejection(
    risk_agent: RiskAgent, mock_outbox: MagicMock
) -> None:
    """An exception during handling still records a rejection."""
    bad_candidate = {"signal_id": "boom", "sleeve_id": "A", "underlying": None}
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [bad_candidate]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Fill report → position_delta
# ---------------------------------------------------------------------------


async def test_apply_fill_report_emits_position_delta(
    risk_agent: RiskAgent, mock_outbox: MagicMock
) -> None:
    payload: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "trade_id": str(uuid.uuid4()),
        "signal_id": "sig-1",
        "sleeve_id": "A",
        "underlying": "SPY",
        "fill_quantity": 5,
        "fill_price": "1.10",
        "fill_status": "filled",
        "broker_order_id": "ibkr-1",
    }
    await risk_agent.apply_fill_report(payload)
    types = [c.kwargs.get("message_type") for c in mock_outbox.publish.call_args_list]
    assert types.count("position_delta") == 2  # monitor + orchestrator


async def test_apply_fill_report_malformed_returns_quietly(
    risk_agent: RiskAgent,
) -> None:
    """A bad payload doesn't crash."""
    await risk_agent.apply_fill_report({"missing": "everything"})


# ---------------------------------------------------------------------------
# Circuit breaker / regime / context handlers
# ---------------------------------------------------------------------------


async def test_circuit_breaker_handler_open_then_close(risk_agent: RiskAgent) -> None:
    open_msg = json.dumps({"scope": "risk", "status": "open", "action": "halt"})
    await risk_agent._on_circuit_breaker("ev", open_msg)
    assert "risk" in risk_agent.active_breakers
    close_msg = json.dumps({"scope": "risk", "status": "closed", "action": "none"})
    await risk_agent._on_circuit_breaker("ev", close_msg)
    assert "risk" not in risk_agent.active_breakers


async def test_circuit_breaker_handler_invalid_json(risk_agent: RiskAgent) -> None:
    await risk_agent._on_circuit_breaker("ev", "not-json")
    # No exception — handler should log and skip


async def test_signal_library_handler_paused_then_validated(
    risk_agent: RiskAgent,
) -> None:
    await risk_agent._on_signal_library(
        "ev", json.dumps({"signal_id": "sig", "new_status": "paused"})
    )
    assert "sig" in risk_agent.paused_signals
    await risk_agent._on_signal_library(
        "ev", json.dumps({"signal_id": "sig", "new_status": "validated"})
    )
    assert "sig" not in risk_agent.paused_signals


async def test_signal_library_handler_cemetery_marks_retired(
    risk_agent: RiskAgent,
) -> None:
    await risk_agent._on_signal_library(
        "ev", json.dumps({"signal_id": "sig", "new_status": "cemetery"})
    )
    assert "sig" in risk_agent.retired_signals


async def test_regime_and_context_handlers_set_state(risk_agent: RiskAgent) -> None:
    await risk_agent._on_regime("ev", json.dumps({"trend": "up", "death_cross": False}))
    assert risk_agent._regime is not None
    await risk_agent._on_execution_context("ev", json.dumps({"is_stressed_intraday": False}))
    assert risk_agent._exec_context is not None


# ---------------------------------------------------------------------------
# Startup / shutdown smoke
# ---------------------------------------------------------------------------


async def test_startup_with_provided_pool(risk_agent: RiskAgent) -> None:
    await risk_agent._startup()
    assert risk_agent._pg_pool is not None
    assert risk_agent._outbox is not None


async def test_shutdown_closes_pool_only_when_owned(
    risk_agent: RiskAgent, mock_pool: MagicMock
) -> None:
    """When pool was provided externally, shutdown does NOT close it."""
    await risk_agent._startup()
    await risk_agent._shutdown()
    mock_pool.close.assert_not_called()


# ---------------------------------------------------------------------------
# Approval payload conformity
# ---------------------------------------------------------------------------


async def test_approval_payload_includes_required_fields(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    passing_candidate: dict,
) -> None:
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [passing_candidate]}
    )
    approvals = [
        c
        for c in mock_outbox.publish.call_args_list
        if c.kwargs.get("message_type") == "trade_approval"
    ]
    assert len(approvals) == 1
    payload = approvals[0].kwargs["payload"]
    required = {
        "trace_id",
        "schema_version",
        "emitted_at",
        "trade_id",
        "signal_id",
        "sleeve_id",
        "underlying",
        "strategy_type",
        "legs",
        "action",
        "quantity",
        "limit_price",
        "currency",
        "ev_per_dollar",
        "p_win_haircut",
        "kelly_fraction_used",
        "regime_snapshot",
        "sizing_scalar_applied",
        "approved_at",
    }
    assert required.issubset(payload.keys())
    assert payload["currency"] == "USD"
    assert payload["schema_version"] == 1
    assert len(payload["legs"]) >= 1
