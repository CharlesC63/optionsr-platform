"""Wave-3 Tester (Quant-F Risk) — pipeline ordering, replay, schema, traces.

Adversarial integration-style tests on :class:`risk.agent.RiskAgent`:

* Operational gate wins when both circuit breaker AND EV gate would fail.
* Multi-breaker via Redis HSET — both observed, all candidates rejected.
* Rapid-fire batch of 100 → unique trade_ids, all decisions persisted.
* Replay safety: duplicate (trace_id, signal_id) → ON CONFLICT no-op.
* Schema-validate every published outbox payload against the JSON-Schemas.
* Trace-id propagation: candidate_signal_batch trace_id → approval/rejection.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_agent.schema_loader import SchemaLoader
from risk import no_trade_ledger
from risk.agent import RiskAgent
from risk.kelly_sizing import SleeveAllocation
from risk.policies import RejectionReason

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Shared bootstrap helper
# ---------------------------------------------------------------------------


def _seed_allocation(agent: RiskAgent, sleeve_id: str = "A") -> None:
    agent._sleeve_allocations[sleeve_id] = SleeveAllocation(
        sleeve_id=sleeve_id,
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    agent._sleeve_status[sleeve_id] = "active"


# ---------------------------------------------------------------------------
# Pre-trade gate ordering — operational wins over EV failure (fail-fast)
# ---------------------------------------------------------------------------


async def test_operational_gate_wins_over_ev_failure(
    risk_agent: RiskAgent,
    candidate_factory,
) -> None:
    """Circuit breaker tripped + EV gate also failing → reason MUST be the breaker.

    Per ship-memo §3 design decision #3, operational gates run BEFORE EV gates.
    A simultaneous failure must surface the operational rejection so the system
    fails-fast and we don't waste Kelly arithmetic on a paused sleeve.
    """
    _seed_allocation(risk_agent)
    # Trip a blocking breaker
    risk_agent._active_breakers["global"] = json.dumps(
        {"scope": "global", "status": "open", "action": "halt"}
    )
    # Build a candidate that would *also* fail Gate 4 (EV way too low)
    bad = candidate_factory(expected_ev_per_dollar="0.001")

    captured: list[dict[str, Any]] = []

    async def _capture(**kwargs: Any) -> int:
        captured.append(kwargs)
        return 1

    risk_agent._outbox.publish = AsyncMock(side_effect=_capture)  # type: ignore[union-attr]

    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [bad]}
    )
    assert stats == {"approved": 0, "rejected": 1}
    rejections = [c for c in captured if c["message_type"] == "trade_rejection"]
    assert len(rejections) == 1
    payload = rejections[0]["payload"]
    # Schema enum bucket for circuit breaker
    assert payload["gate_failed"] == "circuit_breaker", (
        f"operational gate (circuit_breaker) must beat EV gate, got {payload['gate_failed']}"
    )


# ---------------------------------------------------------------------------
# Multi-breaker via HSET — two scopes tripped in one minute
# ---------------------------------------------------------------------------


async def test_multi_breaker_hset_blocks_all_candidates(
    risk_agent: RiskAgent,
    candidate_factory,
) -> None:
    """Two blocking breakers (global + execution) trip → all candidates rejected.

    Reproduces the Redis HSET hydration code path: ``hgetall`` returns multiple
    scopes, the first encountered blocking entry wins, but the count stays at
    zero approvals across a batch.
    """
    _seed_allocation(risk_agent)
    risk_agent._active_breakers = {
        "global": json.dumps({"scope": "global", "status": "open", "action": "halt"}),
        "execution": json.dumps({"scope": "execution", "status": "open", "action": "pause"}),
    }
    # Verify both visible to the agent
    assert "global" in risk_agent.active_breakers
    assert "execution" in risk_agent.active_breakers

    cands = [candidate_factory(signal_id=f"sig-{i}") for i in range(5)]
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": cands}
    )
    assert stats == {"approved": 0, "rejected": 5}


# ---------------------------------------------------------------------------
# Rapid-fire candidate batch (100) — unique trade_ids, all decisions persisted
# ---------------------------------------------------------------------------


async def test_rapid_fire_batch_unique_ids_and_all_persisted(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    mock_pool: MagicMock,
    candidate_factory,
) -> None:
    """100 distinct candidates → 100 trade_approvals, all unique trade_ids.

    Also asserts that risk_decisions is INSERTed for every candidate (count
    matches), proving no decision is silently dropped on the persistence path.
    """
    _seed_allocation(risk_agent)
    # Plenty of room: bump AUM so the per-day cap doesn't bite a 100-batch
    risk_agent.portfolio.set_aum(10_000_000.0)
    risk_agent.portfolio.set_buying_power(10_000_000.0)

    cands = [
        candidate_factory(
            signal_id=f"sig-{i:03d}",
            underlying=f"SYM{i:03d}",  # unique underlying so no per-name fight
            debit_per_contract=1.0,
        )
        for i in range(100)
    ]
    trace_id = str(uuid.uuid4())
    stats = await risk_agent.process_candidate_batch({"trace_id": trace_id, "candidates": cands})
    assert stats["approved"] + stats["rejected"] == 100, (
        f"every candidate must be processed: got {stats}"
    )

    approvals = [
        c
        for c in mock_outbox.publish.call_args_list
        if c.kwargs.get("message_type") == "trade_approval"
    ]
    trade_ids = [c.kwargs["payload"]["trade_id"] for c in approvals]
    assert len(trade_ids) == len(set(trade_ids)), "trade_ids must be unique"

    # Every dedup_key for trade_approval is unique too
    dedup_keys = [c.kwargs["dedup_key"] for c in approvals]
    assert len(dedup_keys) == len(set(dedup_keys))

    # The risk_decisions persistence path was invoked for every approval +
    # every rejection.  Mock asyncpg conn.execute is the underlying call.
    conn = mock_pool.acquire.return_value.__aenter__.return_value
    # Each decision triggers exactly one INSERT INTO risk_decisions.
    decision_inserts = [
        call
        for call in conn.execute.await_args_list
        if call.args and "INSERT INTO risk_decisions" in str(call.args[0])
    ]
    assert len(decision_inserts) == 100, (
        f"expected 100 decision INSERTs, got {len(decision_inserts)}"
    )


# ---------------------------------------------------------------------------
# Replay safety: ON CONFLICT (trace_id, signal_id) DO NOTHING
# ---------------------------------------------------------------------------


async def test_no_trade_ledger_on_conflict_returns_none() -> None:
    """A second persist() with the same (trace_id, signal_id) returns None.

    Simulates Postgres's ON CONFLICT DO NOTHING by having ``fetchrow`` return
    None on the duplicate. The function contract must surface that as ``None``
    (i.e., no new row). This mirrors the production behaviour because asyncpg
    pipes RETURNING through fetchrow which is empty on suppressed inserts.
    """
    pool = MagicMock()
    conn = MagicMock()
    seen: list[tuple[uuid.UUID, str]] = []

    async def _fetchrow(*args: Any) -> dict[str, Any] | None:
        # asyncpg signature is (sql, *params); record (trace_id, signal_id) pair
        trace_id = args[2]
        signal_id = args[3]
        key = (trace_id, signal_id)
        if key in seen:
            return None  # ON CONFLICT DO NOTHING — no row returned
        seen.append(key)
        return {"no_trade_id": args[1]}  # echo no_trade_id

    conn.fetchrow = AsyncMock(side_effect=_fetchrow)
    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)

    candidate = {
        "signal_id": "sig-replay",
        "sleeve_id": "A",
        "underlying": "SPY",
        "expected_ev_per_dollar": "0.04",
        "p_win_base": "0.55",
    }
    trace_id = uuid.uuid4()
    rec1 = no_trade_ledger.build_record(
        candidate=candidate,
        reason=RejectionReason.GATE_4_EV,
        detail="ev too low",
        trace_id=trace_id,
    )
    rec2 = no_trade_ledger.build_record(
        candidate=candidate,
        reason=RejectionReason.GATE_4_EV,
        detail="duplicate replay",
        trace_id=trace_id,  # same trace
    )
    first = await no_trade_ledger.persist(pool, rec1)
    second = await no_trade_ledger.persist(pool, rec2)
    assert first is not None, "first insert must return UUID"
    assert second is None, "duplicate (trace_id,signal_id) must return None"
    # Exactly two fetchrow calls (one INSERT each); only one persisted.
    assert conn.fetchrow.await_count == 2


# ---------------------------------------------------------------------------
# Schema-validate every published outbox payload
# ---------------------------------------------------------------------------


async def test_published_payloads_validate_against_json_schemas(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    candidate_factory,
    passing_candidate: dict,
) -> None:
    """Publish a mix (approval + rejection) and validate payloads with the
    real :class:`SchemaLoader` over ``schemas/*.json``.
    """
    loader = SchemaLoader()

    _seed_allocation(risk_agent)
    bad = candidate_factory(signal_id="sig-bad", expected_ev_per_dollar="0.001")
    trace_id = str(uuid.uuid4())
    await risk_agent.process_candidate_batch(
        {"trace_id": trace_id, "candidates": [passing_candidate, bad]}
    )

    seen_types: set[str] = set()
    for call in mock_outbox.publish.call_args_list:
        msg_type = call.kwargs["message_type"]
        payload = call.kwargs["payload"]
        loader.validate(msg_type, payload, schema_version=1)
        seen_types.add(msg_type)
    # The mix should produce all three Risk-emitted message types.
    assert "trade_approval" in seen_types
    assert "trade_rejection" in seen_types
    assert "no_trade_logged" in seen_types


async def test_position_delta_payload_validates(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
) -> None:
    """fill_report → position_delta payload must validate against schema."""
    loader = SchemaLoader()
    fill = {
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
    await risk_agent.apply_fill_report(fill)
    pd_calls = [
        c
        for c in mock_outbox.publish.call_args_list
        if c.kwargs.get("message_type") == "position_delta"
    ]
    assert len(pd_calls) == 2  # monitor + orchestrator
    for c in pd_calls:
        loader.validate("position_delta", c.kwargs["payload"], schema_version=1)


# ---------------------------------------------------------------------------
# Trace-id propagation
# ---------------------------------------------------------------------------


async def test_trace_id_propagates_to_approval_and_rejection(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    candidate_factory,
    passing_candidate: dict,
) -> None:
    """A batch trace_id flows through every approval & rejection it generates."""
    _seed_allocation(risk_agent)
    expected_trace = str(uuid.uuid4())
    bad = candidate_factory(signal_id="sig-bad", expected_ev_per_dollar="0.001")

    await risk_agent.process_candidate_batch(
        {"trace_id": expected_trace, "candidates": [passing_candidate, bad]}
    )
    relevant = [
        c
        for c in mock_outbox.publish.call_args_list
        if c.kwargs.get("message_type") in ("trade_approval", "trade_rejection", "no_trade_logged")
    ]
    assert relevant, "expected at least one Risk-emitted outbox message"
    for c in relevant:
        # Outbox kwarg
        assert str(c.kwargs["trace_id"]) == expected_trace
        # Payload echo
        assert c.kwargs["payload"]["trace_id"] == expected_trace


async def test_trace_id_invalid_uuid_replaced_not_propagated(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    candidate_factory,
) -> None:
    """A malformed batch trace_id is replaced with a fresh UUID (not propagated)."""
    _seed_allocation(risk_agent)
    bad = candidate_factory(expected_ev_per_dollar="0.001")
    await risk_agent.process_candidate_batch({"trace_id": "not-a-uuid", "candidates": [bad]})
    relevant = [
        c
        for c in mock_outbox.publish.call_args_list
        if c.kwargs.get("message_type") in ("trade_rejection", "no_trade_logged")
    ]
    for c in relevant:
        emitted = c.kwargs["payload"]["trace_id"]
        # Must be a syntactically valid UUID string and obviously not the input
        uuid.UUID(emitted)  # raises if malformed
        assert emitted != "not-a-uuid"


# ---------------------------------------------------------------------------
# Concurrency: process two batches in parallel — no decision races
# ---------------------------------------------------------------------------


async def test_concurrent_batches_no_decision_loss(
    risk_agent: RiskAgent,
    mock_outbox: MagicMock,
    candidate_factory,
) -> None:
    """Process two batches concurrently; counts must add to total candidates."""
    _seed_allocation(risk_agent)
    risk_agent.portfolio.set_aum(10_000_000.0)
    risk_agent.portfolio.set_buying_power(10_000_000.0)

    batch_a = {
        "trace_id": str(uuid.uuid4()),
        "candidates": [
            candidate_factory(signal_id=f"a-{i}", underlying=f"AA{i:02d}") for i in range(20)
        ],
    }
    batch_b = {
        "trace_id": str(uuid.uuid4()),
        "candidates": [
            candidate_factory(signal_id=f"b-{i}", underlying=f"BB{i:02d}") for i in range(20)
        ],
    }
    stats_a, stats_b = await asyncio.gather(
        risk_agent.process_candidate_batch(batch_a),
        risk_agent.process_candidate_batch(batch_b),
    )
    total = stats_a["approved"] + stats_a["rejected"] + stats_b["approved"] + stats_b["rejected"]
    assert total == 40
