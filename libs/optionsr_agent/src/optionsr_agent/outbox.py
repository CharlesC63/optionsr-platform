"""OutboxClient — Postgres-backed transactional outbox for OptionsR agents.

AUTHORITATIVE SCHEMA — see Quant-C deliverable for migration.

The DDL below is the single source of truth.  Migrations live in
``libs/optionsr_db/migrations/`` (owned by Lead Quant + Quant-C). Do NOT
duplicate this DDL there; the migration file must match this exactly.

.. code-block:: sql

    CREATE TABLE IF NOT EXISTS agent_outbox (
        id BIGSERIAL PRIMARY KEY,
        agent_from TEXT NOT NULL,
        agent_to TEXT NOT NULL,
        message_type TEXT NOT NULL,
        schema_version INT NOT NULL,
        payload JSONB NOT NULL,
        trace_id UUID NOT NULL,
        dedup_key TEXT,  -- nullable; when set, enforces idempotency
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        processed_at TIMESTAMPTZ,  -- NULL = unprocessed; set by drain consumer
        failed_at TIMESTAMPTZ,
        failure_reason TEXT,
        retry_count INT NOT NULL DEFAULT 0
    );

    CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_outbox_dedup
        ON agent_outbox (dedup_key) WHERE dedup_key IS NOT NULL;
    CREATE INDEX IF NOT EXISTS idx_agent_outbox_to_pending
        ON agent_outbox (agent_to, created_at) WHERE processed_at IS NULL AND failed_at IS NULL;
    CREATE INDEX IF NOT EXISTS idx_agent_outbox_trace
        ON agent_outbox (trace_id);

    CREATE TABLE IF NOT EXISTS agent_dead_letter (
        id BIGSERIAL PRIMARY KEY,
        original_outbox_id BIGINT NOT NULL,
        agent_from TEXT NOT NULL,
        agent_to TEXT NOT NULL,
        message_type TEXT NOT NULL,
        schema_version INT NOT NULL,
        payload JSONB NOT NULL,
        trace_id UUID NOT NULL,
        dedup_key TEXT,
        attempt_count INT NOT NULL DEFAULT 0,
        failure_reason TEXT NOT NULL,
        moved_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

Delivery guarantees
-------------------
- **At-least-once**: a message stays in ``agent_outbox`` until
  ``mark_processed`` is called by the consumer.
- **Idempotent**: publish with the same ``dedup_key`` is a no-op for
  duplicate inserts (ON CONFLICT DO NOTHING).
- **SKIP LOCKED concurrency**: multiple drain workers can run in parallel
  without double-delivering the same row.

Usage::

    pool = await asyncpg.create_pool(dsn)
    client = OutboxClient(pool, agent_from="orchestrator", schema_loader=loader)
    msg_id = await client.publish(
        agent_to="regime",
        message_type="heartbeat",
        payload={"agent_id": "orchestrator", "ts_utc": "...", "status": "ok"},
        dedup_key="hb:orchestrator:2024-01-01T00:00:00Z",
        trace_id=uuid.uuid4(),
        schema_version=1,
    )
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg  # type: ignore[import-untyped,unused-ignore]

from optionsr_agent.schema_loader import SchemaLoader

# SQL constants ---------------------------------------------------------------

_INSERT_SQL = """
INSERT INTO agent_outbox
    (agent_from, agent_to, message_type, schema_version, payload, trace_id, dedup_key)
VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7)
ON CONFLICT (dedup_key) WHERE dedup_key IS NOT NULL DO NOTHING
RETURNING id
"""

_DRAIN_SQL = """
SELECT id, agent_from, agent_to, message_type, schema_version, payload,
       trace_id, dedup_key, created_at, retry_count
FROM agent_outbox
WHERE agent_to = $1
  AND processed_at IS NULL
  AND failed_at IS NULL
ORDER BY created_at
LIMIT $2
FOR UPDATE SKIP LOCKED
"""

_MARK_PROCESSED_SQL = """
UPDATE agent_outbox
   SET processed_at = NOW()
 WHERE id = $1
"""

_MARK_FAILED_SQL = """
UPDATE agent_outbox
   SET failed_at = NOW(),
       failure_reason = $2,
       retry_count = retry_count + 1
 WHERE id = $1
"""

_INSERT_DEAD_LETTER_SQL = """
INSERT INTO agent_dead_letter
    (original_outbox_id, agent_from, agent_to, message_type, schema_version,
     payload, trace_id, dedup_key, attempt_count, failure_reason)
VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8, $9, $10)
RETURNING id
"""

_DELETE_OUTBOX_SQL = """
DELETE FROM agent_outbox WHERE id = $1
"""

# DDL for in-test schema bootstrap -------------------------------------------

CREATE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS agent_outbox (
    id BIGSERIAL PRIMARY KEY,
    agent_from TEXT NOT NULL,
    agent_to TEXT NOT NULL,
    message_type TEXT NOT NULL,
    schema_version INT NOT NULL,
    payload JSONB NOT NULL,
    trace_id UUID NOT NULL,
    dedup_key TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    processed_at TIMESTAMPTZ,
    failed_at TIMESTAMPTZ,
    failure_reason TEXT,
    retry_count INT NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_outbox_dedup
    ON agent_outbox (dedup_key) WHERE dedup_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_agent_outbox_to_pending
    ON agent_outbox (agent_to, created_at) WHERE processed_at IS NULL AND failed_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_agent_outbox_trace
    ON agent_outbox (trace_id);

CREATE TABLE IF NOT EXISTS agent_dead_letter (
    id BIGSERIAL PRIMARY KEY,
    original_outbox_id BIGINT NOT NULL,
    agent_from TEXT NOT NULL,
    agent_to TEXT NOT NULL,
    message_type TEXT NOT NULL,
    schema_version INT NOT NULL,
    payload JSONB NOT NULL,
    trace_id UUID NOT NULL,
    dedup_key TEXT,
    attempt_count INT NOT NULL DEFAULT 0,
    failure_reason TEXT NOT NULL,
    moved_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_dead_letter_trace ON agent_dead_letter (trace_id);
CREATE INDEX IF NOT EXISTS idx_dead_letter_moved_at ON agent_dead_letter (moved_at DESC);
CREATE INDEX IF NOT EXISTS idx_dead_letter_message_type
    ON agent_dead_letter (message_type, moved_at DESC);
"""


class OutboxClient:
    """Async Postgres outbox client for OptionsR inter-agent messaging.

    Wraps an ``asyncpg.Pool`` and exposes a minimal, high-level API for
    publishing messages and draining them with at-least-once + dedup
    semantics.

    Attributes:
        _pool: The asyncpg connection pool.
        _agent_from: The publishing agent's name (set at construction).
        _schema_loader: Optional SchemaLoader for pre-publish validation.
    """

    def __init__(
        self,
        pool: asyncpg.Pool,
        agent_from: str,
        schema_loader: SchemaLoader | None = None,
    ) -> None:
        """Initialise the outbox client.

        Args:
            pool: Connected asyncpg connection pool.
            agent_from: Name of the agent that owns this client.  Written
                as ``agent_from`` on every published row.
            schema_loader: Optional :class:`~optionsr_agent.schema_loader.SchemaLoader`
                used to validate payloads before they are written to Postgres.
                When ``None``, schema validation is skipped.
        """
        self._pool = pool
        self._agent_from = agent_from
        self._schema_loader = schema_loader

    async def publish(
        self,
        agent_to: str,
        message_type: str,
        payload: dict[str, Any],
        trace_id: uuid.UUID,
        schema_version: int = 1,
        dedup_key: str | None = None,
    ) -> int | None:
        """Publish a message to the outbox.

        If *schema_loader* was provided at construction, the payload is
        validated against the registered schema before the INSERT.

        The INSERT uses ``ON CONFLICT (dedup_key) WHERE dedup_key IS NOT NULL
        DO NOTHING``.  When a duplicate ``dedup_key`` is present the method
        returns ``None`` (the message was already published).

        Args:
            agent_to: Destination agent name.
            message_type: Message type key (must match a registered schema
                when *schema_loader* is set).
            payload: JSON-serialisable dict body.
            trace_id: UUID4 trace identifier propagated with the message.
            schema_version: Schema version integer (default ``1``).
            dedup_key: Optional idempotency key.  Duplicate keys are silently
                dropped.

        Returns:
            The ``BIGSERIAL`` ``id`` of the newly inserted row, or ``None``
            if the message was de-duplicated.

        Raises:
            ContractValidationError: If *schema_loader* is set and *payload*
                fails schema validation.
        """
        if self._schema_loader is not None:
            self._schema_loader.validate(message_type, payload, schema_version)

        payload_json = json.dumps(payload)

        async with self._pool.acquire() as conn:  # type: ignore[no-untyped-call,unused-ignore]
            row = await conn.fetchrow(
                _INSERT_SQL,
                self._agent_from,
                agent_to,
                message_type,
                schema_version,
                payload_json,
                trace_id,
                dedup_key,
            )

        if row is None:
            return None
        result: int = row["id"]
        return result

    async def drain(
        self,
        agent_id: str,
        batch_size: int,
        handler: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any]:
        """Drain a batch of unprocessed messages for *agent_id*.

        Uses ``SELECT ... FOR UPDATE SKIP LOCKED`` inside a transaction so
        concurrent drain workers never deliver the same row.

        For each row a ``SAVEPOINT`` is opened. If *handler* completes without
        raising, the row is marked processed and the savepoint is released.
        If *handler* raises, the savepoint is rolled back, the row's
        ``retry_count`` is incremented via ``_MARK_FAILED_SQL`` (in a fresh
        savepoint that is then released so the failure is durable), the
        exception is structured-logged with the row id and trace_id, and the
        loop continues with the next row.

        Wave-1 Auditor HIGH-3: handler exceptions are no longer silently
        swallowed. The return value now carries enough detail for the caller
        to reason about poison messages and call :meth:`to_dead_letter`.

        Args:
            agent_id: The consuming agent's name (``agent_to`` column).
            batch_size: Maximum number of rows to lock and process.
            handler: Async callback that receives each outbox record dict.
                Keys: ``id``, ``agent_from``, ``agent_to``, ``message_type``,
                ``schema_version``, ``payload``, ``trace_id``, ``dedup_key``,
                ``created_at``, ``retry_count``.

        Returns:
            Dict with keys:
                - ``processed``: int count of successfully handled rows
                - ``failed``: list[dict] of ``{id, trace_id, error}`` for
                  each row whose handler raised.
        """
        # Local logger — avoids module-level dependency cycle.
        import logging as _logging

        _log = _logging.getLogger(__name__)

        processed = 0
        failed: list[dict[str, Any]] = []

        async with self._pool.acquire() as conn, conn.transaction():  # type: ignore[no-untyped-call,unused-ignore]
            rows = await conn.fetch(_DRAIN_SQL, agent_id, batch_size)
            for row in rows:
                record = dict(row)
                # asyncpg returns JSONB as a string — decode it
                if isinstance(record.get("payload"), str):
                    record["payload"] = json.loads(record["payload"])
                row_id = record["id"]
                try:
                    async with conn.transaction():  # SAVEPOINT
                        await handler(record)
                        await conn.execute(_MARK_PROCESSED_SQL, row_id)
                        processed += 1
                except Exception as exc:
                    error_msg = f"{type(exc).__name__}: {exc}"
                    _log.warning(
                        "outbox_handler_failed",
                        extra={
                            "row_id": row_id,
                            "trace_id": str(record.get("trace_id")),
                            "agent_to": agent_id,
                            "message_type": record.get("message_type"),
                            "error": error_msg,
                            "retry_count": record.get("retry_count", 0),
                        },
                    )
                    # Increment retry_count durably in its own savepoint so
                    # failures are visible to operators / dead-letter logic.
                    try:
                        async with conn.transaction():
                            await conn.execute(_MARK_FAILED_SQL, row_id, error_msg)
                    except Exception as inner_exc:
                        _log.error(
                            "outbox_mark_failed_failed",
                            extra={"row_id": row_id, "error": str(inner_exc)},
                        )
                    failed.append(
                        {
                            "id": row_id,
                            "trace_id": record.get("trace_id"),
                            "error": error_msg,
                        }
                    )

        return {"processed": processed, "failed": failed}

    async def mark_processed(self, message_id: int) -> None:
        """Mark a single outbox row as processed.

        Idempotent — calling this on an already-processed row is a no-op.

        Args:
            message_id: ``id`` of the outbox row to mark.
        """
        async with self._pool.acquire() as conn:  # type: ignore[no-untyped-call,unused-ignore]
            await conn.execute(_MARK_PROCESSED_SQL, message_id)

    async def to_dead_letter(self, message_id: int, reason: str) -> int:
        """Move an outbox row to the dead-letter table.

        The original row is marked ``failed_at = NOW()`` and a copy is
        inserted into ``agent_dead_letter``.  The original row is then
        deleted so it no longer blocks drain workers.

        Args:
            message_id: ``id`` of the outbox row to dead-letter.
            reason: Human-readable failure reason stored on the dead-letter
                row.

        Returns:
            The ``id`` of the new ``agent_dead_letter`` row.

        Raises:
            ValueError: If *message_id* does not exist in ``agent_outbox``.
        """
        async with self._pool.acquire() as conn, conn.transaction():  # type: ignore[no-untyped-call,unused-ignore]
            row = await conn.fetchrow(
                "SELECT * FROM agent_outbox WHERE id = $1 FOR UPDATE",
                message_id,
            )
            if row is None:
                raise ValueError(f"Outbox row {message_id} not found")
            payload_str = (
                row["payload"] if isinstance(row["payload"], str) else json.dumps(row["payload"])
            )
            dl_row = await conn.fetchrow(
                _INSERT_DEAD_LETTER_SQL,
                message_id,
                row["agent_from"],
                row["agent_to"],
                row["message_type"],
                row["schema_version"],
                payload_str,
                row["trace_id"],
                row["dedup_key"],
                row["retry_count"],
                reason,
            )
            await conn.execute(
                _MARK_FAILED_SQL,
                message_id,
                reason,
            )
            await conn.execute(_DELETE_OUTBOX_SQL, message_id)

        if dl_row is None:  # pragma: no cover — unreachable
            raise RuntimeError("Dead-letter insert returned no row")
        result: int = dl_row["id"]
        return result
