"""Unit tests for :mod:`risk.no_trade_ledger`."""

from __future__ import annotations

import datetime
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from risk import no_trade_ledger
from risk.policies import RejectionReason

UTC = datetime.UTC


def _candidate(**overrides) -> dict:
    base = {
        "signal_id": "sig-A1",
        "sleeve_id": "A",
        "underlying": "SPY",
        "strategy_type": "debit_spread",
        "expiry_date": "2026-06-19",
        "expected_ev_per_dollar": "0.10",
        "p_win_base": "0.55",
    }
    base.update(overrides)
    return base


def test_build_record_minimal() -> None:
    cand = _candidate()
    trace_id = uuid.uuid4()
    rec = no_trade_ledger.build_record(
        candidate=cand,
        reason=RejectionReason.GATE_4_EV,
        detail="ev too low",
        trace_id=trace_id,
    )
    assert rec.signal_id == "sig-A1"
    assert rec.sleeve_id == "A"
    assert rec.underlying == "SPY"
    assert rec.reason == RejectionReason.GATE_4_EV
    assert rec.candidate_ev_per_dollar == "0.10"
    assert rec.candidate_p_win_base == "0.55"
    assert isinstance(rec.no_trade_id, uuid.UUID)
    assert rec.trace_id == trace_id


def test_build_record_handles_missing_ev() -> None:
    rec = no_trade_ledger.build_record(
        candidate={"signal_id": "x"},
        reason=RejectionReason.INVALID_CANDIDATE,
        detail="missing fields",
        trace_id=uuid.uuid4(),
    )
    assert rec.candidate_ev_per_dollar == "0.0000"
    assert rec.candidate_p_win_base is None
    assert rec.signal_id == "x"
    assert rec.sleeve_id == "unknown"


def test_to_trade_rejection_payload_shape() -> None:
    rec = no_trade_ledger.build_record(
        candidate=_candidate(),
        reason=RejectionReason.GATE_4_EV,
        detail="ev too low",
        trace_id=uuid.uuid4(),
        gate_value="0.0100",
        gate_threshold="0.0500",
        regime_snapshot={"vol_level": "normal"},
    )
    payload = no_trade_ledger.to_trade_rejection_payload(rec)
    # Required fields per trade_rejection.v1.json
    required = {
        "trace_id",
        "schema_version",
        "emitted_at",
        "no_trade_id",
        "signal_id",
        "sleeve_id",
        "underlying",
        "gate_failed",
        "rejection_reason",
        "candidate_ev_per_dollar",
        "rejected_at",
    }
    assert required.issubset(payload.keys())
    assert payload["schema_version"] == 1
    assert payload["gate_failed"] == "gate_4_ev"
    assert payload["candidate_ev_per_dollar"] == "0.10"


def test_to_no_trade_logged_payload_shape() -> None:
    rec = no_trade_ledger.build_record(
        candidate=_candidate(),
        reason=RejectionReason.PER_NAME_CAP,
        detail="name cap",
        trace_id=uuid.uuid4(),
    )
    payload = no_trade_ledger.to_no_trade_logged_payload(rec)
    required = {
        "trace_id",
        "schema_version",
        "emitted_at",
        "no_trade_id",
        "signal_id",
        "sleeve_id",
        "underlying",
        "gate_failed",
        "rejected_at",
    }
    assert required.issubset(payload.keys())
    assert payload["gate_failed"] == "book_per_name_cap"


def test_internal_to_schema_mapping_buckets_correctly() -> None:
    rec = no_trade_ledger.build_record(
        candidate=_candidate(),
        reason=RejectionReason.MAX_VEGA,
        detail="vega over cap",
        trace_id=uuid.uuid4(),
    )
    payload = no_trade_ledger.to_trade_rejection_payload(rec)
    assert payload["gate_failed"] == "book_vega_cap"


@pytest.mark.asyncio
async def test_persist_returns_inserted_id() -> None:
    """When ON CONFLICT DO NOTHING returns a row, the UUID is returned."""
    expected_id = uuid.uuid4()
    pool = MagicMock()
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value={"no_trade_id": expected_id})
    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)

    rec = no_trade_ledger.build_record(
        candidate=_candidate(),
        reason=RejectionReason.GATE_4_EV,
        detail="ev too low",
        trace_id=uuid.uuid4(),
        no_trade_id=expected_id,
    )
    result = await no_trade_ledger.persist(pool, rec)
    assert result == expected_id
    conn.fetchrow.assert_awaited_once()


@pytest.mark.asyncio
async def test_persist_duplicate_returns_none() -> None:
    """When ON CONFLICT silences the INSERT, fetchrow returns None."""
    pool = MagicMock()
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=None)
    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)

    rec = no_trade_ledger.build_record(
        candidate=_candidate(),
        reason=RejectionReason.GATE_4_EV,
        detail="duplicate",
        trace_id=uuid.uuid4(),
    )
    result = await no_trade_ledger.persist(pool, rec)
    assert result is None
