"""Tests for :mod:`regime.redis_writer`.

Covers:

- TTL is forwarded to ``RedisClient.set_with_ttl``.
- Payload is JSON-serialised deterministically (sort_keys, no spaces).
- Schema validation rejects malformed payloads before any write happens.
- Pub/sub publish dispatches to the correct channel.
- Constructor rejects non-positive TTL.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_agent.exceptions import ContractValidationError
from optionsr_agent.schema_loader import SchemaLoader
from regime.redis_writer import (
    CONTEXT_KEY,
    CONTEXT_PUBSUB_CHANNEL,
    REGIME_CONTEXT_MESSAGE_TYPE,
    RedisContextWriter,
)


@pytest.fixture()
def good_payload() -> dict[str, object]:
    """A schema-valid regime_context.v1 payload for happy-path tests."""
    return {
        "trace_id": "11111111-2222-3333-4444-555555555555",
        "schema_version": 1,
        "emitted_at": "2026-05-01T12:00:00+00:00",
        "snapshot_ts": "2026-05-01T12:00:00+00:00",
        "snapshot_kind": "rth_minute",
        "regime_label": "risk_on_high_vol",
        "prior_regime_label": None,
        "transitioned": False,
        "vol_level": "normal",
        "term_structure": "contango",
        "breadth_band": "expanding",
        "vix_spot": "18.00",
        "vvix_spot": "85.00",
        "es_level": "5000.00",
        "vix_term_slope": "1.5000",
        "breadth_ratio": "1.20",
        "rv_20d": "0.1500",
        "rv_60d": "0.1800",
        "spx_1min_return": "0.000100",
        "news_sentiment": "0.10",
        "is_stressed_intraday": False,
        "regime_override": None,
        "effective_sizing_scalar": "1.00",
        "halt_zero_dte": False,
        "allocation_overrides": {},
        "stress_reason": None,
    }


def test_constructor_rejects_zero_ttl() -> None:
    loader = SchemaLoader()
    with pytest.raises(ValueError, match="ttl_s must be positive"):
        RedisContextWriter(schema_loader=loader, ttl_s=0)


def test_constructor_rejects_negative_ttl() -> None:
    loader = SchemaLoader()
    with pytest.raises(ValueError):
        RedisContextWriter(schema_loader=loader, ttl_s=-5)


def test_ttl_property_reflects_init() -> None:
    loader = SchemaLoader()
    writer = RedisContextWriter(schema_loader=loader, ttl_s=180)
    assert writer.ttl_s == 180


@pytest.mark.asyncio
async def test_write_sets_key_with_correct_ttl(good_payload: dict[str, object]) -> None:
    loader = SchemaLoader()
    assert (REGIME_CONTEXT_MESSAGE_TYPE, 1) in loader.known_schemas()
    writer = RedisContextWriter(schema_loader=loader, ttl_s=300)
    redis = MagicMock()
    redis.set_with_ttl = AsyncMock(return_value=None)

    await writer.write(redis, good_payload)

    redis.set_with_ttl.assert_awaited_once()
    args, kwargs = redis.set_with_ttl.call_args
    assert args[0] == CONTEXT_KEY
    # Value must round-trip through json.loads.
    decoded = json.loads(args[1])
    assert decoded["regime_label"] == "risk_on_high_vol"
    assert kwargs["ttl_s"] == 300


@pytest.mark.asyncio
async def test_write_rejects_invalid_payload() -> None:
    loader = SchemaLoader()
    writer = RedisContextWriter(schema_loader=loader, ttl_s=300)
    redis = MagicMock()
    redis.set_with_ttl = AsyncMock(return_value=None)
    bad = {"regime_label": "not_a_real_label"}

    with pytest.raises(ContractValidationError):
        await writer.write(redis, bad)
    redis.set_with_ttl.assert_not_called()


@pytest.mark.asyncio
async def test_publish_dispatches_to_events_context(
    good_payload: dict[str, object],
) -> None:
    loader = SchemaLoader()
    writer = RedisContextWriter(schema_loader=loader, ttl_s=300)
    redis = MagicMock()
    redis.publish = AsyncMock(return_value=2)

    n = await writer.publish(redis, good_payload)

    assert n == 2
    redis.publish.assert_awaited_once_with(CONTEXT_PUBSUB_CHANNEL, good_payload)


@pytest.mark.asyncio
async def test_writer_uses_dedicated_regime_key_no_orchestrator_collision(
    good_payload: dict[str, object],
) -> None:
    """F-I-01: the Regime writer must NOT touch Orchestrator's ``context:current``.

    Pre-fix, Regime and Orchestrator both wrote to ``context:current`` with
    different schemas and different TTLs (300s vs 60s); whichever wrote
    last won and Execution's freshness check was masked. Post-fix the
    Regime writer owns its own ``regime:context:current`` key.
    """
    loader = SchemaLoader()
    writer = RedisContextWriter(schema_loader=loader, ttl_s=300)
    redis = MagicMock()
    redis.set_with_ttl = AsyncMock(return_value=None)

    await writer.write(redis, good_payload)

    written_key = redis.set_with_ttl.call_args.args[0]
    assert written_key == "regime:context:current"
    assert written_key != "context:current", (
        "Regime writer must not collide with Orchestrator's context:current"
    )


@pytest.mark.asyncio
async def test_publish_uses_dedicated_regime_channel_no_orchestrator_collision(
    good_payload: dict[str, object],
) -> None:
    """F-I-01: the Regime pub/sub channel must NOT collide with ``events.context``."""
    loader = SchemaLoader()
    writer = RedisContextWriter(schema_loader=loader, ttl_s=300)
    redis = MagicMock()
    redis.publish = AsyncMock(return_value=0)

    await writer.publish(redis, good_payload)

    channel = redis.publish.call_args.args[0]
    assert channel == "events.regime_context"
    assert channel != "events.context", (
        "Regime publish channel must not collide with Orchestrator's events.context"
    )


@pytest.mark.asyncio
async def test_write_uses_json_separators(good_payload: dict[str, object]) -> None:
    """Encoded JSON has no whitespace and keys are sorted."""
    loader = SchemaLoader()
    writer = RedisContextWriter(schema_loader=loader, ttl_s=300)
    redis = MagicMock()
    redis.set_with_ttl = AsyncMock(return_value=None)

    await writer.write(redis, good_payload)
    encoded = redis.set_with_ttl.call_args.args[1]
    assert ", " not in encoded
    assert ": " not in encoded
    # First key alphabetically should be 'allocation_overrides'.
    assert encoded.startswith('{"allocation_overrides"')
