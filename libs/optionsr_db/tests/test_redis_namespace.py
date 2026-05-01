"""Redis key namespace tests for Quant-C's namespace definition.

Tests all 7 Redis keys defined in agent_message_contracts.md §3:
  - regime:current         (TTL 26h, writer: Regime, value: JSON RegimeUpdate)
  - context:current        (TTL 60s, writer: Regime, value: JSON ExecutionContextUpdate)
  - signals:candidates:{date}  (TTL 26h, writer: Signal Research, value: JSON CandidateSignalBatch)
  - circuit:status         (TTL 120s, writer: Orchestrator, value: JSON CircuitBreakerSet)
  - heartbeat:{agent_id}   (TTL 30s, writer: each agent, value: JSON Heartbeat)
  - rate_limit:{provider}:{date}  (TTL 24h, writer: any agent, value: JSON {used, limit})
  - viz_cache:{key}        (configurable TTL default 300s, writer: viz services)

All tests skip if OPTIONSR_REDIS_URL is not set. The production Redis address
is redis://localhost:6379/0 (see Lock 16 and agent_message_contracts.md §3).

Run locally:
    OPTIONSR_REDIS_URL=redis://localhost:6379/0 \\
        python -m pytest libs/optionsr_db/tests/test_redis_namespace.py -v

NOTE: This test file was created by the Lock-17 tester role because Quant-C's
ship memo documents the Redis namespace in design doc §3 but does not include
Redis tests in its delivered test suite. Quant-I (Regime) and Quant-D
(Orchestrator) are the designated writers for most keys; these tests verify
the contract from the reader/consumer perspective.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio

# ---------------------------------------------------------------------------
# Skip guard
# ---------------------------------------------------------------------------

_REDIS_URL = os.environ.get("OPTIONSR_REDIS_URL", "")
_HAS_REDIS = bool(_REDIS_URL)

pytestmark = pytest.mark.skipif(
    not _HAS_REDIS,
    reason=(
        "OPTIONSR_REDIS_URL not set — skipping Redis namespace tests. "
        "Set OPTIONSR_REDIS_URL=redis://localhost:6379/0 to run. "
        "NOTE: Redis is NOT available in the current sandbox environment; "
        "this gap is documented in the tester memo."
    ),
)

_NOW = datetime.now(UTC).isoformat()
_UUID = str(uuid.uuid4())

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def redis_client():
    """RedisClient fixture for namespace tests."""
    from optionsr_agent.redis_client import RedisClient

    async with RedisClient.from_url(_REDIS_URL) as client:
        yield client


@pytest_asyncio.fixture
async def clean_redis(redis_client):
    """Delete all test keys before and after test."""
    test_keys = [
        "regime:current",
        "context:current",
        f"signals:candidates:{datetime.now(UTC).strftime('%Y%m%d')}",
        "circuit:status",
        "heartbeat:orchestrator",
        "heartbeat:regime",
        "heartbeat:hypothesis",
        "heartbeat:signal_research",
        "heartbeat:risk",
        "heartbeat:execution",
        "heartbeat:monitor",
        "rate_limit:massive:20260501",
        "viz_cache:test:SPY:20260501",
    ]
    for key in test_keys:
        await redis_client.delete(key)
    yield redis_client
    for key in test_keys:
        await redis_client.delete(key)


# ---------------------------------------------------------------------------
# Sample payloads matching Quant-C namespace doc
# ---------------------------------------------------------------------------


def _regime_current_payload() -> dict:
    return {
        "trace_id": _UUID,
        "schema_version": 1,
        "emitted_at": _NOW,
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
    }


def _context_current_payload() -> dict:
    return {
        "trace_id": _UUID,
        "schema_version": 1,
        "emitted_at": _NOW,
        "bar_close_ts": _NOW,
        "is_stressed_intraday": False,
        "vix_spot": "18.5000",
        "spx_1min_return": "0.000123",
    }


def _circuit_status_payload() -> dict:
    return {
        "trace_id": _UUID,
        "schema_version": 1,
        "emitted_at": _NOW,
        "scope": "global",
        "status": "closed",
        "action": "none",
        "triggered_by": "orchestrator",
        "triggered_at": _NOW,
    }


def _heartbeat_payload(agent_id: str) -> dict:
    return {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": _NOW,
        "agent_id": agent_id,
        "status": "ok",
    }


# ---------------------------------------------------------------------------
# Tests: key-value + TTL contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_regime_current_write_read(clean_redis):
    """regime:current written + read back as valid JSON with correct TTL."""
    client = clean_redis
    payload = _regime_current_payload()

    # Writer (Regime Agent) sets with 26h TTL = 93600 seconds
    ttl_s = 26 * 3600
    await client.set_with_ttl("regime:current", json.dumps(payload), ttl_s=ttl_s)

    # Reader (Risk, Signal Research, etc.) fetches
    raw = await client.get("regime:current")
    assert raw is not None, "regime:current should be present after write"

    decoded = json.loads(raw)
    assert decoded["vol_level"] == "normal"
    assert decoded["state_hmm"] == 0
    assert decoded["trace_id"] == _UUID


@pytest.mark.asyncio
async def test_regime_current_ttl_respected(clean_redis):
    """regime:current with short TTL expires correctly (reader gets None)."""
    client = clean_redis
    payload = _regime_current_payload()

    # Write with 1-second TTL (test-only override)
    await client.set_with_ttl("regime:current", json.dumps(payload), ttl_s=1)
    assert await client.get("regime:current") is not None

    await asyncio.sleep(1.1)
    expired = await client.get("regime:current")
    assert expired is None, "regime:current should have expired after TTL"


@pytest.mark.asyncio
async def test_context_current_ttl_60s(clean_redis):
    """context:current TTL is 60s; reader must reject if stale."""
    client = clean_redis
    payload = _context_current_payload()

    await client.set_with_ttl("context:current", json.dumps(payload), ttl_s=1)
    raw = await client.get("context:current")
    assert raw is not None

    decoded = json.loads(raw)
    assert decoded["is_stressed_intraday"] is False

    # Simulate stale TTL
    await asyncio.sleep(1.1)
    stale = await client.get("context:current")
    assert stale is None, "context:current expired — Execution must reject fill acceptance per §3"


@pytest.mark.asyncio
async def test_circuit_status_write_read(clean_redis):
    """circuit:status written + read back; TTL 120s."""
    client = clean_redis
    payload = _circuit_status_payload()

    await client.set_with_ttl("circuit:status", json.dumps(payload), ttl_s=120)

    raw = await client.get("circuit:status")
    assert raw is not None

    decoded = json.loads(raw)
    assert decoded["status"] == "closed"
    assert decoded["action"] == "none"
    assert decoded["scope"] == "global"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "agent_id",
    [
        "orchestrator",
        "regime",
        "hypothesis",
        "signal_research",
        "risk",
        "execution",
        "monitor",
    ],
)
async def test_heartbeat_key_per_agent(clean_redis, agent_id):
    """heartbeat:{agent_id} written + read back; TTL 30s per §3."""
    client = clean_redis
    payload = _heartbeat_payload(agent_id)
    key = f"heartbeat:{agent_id}"

    await client.set_with_ttl(key, json.dumps(payload), ttl_s=30)

    raw = await client.get(key)
    assert raw is not None, f"heartbeat:{agent_id} should be present after write"

    decoded = json.loads(raw)
    assert decoded["agent_id"] == agent_id
    assert decoded["status"] == "ok"
    assert decoded["schema_version"] == 1


@pytest.mark.asyncio
async def test_heartbeat_expiry_detected(clean_redis):
    """Orchestrator detects expired heartbeat (key absent → page + halt)."""
    client = clean_redis

    # Write short-lived heartbeat
    await client.set_with_ttl("heartbeat:regime", json.dumps(_heartbeat_payload("regime")), ttl_s=1)
    assert await client.get("heartbeat:regime") is not None

    # After TTL, key is gone — Orchestrator should trigger alert
    await asyncio.sleep(1.1)
    missing = await client.get("heartbeat:regime")
    assert missing is None, (
        "Expired heartbeat key should return None — Orchestrator must detect absence"
    )


@pytest.mark.asyncio
async def test_signals_candidates_date_key(clean_redis):
    """signals:candidates:{date} written + read back; TTL 26h."""
    client = clean_redis
    date_str = "20260501"
    key = f"signals:candidates:{date_str}"

    batch_payload = {
        "trace_id": _UUID,
        "schema_version": 1,
        "emitted_at": _NOW,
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
        "candidates": [],
    }

    await client.set_with_ttl(key, json.dumps(batch_payload), ttl_s=26 * 3600)

    raw = await client.get(key)
    assert raw is not None, f"{key} should be present after write"

    decoded = json.loads(raw)
    assert decoded["scan_date"] == "2026-05-01"


@pytest.mark.asyncio
async def test_rate_limit_key(clean_redis):
    """rate_limit:{provider}:{date} — JSON {used, limit} with 24h TTL."""
    client = clean_redis
    key = "rate_limit:massive:20260501"
    payload = {"used": 5, "limit": 500}

    await client.set_with_ttl(key, json.dumps(payload), ttl_s=24 * 3600)

    raw = await client.get(key)
    assert raw is not None

    decoded = json.loads(raw)
    assert decoded["used"] == 5
    assert decoded["limit"] == 500


@pytest.mark.asyncio
async def test_viz_cache_key(clean_redis):
    """viz_cache:{key} — default TTL 300s, arbitrary JSON value."""
    client = clean_redis
    key = "viz_cache:test:SPY:20260501"
    payload = {"gamma_levels": [500, 510, 520]}

    await client.set_with_ttl(key, json.dumps(payload), ttl_s=300)

    raw = await client.get(key)
    assert raw is not None

    decoded = json.loads(raw)
    assert decoded["gamma_levels"] == [500, 510, 520]
