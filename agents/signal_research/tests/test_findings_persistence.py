"""Tests for findings_persistence — wire payload + idempotent persist."""

from __future__ import annotations

import datetime
import uuid
from unittest.mock import MagicMock

import pytest
from signal_research import findings_persistence
from signal_research.findings_persistence import (
    FindingRecord,
    dedup_key_for,
    to_wire_payload,
)
from signal_research.harnesses import HarnessResult
from signal_research.policies import ConfidenceTier, RecommendedStatus

UTC = datetime.UTC


def _make_record(**overrides) -> FindingRecord:
    """Construct a canonical FindingRecord with overrides."""
    base_result = HarnessResult(
        n_trades=120,
        win_rate=0.55,
        avg_R=0.42,
        sharpe=1.20,
        max_dd=0.18,
        kelly_fraction=0.30,
        deflated_sharpe=1.00,
        pbo=0.20,
        harness_id="walk_forward.v1",
    )
    base = {
        "finding_id": uuid.uuid4(),
        "trace_id": uuid.uuid4(),
        "emitted_at": datetime.datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC),
        "sleeve_id": "A",
        "strategy_id": "A.ema_stack.v3",
        "regime_filter": "risk_on_low_vol",
        "lookback_days": 252,
        "result": base_result,
        "confidence_tier": ConfidenceTier.TIER_3,
        "recommended_status": RecommendedStatus.live,
        "harness_id": "walk_forward.v1",
        "request_id": None,
        "hypothesis_id": None,
        "notes": None,
    }
    base.update(overrides)
    return FindingRecord(**base)


# ---------------------------------------------------------------------------
# Wire payload rendering
# ---------------------------------------------------------------------------


def test_wire_payload_contains_all_required_fields() -> None:
    record = _make_record()
    payload = to_wire_payload(record)
    required = {
        "trace_id",
        "schema_version",
        "emitted_at",
        "finding_id",
        "sleeve_id",
        "strategy_id",
        "regime_filter",
        "lookback_days",
        "n_trades",
        "win_rate",
        "avg_R",
        "sharpe",
        "max_dd",
        "kelly_fraction",
        "confidence_tier",
        "recommended_status",
    }
    assert required.issubset(payload.keys())


def test_wire_payload_schema_version_is_one() -> None:
    record = _make_record()
    payload = to_wire_payload(record)
    assert payload["schema_version"] == 1


def test_wire_payload_uuid_fields_are_strings() -> None:
    """UUIDs are stringified for JSON wire-format compatibility."""
    record = _make_record()
    payload = to_wire_payload(record)
    assert isinstance(payload["trace_id"], str)
    assert isinstance(payload["finding_id"], str)
    # Round-trip through uuid.UUID to assert valid
    assert str(uuid.UUID(payload["trace_id"])) == payload["trace_id"]


def test_wire_payload_carries_optional_fields() -> None:
    record = _make_record(
        request_id="req-123",
        hypothesis_id="hyp-456",
        notes="auditor follow-up",
    )
    payload = to_wire_payload(record)
    assert payload["request_id"] == "req-123"
    assert payload["hypothesis_id"] == "hyp-456"
    assert payload["notes"] == "auditor follow-up"


def test_wire_payload_emitted_at_is_iso8601() -> None:
    record = _make_record()
    payload = to_wire_payload(record)
    parsed = datetime.datetime.fromisoformat(payload["emitted_at"])
    assert parsed == record.emitted_at


def test_wire_payload_validates_against_schema() -> None:
    """Payload must satisfy the bundled signal_research_finding.v1 schema."""
    from optionsr_agent.schema_loader import SchemaLoader

    loader = SchemaLoader()
    record = _make_record()
    payload = to_wire_payload(record)
    loader.validate("signal_research_finding", payload, schema_version=1)


def test_wire_payload_validates_with_optional_fields() -> None:
    from optionsr_agent.schema_loader import SchemaLoader

    loader = SchemaLoader()
    record = _make_record(
        request_id=str(uuid.uuid4()),
        hypothesis_id=str(uuid.uuid4()),
        notes="lookback ablation",
    )
    payload = to_wire_payload(record)
    loader.validate("signal_research_finding", payload, schema_version=1)


def test_wire_payload_validates_for_each_tier() -> None:
    """Every Lock-12 confidence_tier value passes schema validation."""
    from optionsr_agent.schema_loader import SchemaLoader

    loader = SchemaLoader()
    for tier in ConfidenceTier:
        record = _make_record(confidence_tier=tier)
        payload = to_wire_payload(record)
        loader.validate("signal_research_finding", payload, schema_version=1)


def test_wire_payload_validates_for_each_recommended_status() -> None:
    """Every recommended_status value passes schema validation."""
    from optionsr_agent.schema_loader import SchemaLoader

    loader = SchemaLoader()
    for status in RecommendedStatus:
        record = _make_record(recommended_status=status)
        payload = to_wire_payload(record)
        loader.validate("signal_research_finding", payload, schema_version=1)


# ---------------------------------------------------------------------------
# Dedup key contract
# ---------------------------------------------------------------------------


def test_dedup_key_uses_replay_tuple() -> None:
    """Dedup key must include the same fields as the UNIQUE constraint.

    Wave-4 F-H-01: dedup_key is now deterministic across replays —
    discriminated by ``request_id`` (preferred) or ``evidence_digest``,
    NOT by wallclock ``emitted_at``.
    """
    record = _make_record(request_id="00000000-0000-0000-0000-000000000001")
    key = dedup_key_for(record)
    assert key.startswith("finding|")
    assert "A" in key  # sleeve_id
    assert "A.ema_stack.v3" in key  # strategy_id
    assert "252" in key  # lookback_days
    assert "risk_on_low_vol" in key  # regime_filter
    # The replay-stable discriminator is the request_id, NOT emitted_at.
    assert "00000000-0000-0000-0000-000000000001" in key
    assert record.emitted_at.isoformat() not in key


def test_dedup_key_collapses_duplicate_records() -> None:
    """Two records with identical replay tuple have identical dedup key.

    Wave-4 F-H-01: even if ``emitted_at`` differs (a retry stamps a fresh
    wallclock), the dedup_key MUST stay identical — that's the whole
    point of the fix.
    """
    request_id = "11111111-1111-1111-1111-111111111111"
    a = _make_record(request_id=request_id)
    b = _make_record(
        finding_id=uuid.uuid4(),  # Different finding_id …
        trace_id=uuid.uuid4(),  # … different trace_id …
        emitted_at=datetime.datetime(2099, 1, 1, tzinfo=UTC),  # … different wallclock …
        request_id=request_id,  # … but same logical request.
    )
    assert dedup_key_for(a) == dedup_key_for(b)


def test_dedup_key_diverges_on_lookback() -> None:
    a = _make_record(lookback_days=126)
    b = _make_record(lookback_days=252)
    assert dedup_key_for(a) != dedup_key_for(b)


# ---------------------------------------------------------------------------
# Persist path (mocked pool)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persist_returns_finding_id_on_insert(mock_pool: MagicMock) -> None:
    record = _make_record()
    # Tell the mock to return the finding_id we just generated.
    conn = await mock_pool.acquire().__aenter__()
    conn.fetchrow.return_value = {"finding_id": record.finding_id}
    inserted = await findings_persistence.persist(mock_pool, record)
    assert inserted == record.finding_id


@pytest.mark.asyncio
async def test_persist_returns_none_on_replay(mock_pool: MagicMock) -> None:
    """ON CONFLICT DO NOTHING returns no row on duplicate."""
    record = _make_record()
    conn = await mock_pool.acquire().__aenter__()
    conn.fetchrow.return_value = None
    inserted = await findings_persistence.persist(mock_pool, record)
    assert inserted is None


@pytest.mark.asyncio
async def test_persist_passes_payload_json(mock_pool: MagicMock) -> None:
    """The wire payload (JSONB) is sent as positional arg $24.

    Wave-4 F-H-01: a deterministic ``dedup_key`` is appended as $25 so
    payload_json is no longer the last arg.
    """
    record = _make_record()
    await findings_persistence.persist(mock_pool, record)
    conn = await mock_pool.acquire().__aenter__()
    args = conn.fetchrow.await_args.args
    # args[0] is the SQL string, $1..$24 are positional 1..24, so $24 is index 24.
    payload_json_arg = args[24]
    assert isinstance(payload_json_arg, str)
    import json as _json

    parsed = _json.loads(payload_json_arg)
    assert parsed["finding_id"] == str(record.finding_id)
    # Dedup key follows in $25.
    dedup_arg = args[25]
    assert isinstance(dedup_arg, str)
    assert dedup_arg.startswith("finding|")


@pytest.mark.asyncio
async def test_persist_uses_lock12_kelly_tier_name(mock_pool: MagicMock) -> None:
    """kelly_tier column carries the human-readable Lock-12 name (not TIER_N)."""
    record = _make_record(confidence_tier=ConfidenceTier.TIER_4)
    await findings_persistence.persist(mock_pool, record)
    conn = await mock_pool.acquire().__aenter__()
    args = conn.fetchrow.await_args.args
    # kelly_tier is positional argument $15 → index 14 after the SQL string
    # (args[0] is SQL, args[1..] are parameters)
    kelly_tier_arg = args[15]
    assert kelly_tier_arg == "high_conviction"


@pytest.mark.asyncio
async def test_persist_passes_finding_id_first(mock_pool: MagicMock) -> None:
    """finding_id is parameter $1."""
    record = _make_record()
    await findings_persistence.persist(mock_pool, record)
    conn = await mock_pool.acquire().__aenter__()
    args = conn.fetchrow.await_args.args
    # args[0] = SQL string, args[1] = $1 = finding_id
    assert args[1] == record.finding_id


@pytest.mark.asyncio
async def test_persist_optional_metrics_pass_as_strings(mock_pool: MagicMock) -> None:
    """deflated_sharpe and pbo serialise to text on the wire."""
    record = _make_record()
    await findings_persistence.persist(mock_pool, record)
    conn = await mock_pool.acquire().__aenter__()
    args = conn.fetchrow.await_args.args
    # $22 deflated_sharpe, $23 pbo → indices 22 and 23
    assert args[22] == "1.0"
    assert args[23] == "0.2"


@pytest.mark.asyncio
async def test_persist_optional_metrics_can_be_none(mock_pool: MagicMock) -> None:
    """When the harness produced None metrics, persist passes None."""
    base_result = HarnessResult(
        n_trades=120,
        win_rate=0.55,
        avg_R=0.42,
        sharpe=-0.30,
        max_dd=0.18,
        kelly_fraction=0.30,
        deflated_sharpe=None,
        pbo=None,
        harness_id="walk_forward.v1",
    )
    record = _make_record(result=base_result)
    await findings_persistence.persist(mock_pool, record)
    conn = await mock_pool.acquire().__aenter__()
    args = conn.fetchrow.await_args.args
    assert args[22] is None
    assert args[23] is None
