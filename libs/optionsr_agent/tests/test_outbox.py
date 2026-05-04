"""Tests for OutboxClient — publish/drain/dedup/dead-letter/SKIP LOCKED."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import asyncpg
import pytest
from optionsr_agent.exceptions import ContractValidationError
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.schema_loader import SchemaLoader

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _client(
    pool: asyncpg.Pool, agent_from: str = "sender", schema_loader: SchemaLoader | None = None
) -> OutboxClient:  # type: ignore[type-arg]
    return OutboxClient(pool=pool, agent_from=agent_from, schema_loader=schema_loader)


def _heartbeat_payload() -> dict[str, Any]:
    """Minimal outbox payload — no schema validation, just for round-trip tests."""
    return {"agent": "sender", "msg": "ping"}


def _valid_heartbeat_payload() -> dict[str, Any]:
    """Payload conforming to heartbeat.v1.json (Quant-C schema) for validation tests."""
    return {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": "2024-01-01T00:00:00+00:00",
        "agent_id": "orchestrator",
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_publish_returns_row_id(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """publish() returns an integer row id on success."""
    client = _client(pg_pool)
    row_id = await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
    )
    assert isinstance(row_id, int)
    assert row_id > 0


@pytest.mark.asyncio
async def test_drain_delivers_published_message(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """drain() calls handler for each published message."""
    client = _client(pg_pool, agent_from="sender")
    await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
    )

    received: list[dict[str, Any]] = []

    async def handler(record: dict[str, Any]) -> None:
        received.append(record)

    result = await client.drain(agent_id="receiver", batch_size=10, handler=handler)
    assert result == {"processed": 1, "failed": []}
    assert len(received) == 1
    assert received[0]["message_type"] == "heartbeat"
    assert received[0]["agent_from"] == "sender"


@pytest.mark.asyncio
async def test_drain_marks_message_processed(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """After drain(), the message is not re-delivered on subsequent drain."""
    client = _client(pg_pool)
    await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
    )

    received: list[dict[str, Any]] = []

    async def handler(record: dict[str, Any]) -> None:
        received.append(record)

    await client.drain(agent_id="receiver", batch_size=10, handler=handler)
    # Second drain — should deliver nothing
    await client.drain(agent_id="receiver", batch_size=10, handler=handler)
    assert len(received) == 1, "Message should not be delivered twice"


@pytest.mark.asyncio
async def test_drain_payload_is_decoded_dict(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """Handler receives payload as a dict, not a raw JSON string."""
    client = _client(pg_pool)
    payload = {"agent_id": "x", "ts_utc": "2024-01-01T00:00:00+00:00", "status": "ok"}
    await client.publish(
        agent_to="consumer",
        message_type="heartbeat",
        payload=payload,
        trace_id=uuid.uuid4(),
    )

    received_payloads: list[Any] = []

    async def handler(record: dict[str, Any]) -> None:
        received_payloads.append(record["payload"])

    await client.drain(agent_id="consumer", batch_size=10, handler=handler)
    assert received_payloads[0] == payload


# ---------------------------------------------------------------------------
# dedup_key uniqueness
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_publish_dedup_key_idempotent(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """Publishing the same dedup_key twice returns None on the second call."""
    client = _client(pg_pool)
    dedup = "dedup-key-001"

    id1 = await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
        dedup_key=dedup,
    )
    id2 = await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
        dedup_key=dedup,
    )

    assert id1 is not None
    assert id2 is None, "Duplicate dedup_key should return None (ON CONFLICT DO NOTHING)"


@pytest.mark.asyncio
async def test_publish_null_dedup_allows_duplicates(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """Publishing without a dedup_key allows multiple rows with the same content."""
    client = _client(pg_pool)
    id1 = await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
    )
    id2 = await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
    )
    assert id1 is not None
    assert id2 is not None
    assert id1 != id2


# ---------------------------------------------------------------------------
# SKIP LOCKED concurrency — no double delivery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_skip_locked_no_double_delivery(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """Two concurrent drain tasks never process the same message."""
    client = _client(pg_pool)

    # Publish 10 messages
    for i in range(10):
        await client.publish(
            agent_to="consumer",
            message_type="heartbeat",
            payload={**_heartbeat_payload(), "agent_id": f"sender-{i}"},
            trace_id=uuid.uuid4(),
        )

    delivered_ids: list[int] = []
    lock = asyncio.Lock()

    async def handler(record: dict[str, Any]) -> None:
        async with lock:
            delivered_ids.append(record["id"])

    # Two concurrent drain tasks
    results = await asyncio.gather(
        client.drain(agent_id="consumer", batch_size=10, handler=handler),
        client.drain(agent_id="consumer", batch_size=10, handler=handler),
    )

    total = sum(r["processed"] for r in results)
    assert total == 10, f"Expected 10 total deliveries, got {total}"
    assert len(delivered_ids) == len(set(delivered_ids)), "No row should be delivered twice"


# ---------------------------------------------------------------------------
# Dead-letter path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_to_dead_letter_moves_row(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """to_dead_letter() inserts into agent_dead_letter and removes from outbox."""
    client = _client(pg_pool)
    row_id = await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
    )
    assert row_id is not None

    dl_id = await client.to_dead_letter(row_id, reason="schema_mismatch")
    assert isinstance(dl_id, int)
    assert dl_id > 0

    # Verify the row is gone from agent_outbox
    async with pg_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT id FROM agent_outbox WHERE id = $1", row_id)
    assert row is None, "Row should have been deleted from agent_outbox"

    # Verify the row exists in agent_dead_letter
    async with pg_pool.acquire() as conn:
        dl_row = await conn.fetchrow("SELECT * FROM agent_dead_letter WHERE id = $1", dl_id)
    assert dl_row is not None
    assert dl_row["failure_reason"] == "schema_mismatch"
    assert dl_row["original_outbox_id"] == row_id


@pytest.mark.asyncio
async def test_to_dead_letter_nonexistent_row_raises(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """to_dead_letter() raises ValueError for a non-existent row id."""
    client = _client(pg_pool)
    with pytest.raises(ValueError, match="not found"):
        await client.to_dead_letter(999_999_999, reason="test")


# ---------------------------------------------------------------------------
# Schema validation integration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_publish_with_schema_validation_valid_payload(
    pg_pool: asyncpg.Pool,  # type: ignore[type-arg]
    schema_loader: SchemaLoader,
) -> None:
    """publish() with schema_loader succeeds for a valid heartbeat payload."""
    client = _client(pg_pool, schema_loader=schema_loader)
    row_id = await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_valid_heartbeat_payload(),
        trace_id=uuid.uuid4(),
        schema_version=1,
    )
    assert row_id is not None


@pytest.mark.asyncio
async def test_publish_with_schema_version_mismatch_raises(
    pg_pool: asyncpg.Pool,  # type: ignore[type-arg]
    schema_loader: SchemaLoader,
) -> None:
    """publish() raises ContractValidationError for unknown schema_version."""
    client = _client(pg_pool, schema_loader=schema_loader)
    with pytest.raises(ContractValidationError) as exc_info:
        await client.publish(
            agent_to="receiver",
            message_type="heartbeat",
            payload=_heartbeat_payload(),
            trace_id=uuid.uuid4(),
            schema_version=99,  # no such version
        )
    assert "heartbeat" in exc_info.value.message
    assert exc_info.value.schema_version == 99


@pytest.mark.asyncio
async def test_publish_with_invalid_payload_raises(
    pg_pool: asyncpg.Pool,  # type: ignore[type-arg]
    schema_loader: SchemaLoader,
) -> None:
    """publish() raises ContractValidationError for payload missing required fields."""
    client = _client(pg_pool, schema_loader=schema_loader)
    with pytest.raises(ContractValidationError):
        await client.publish(
            agent_to="receiver",
            message_type="heartbeat",
            payload={"wrong_field": "value"},  # missing required: agent_id, ts_utc, status
            trace_id=uuid.uuid4(),
            schema_version=1,
        )


# ---------------------------------------------------------------------------
# mark_processed (direct call path)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mark_processed_directly(pg_pool: asyncpg.Pool) -> None:  # type: ignore[type-arg]
    """mark_processed() called directly sets processed_at on the row."""
    client = _client(pg_pool)
    row_id = await client.publish(
        agent_to="receiver",
        message_type="heartbeat",
        payload=_heartbeat_payload(),
        trace_id=uuid.uuid4(),
    )
    assert row_id is not None

    await client.mark_processed(row_id)

    async with pg_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT processed_at FROM agent_outbox WHERE id = $1", row_id)
    assert row is not None
    assert row["processed_at"] is not None
