"""Tests for RedisClient — set_with_ttl, get, pub/sub via fakeredis."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from optionsr_agent.redis_client import RedisClient


@pytest.mark.asyncio
async def test_set_with_ttl_stores_value(fake_redis: RedisClient) -> None:
    """set_with_ttl stores a value retrievable via get."""
    await fake_redis.set_with_ttl("foo", "bar", ttl_s=60)
    val = await fake_redis.get("foo")
    assert val == "bar"


@pytest.mark.asyncio
async def test_get_returns_none_for_missing_key(fake_redis: RedisClient) -> None:
    """get() returns None for a key that was never set."""
    val = await fake_redis.get("nonexistent-key-xyz")
    assert val is None


@pytest.mark.asyncio
async def test_get_with_default_returns_default_when_missing(fake_redis: RedisClient) -> None:
    """get_with_default() falls back to the provided default."""
    val = await fake_redis.get_with_default("missing-key", default="fallback")
    assert val == "fallback"


@pytest.mark.asyncio
async def test_get_with_default_returns_actual_value_when_present(
    fake_redis: RedisClient,
) -> None:
    """get_with_default() returns the stored value when the key exists."""
    await fake_redis.set_with_ttl("existing", "real-value", ttl_s=60)
    val = await fake_redis.get_with_default("existing", default="fallback")
    assert val == "real-value"


@pytest.mark.asyncio
async def test_overwrite_key(fake_redis: RedisClient) -> None:
    """Writing to an existing key replaces the old value."""
    await fake_redis.set_with_ttl("key", "v1", ttl_s=60)
    await fake_redis.set_with_ttl("key", "v2", ttl_s=60)
    val = await fake_redis.get("key")
    assert val == "v2"


@pytest.mark.asyncio
async def test_delete_removes_key(fake_redis: RedisClient) -> None:
    """delete() removes a key; subsequent get returns None."""
    await fake_redis.set_with_ttl("to-delete", "value", ttl_s=60)
    deleted = await fake_redis.delete("to-delete")
    assert deleted == 1
    val = await fake_redis.get("to-delete")
    assert val is None


@pytest.mark.asyncio
async def test_delete_nonexistent_key_returns_zero(fake_redis: RedisClient) -> None:
    """delete() on a non-existent key returns 0."""
    result = await fake_redis.delete("never-existed")
    assert result == 0


# ---------------------------------------------------------------------------
# Pub/Sub roundtrip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pubsub_roundtrip(fake_redis: RedisClient) -> None:
    """Messages published to a channel are received by the subscriber."""
    received: list[str] = []
    stop = asyncio.Event()

    async def handler(channel: str, message: str) -> None:
        received.append(message)
        stop.set()

    # Start subscriber in background
    sub_task = asyncio.create_task(fake_redis.subscribe("test-channel", handler, stop_event=stop))

    # Give subscriber time to connect
    await asyncio.sleep(0.05)

    # Publish
    await fake_redis.publish("test-channel", "hello-world")

    # Wait for message to arrive (with timeout)
    await asyncio.wait_for(stop.wait(), timeout=2.0)
    await sub_task

    assert len(received) == 1
    assert received[0] == "hello-world"


@pytest.mark.asyncio
async def test_pubsub_dict_payload_serialised(fake_redis: RedisClient) -> None:
    """publish() with a dict payload JSON-serialises it automatically."""
    received: list[str] = []
    stop = asyncio.Event()

    async def handler(channel: str, message: str) -> None:
        received.append(message)
        stop.set()

    sub_task = asyncio.create_task(fake_redis.subscribe("json-channel", handler, stop_event=stop))
    await asyncio.sleep(0.05)

    payload: dict[str, Any] = {"key": "value", "num": 42}
    await fake_redis.publish("json-channel", payload)

    await asyncio.wait_for(stop.wait(), timeout=2.0)
    await sub_task

    decoded = json.loads(received[0])
    assert decoded == payload


@pytest.mark.asyncio
async def test_subscribe_stops_on_event(fake_redis: RedisClient) -> None:
    """subscribe() exits cleanly when stop_event is set without any messages."""
    stop = asyncio.Event()

    async def noop_handler(channel: str, message: str) -> None:
        pass

    sub_task = asyncio.create_task(
        fake_redis.subscribe("quiet-channel", noop_handler, stop_event=stop)
    )

    await asyncio.sleep(0.05)
    stop.set()

    await asyncio.wait_for(sub_task, timeout=2.0)
    # No exception = success
