"""Round-trip tests: all 21 schemas validated, written to outbox, read back.

Requires a real Postgres instance.  Connection URL is taken from the
OPTIONSR_PG_URL environment variable (psycopg2 or asyncpg format accepted).

Skip all tests in this module if OPTIONSR_PG_URL is not set.

Run locally:
    OPTIONSR_PG_URL=postgresql+asyncpg://postgres:test@127.0.0.1:5432/optionsr_test \\
        python -m pytest libs/optionsr_db/tests/test_outbox_roundtrip_pg.py -v

Coverage:
  - All 21 message schemas validate with SchemaLoader.
  - Each schema payload can be published to agent_outbox and read back.
  - dedup_key uniqueness: second insert with same key returns None.
  - Backpressure query: 1001 pending rows trigger correct count.
  - partial_indexes: idx_agent_outbox_dedup and idx_agent_outbox_to_pending
    exist as partial indexes on Postgres.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy import text

# ---------------------------------------------------------------------------
# Skip guard
# ---------------------------------------------------------------------------

_PG_URL_RAW = os.environ.get("OPTIONSR_PG_URL", "")
_HAS_PG = bool(_PG_URL_RAW)


def _async_url(raw: str) -> str:
    """Normalise URL to use asyncpg driver."""
    if "+asyncpg" in raw:
        return raw
    if "+psycopg2" in raw:
        return raw.replace("+psycopg2", "+asyncpg")
    # bare postgresql://
    return raw.replace("postgresql://", "postgresql+asyncpg://", 1)


def _sync_url(raw: str) -> str:
    """Normalise URL to use psycopg2 driver."""
    if "+psycopg2" in raw:
        return raw
    if "+asyncpg" in raw:
        return raw.replace("+asyncpg", "+psycopg2")
    return raw.replace("postgresql://", "postgresql+psycopg2://", 1)


pytestmark = pytest.mark.skipif(
    not _HAS_PG,
    reason="OPTIONSR_PG_URL not set — skipping Postgres round-trip tests",
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_NOW = datetime.now(UTC).isoformat()
_UUID = str(uuid.uuid4())
_TRADE_UUID = str(uuid.uuid4())
_NO_TRADE_UUID = str(uuid.uuid4())


def _sample(message_type: str) -> dict[str, Any]:
    """Return a minimal valid payload for each of the 21 schemas."""
    env = {
        "trace_id": _UUID,
        "schema_version": 1,
        "emitted_at": _NOW,
    }

    samples: dict[str, dict[str, Any]] = {
        "heartbeat": {
            **env,
            "agent_id": "orchestrator",
            "status": "ok",
        },
        "schedule_tick": {
            **env,
            "target_agent": "regime",
            "cadence": "daily_close",
            "tick_date": "2026-05-01",
            "tick_ts": _NOW,
        },
        "circuit_breaker_set": {
            **env,
            "scope": "global",
            "status": "closed",
            "action": "none",
            "triggered_by": "orchestrator",
            "triggered_at": _NOW,
        },
        "allocation_update": {
            **env,
            "review_quarter": "2026Q2",
            "effective_date": "2026-04-01",
            "total_capital": "50000.00",
            "allocations": [
                {
                    "sleeve_id": "A",
                    "kelly_tier": "research",
                    "kelly_fraction": "0.1000",
                    "max_capital_pct": "0.2500",
                    "status": "active",
                }
            ],
        },
        "regime_update": {
            **env,
            "as_of_date": "2026-05-01",
            "as_of_ts": _NOW,
            "vol_level": "normal",
            "term_structure": "contango",
            "trajectory": "stable",
            "trend": "bull",
            "state_hmm": 0,
            "state_posterior": [0.8, 0.15, 0.05],
            "confidence": 0.8,
            "transitioned": False,
            "death_cross": False,
            "vix_elevated": False,
        },
        "execution_context_update": {
            **env,
            "bar_close_ts": _NOW,
            "is_stressed_intraday": False,
            "vix_spot": "18.5000",
            "spx_1min_return": "0.000123",
        },
        "hypothesis_proposal": {
            **env,
            "hypothesis_id": "hyp_20260501_001",
            "title": "Bull put spread on elevated-vol dip",
            "description": "Sell OTM put spread when VIX spikes > 25 in bull regime.",
            "sleeve_id": "A",
            "signal_family": "premium_collection",
            "lookback_set": [10, 20, 40],
            "ensemble_method": "equal_weight",
            "entry_conditions": {"vix_gt": 25, "trend": "bull"},
            "exit_conditions": {"max_dte": 21, "profit_target_pct": 0.5},
            "uw_filter_only_confirmed": True,
            "multi_lookback_confirmed": True,
        },
        "hypothesis_retracted": {
            **env,
            "hypothesis_id": "hyp_20260501_001",
            "retraction_reason": "Signal failed OOS gate — Sharpe < 0.3",
            "retracted_at": _NOW,
        },
        "candidate_signal_batch": {
            **env,
            "scan_date": "2026-05-01",
            "scan_run_id": _UUID,
            "regime_snapshot": {
                "vol_level": "normal",
                "term_structure": "contango",
                "trajectory": "stable",
                "trend": "bull",
                "state_hmm": 0,
                "confidence": 0.8,
            },
            "candidates": [
                {
                    "signal_id": "sig_001",
                    "sleeve_id": "A",
                    "underlying": "SPY",
                    "strategy_type": "credit_spread",
                    "expected_ev_per_dollar": "0.0800",
                    "p_win_base": "0.6500",
                    "ensemble_score": "12.3500",
                    "rank": 1,
                }
            ],
        },
        "signal_library_update": {
            **env,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "previous_status": "candidate",
            "new_status": "validated",
            "reason": "Passed all 8 validation gates",
        },
        "trade_approval": {
            **env,
            "trade_id": _TRADE_UUID,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "underlying": "SPY",
            "strategy_type": "credit_spread",
            "legs": [
                {
                    "symbol": "SPY",
                    "sec_type": "OPT",
                    "expiry": "20260620",
                    "right": "P",
                    "strike": "540.0000",
                    "action": "SELL",
                    "ratio": 1,
                },
                {
                    "symbol": "SPY",
                    "sec_type": "OPT",
                    "expiry": "20260620",
                    "right": "P",
                    "strike": "535.0000",
                    "action": "BUY",
                    "ratio": 1,
                },
            ],
            "action": "sell",
            "quantity": 1,
            "limit_price": "1.5000",
            "currency": "USD",
            "ev_per_dollar": "0.0800",
            "p_win_haircut": "0.6000",
            "kelly_fraction_used": "0.1000",
            "regime_snapshot": {
                "vol_level": "normal",
                "trend": "bull",
                "state_hmm": 0,
                "death_cross": False,
                "vix_elevated": False,
            },
            "sizing_scalar_applied": "1.0000",
            "approved_at": _NOW,
        },
        "trade_rejection": {
            **env,
            "no_trade_id": _NO_TRADE_UUID,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "underlying": "SPY",
            "gate_failed": "gate_4_ev",
            "rejection_reason": "EV per dollar 0.04 < required 0.05",
            "candidate_ev_per_dollar": "0.0400",
            "rejected_at": _NOW,
        },
        "no_trade_logged": {
            **env,
            "no_trade_id": _NO_TRADE_UUID,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "underlying": "SPY",
            "gate_failed": "gate_4_ev",
            "rejected_at": _NOW,
        },
        "fill_report": {
            **env,
            "trade_id": _TRADE_UUID,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "underlying": "SPY",
            "broker_order_id": "12345",
            "fill_price": "1.4800",
            "fill_quantity": 1,
            "limit_price": "1.5000",
            "slippage_dollars": "-0.0200",
            "fill_status": "filled",
            "fill_exchange_ts": _NOW,
        },
        "order_rejected": {
            **env,
            "trade_id": _TRADE_UUID,
            "signal_id": "sig_001",
            "underlying": "SPY",
            "broker_order_id": "12345",
            "ibkr_error_code": 201,
            "ibkr_error_msg": "Order rejected by IBKR: price out of range",
            "rejected_at": _NOW,
        },
        "position_delta": {
            **env,
            "trade_id": _TRADE_UUID,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "underlying": "SPY",
            "delta_type": "filled",
            "new_status": "filled",
            "event_ts": _NOW,
        },
        "slippage_report": {
            **env,
            "trade_id": _TRADE_UUID,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "underlying": "SPY",
            "broker_order_id": "12345",
            "fill_price": "1.4800",
            "expected_mid": "1.5000",
            "slippage_per_combo": "-0.0200",
            "slippage_pct": "-0.0133",
            "quantity": 1,
            "fill_exchange_ts": _NOW,
        },
        "decay_alert": {
            **env,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "detector": "rolling_sharpe_63d",
            "severity": "warning",
            "alert_date": "2026-05-01",
            "description": "63-day rolling Sharpe dropped below 0.3",
        },
        "reconciliation_report": {
            **env,
            "report_date": "2026-05-01",
            "report_ts": _NOW,
            "reconciliation_status": "clean",
            "positions_matched": 5,
            "positions_divergent": 0,
            "total_positions": 5,
            "total_pnl_internal": "1250.00",
            "total_pnl_broker": "1250.00",
        },
        "cemetery_entry": {
            **env,
            "signal_id": "sig_001",
            "sleeve_id": "A",
            "retirement_date": "2026-05-01",
            "retirement_reason": "63-day Sharpe < 0.0 for 21 consecutive trading days",
            "moratorium_until_date": "2027-06-01",
            "triggering_detector": "rolling_sharpe_63d",
            "s3_certificate_path": "s3://optionsr-cemetery/sig_001/death_certificate.json",
        },
        "agent_health_report": {
            **env,
            "agent_id": "orchestrator",
            "overall_status": "ok",
            "report_date": "2026-05-01",
            "report_hour_utc": 14,
        },
    }
    return samples[message_type]


# All 21 schema message types
ALL_SCHEMAS = [
    "heartbeat",
    "schedule_tick",
    "circuit_breaker_set",
    "allocation_update",
    "regime_update",
    "execution_context_update",
    "hypothesis_proposal",
    "hypothesis_retracted",
    "candidate_signal_batch",
    "signal_library_update",
    "trade_approval",
    "trade_rejection",
    "no_trade_logged",
    "fill_report",
    "order_rejected",
    "position_delta",
    "slippage_report",
    "decay_alert",
    "reconciliation_report",
    "cemetery_entry",
    "agent_health_report",
]

assert len(ALL_SCHEMAS) == 21, f"Expected 21 schemas, got {len(ALL_SCHEMAS)}"

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def pg_url_async() -> str:
    return _async_url(_PG_URL_RAW)


@pytest.fixture(scope="session")
def pg_url_sync() -> str:
    return _sync_url(_PG_URL_RAW)


@pytest_asyncio.fixture
async def asyncpg_pool():
    """Per-test asyncpg connection pool."""
    raw = _async_url(_PG_URL_RAW).replace("postgresql+asyncpg://", "postgresql://")
    pool = await asyncpg.create_pool(raw, min_size=1, max_size=3)
    yield pool
    await pool.close()


@pytest_asyncio.fixture
async def clean_asyncpg_pool():
    """asyncpg pool with clean outbox state (for isolation-sensitive tests)."""
    raw = _async_url(_PG_URL_RAW).replace("postgresql+asyncpg://", "postgresql://")
    pool = await asyncpg.create_pool(raw, min_size=1, max_size=3)
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE agent_outbox RESTART IDENTITY CASCADE")
        await conn.execute("TRUNCATE agent_dead_letter RESTART IDENTITY CASCADE")
    yield pool
    await pool.close()


@pytest.fixture(scope="session")
def schema_loader():
    """SchemaLoader instance with all 21 Quant-C schemas."""
    from optionsr_agent.schema_loader import SchemaLoader

    loader = SchemaLoader()
    return loader


# ---------------------------------------------------------------------------
# Test: SchemaLoader knows all 21 schemas
# ---------------------------------------------------------------------------


def test_schema_loader_knows_all_21(schema_loader):
    """SchemaLoader registers exactly 21 schemas from the schemas directory."""
    known = schema_loader.known_schemas()
    known_types = {msg_type for msg_type, _ in known}
    for schema_name in ALL_SCHEMAS:
        assert schema_name in known_types, (
            f"Schema '{schema_name}' not found in SchemaLoader. " f"Known: {sorted(known_types)}"
        )
    assert len(known) == 21, f"Expected 21 schemas in loader, got {len(known)}: {known}"


# ---------------------------------------------------------------------------
# Test: All 21 schemas validate with SchemaLoader
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("message_type", ALL_SCHEMAS)
def test_schema_validates_valid_payload(schema_loader, message_type):
    """Valid sample payload passes SchemaLoader.validate() for each schema."""
    payload = _sample(message_type)
    # Should not raise
    schema_loader.validate(message_type, payload, schema_version=1)


@pytest.mark.parametrize("message_type", ALL_SCHEMAS)
def test_schema_rejects_empty_payload(schema_loader, message_type):
    """Empty dict payload is rejected by every schema."""
    from optionsr_agent.exceptions import ContractValidationError

    with pytest.raises(ContractValidationError):
        schema_loader.validate(message_type, {}, schema_version=1)


def test_schema_rejects_unknown_additional_property(schema_loader):
    """additionalProperties: false — unknown field is rejected."""
    from optionsr_agent.exceptions import ContractValidationError

    payload = _sample("heartbeat")
    payload["unknown_extra_field"] = "should_fail"
    with pytest.raises(ContractValidationError):
        schema_loader.validate("heartbeat", payload, schema_version=1)


# ---------------------------------------------------------------------------
# Test: Round-trip — write to outbox, read back
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("message_type", ALL_SCHEMAS)
async def test_outbox_roundtrip(asyncpg_pool, schema_loader, message_type):
    """Each schema payload can be written to agent_outbox and read back intact."""
    from optionsr_agent.outbox import OutboxClient

    client = OutboxClient(
        pool=asyncpg_pool,
        agent_from="test_sender",
        schema_loader=schema_loader,
    )

    payload = _sample(message_type)
    trace = uuid.uuid4()
    dedup = f"rt:{message_type}:{trace}"

    msg_id = await client.publish(
        agent_to="test_receiver",
        message_type=message_type,
        payload=payload,
        trace_id=trace,
        schema_version=1,
        dedup_key=dedup,
    )
    assert (
        msg_id is not None
    ), f"publish() returned None for {message_type} — dedup conflict unexpected"
    assert isinstance(msg_id, int) and msg_id > 0

    # Read back from DB and verify
    async with asyncpg_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT agent_from, agent_to, message_type, schema_version, payload, "
            "       trace_id, dedup_key, retry_count "
            "FROM agent_outbox WHERE id = $1",
            msg_id,
        )
    assert row is not None, f"Row {msg_id} not found in agent_outbox"
    assert row["agent_from"] == "test_sender"
    assert row["agent_to"] == "test_receiver"
    assert row["message_type"] == message_type
    assert row["schema_version"] == 1
    assert row["retry_count"] == 0

    # Payload round-trip
    stored_payload = (
        json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
    )
    assert (
        stored_payload == payload
    ), f"Payload mismatch for {message_type}: stored={stored_payload!r}"

    # trace_id round-trip (Postgres UUID → uuid.UUID)
    stored_trace = row["trace_id"]
    if isinstance(stored_trace, str):
        stored_trace = uuid.UUID(stored_trace)
    assert stored_trace == trace

    # dedup_key stored correctly
    assert row["dedup_key"] == dedup


# ---------------------------------------------------------------------------
# Test: dedup_key uniqueness
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dedup_key_uniqueness(asyncpg_pool, schema_loader):
    """Second insert with same dedup_key returns None (silently dropped)."""
    from optionsr_agent.outbox import OutboxClient

    client = OutboxClient(
        pool=asyncpg_pool,
        agent_from="dedup_test",
        schema_loader=schema_loader,
    )

    dedup = f"dedup:test:{uuid.uuid4()}"
    payload = _sample("heartbeat")
    trace = uuid.uuid4()

    first_id = await client.publish(
        agent_to="monitor",
        message_type="heartbeat",
        payload=payload,
        trace_id=trace,
        schema_version=1,
        dedup_key=dedup,
    )
    assert first_id is not None

    second_id = await client.publish(
        agent_to="monitor",
        message_type="heartbeat",
        payload=payload,
        trace_id=uuid.uuid4(),  # different trace, same dedup_key
        schema_version=1,
        dedup_key=dedup,
    )
    assert second_id is None, f"Expected None for duplicate dedup_key, got {second_id}"


# ---------------------------------------------------------------------------
# Test: Backpressure query
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_backpressure_count_query(clean_asyncpg_pool):
    """Insert 1001 rows for agent_to='risk_bp_test'; verify count >= 1001."""
    rows_to_insert = 1001
    agent_to = "risk_bp_test"

    async with clean_asyncpg_pool.acquire() as conn:
        # Insert 1001 rows without dedup_key (all pending)
        for _i in range(rows_to_insert):
            await conn.execute(
                """INSERT INTO agent_outbox
                   (agent_from, agent_to, message_type, schema_version, payload, trace_id)
                   VALUES ('backpressure_test', $1, 'heartbeat', 1, '{"test":true}'::jsonb, $2)""",
                agent_to,
                uuid.uuid4(),
            )

        # Backpressure query from Quant-C design doc §2
        count = await conn.fetchval(
            """SELECT COUNT(*) FROM agent_outbox
               WHERE agent_to = $1
                 AND processed_at IS NULL
                 AND failed_at IS NULL""",
            agent_to,
        )

    assert (
        count >= rows_to_insert
    ), f"Expected >= {rows_to_insert} pending rows for '{agent_to}', got {count}"


# ---------------------------------------------------------------------------
# Test: Partial indexes exist on Postgres
# ---------------------------------------------------------------------------


def test_partial_indexes_exist_on_postgres(pg_url_sync):
    """Verify idx_agent_outbox_dedup and idx_agent_outbox_to_pending are partial."""
    engine = sa.create_engine(pg_url_sync, echo=False)
    with engine.connect() as conn:
        result = conn.execute(
            text("""
            SELECT indexname, indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'agent_outbox'
              AND indexname IN (
                  'idx_agent_outbox_dedup',
                  'idx_agent_outbox_to_pending',
                  'idx_agent_outbox_from_pending'
              )
        """)
        )
        rows = {row[0]: row[1] for row in result}

    assert "idx_agent_outbox_dedup" in rows, "idx_agent_outbox_dedup not found in pg_indexes"
    assert (
        "WHERE" in rows["idx_agent_outbox_dedup"]
    ), "idx_agent_outbox_dedup is not a partial index (missing WHERE clause)"
    assert "dedup_key IS NOT NULL" in rows["idx_agent_outbox_dedup"]

    assert (
        "idx_agent_outbox_to_pending" in rows
    ), "idx_agent_outbox_to_pending not found in pg_indexes"
    assert (
        "WHERE" in rows["idx_agent_outbox_to_pending"]
    ), "idx_agent_outbox_to_pending is not a partial index (missing WHERE clause)"
    assert "processed_at IS NULL" in rows["idx_agent_outbox_to_pending"]

    assert (
        "idx_agent_outbox_from_pending" in rows
    ), "idx_agent_outbox_from_pending not found in pg_indexes"
    assert "WHERE" in rows["idx_agent_outbox_from_pending"]


# ---------------------------------------------------------------------------
# Test: UUID columns accept valid UUID4
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_uuid_column_accepts_uuid4(asyncpg_pool):
    """UUID4 values are accepted by trace_id column."""
    test_uuid = uuid.uuid4()
    async with asyncpg_pool.acquire() as conn:
        row_id = await conn.fetchval(
            """INSERT INTO agent_outbox
               (agent_from, agent_to, message_type, schema_version, payload, trace_id)
               VALUES ('uuid_test', 'receiver', 'heartbeat', 1, '{"ok":true}'::jsonb, $1)
               RETURNING id""",
            test_uuid,
        )
        row = await conn.fetchrow("SELECT trace_id FROM agent_outbox WHERE id = $1", row_id)
    assert row["trace_id"] == test_uuid


# ---------------------------------------------------------------------------
# Test: CHECK constraints reject invalid enum values
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_check_constraint_rejects_invalid_vol_level(asyncpg_pool):
    """regime_history.vol_level CHECK constraint rejects unknown values."""
    import asyncpg as _asyncpg

    async with asyncpg_pool.acquire() as conn:
        with pytest.raises(_asyncpg.exceptions.CheckViolationError):
            await conn.execute(
                """INSERT INTO regime_history
                   (as_of_date, as_of_ts, classification_type, state_hmm, state_posterior,
                    confidence, vol_level, term_structure, trajectory, trend, trace_id,
                    transitioned, death_cross, vix_elevated)
                   VALUES ('2026-05-01', NOW(), 'daily', 1, '[0.8,0.1,0.1]'::jsonb,
                           0.8, 'INVALID', 'contango', 'stable', 'bull', $1,
                           false, false, false)""",
                uuid.uuid4(),
            )


@pytest.mark.asyncio
async def test_check_constraint_rejects_invalid_circuit_action(asyncpg_pool):
    """circuit_breaker_state.action CHECK constraint rejects unknown values."""
    import asyncpg as _asyncpg

    async with asyncpg_pool.acquire() as conn:
        with pytest.raises(_asyncpg.exceptions.CheckViolationError):
            await conn.execute(
                """INSERT INTO circuit_breaker_state
                   (scope, status, action)
                   VALUES ('global', 'closed', 'EXPLODE')""",
            )
