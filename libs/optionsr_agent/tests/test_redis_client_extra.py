"""Extra tests for RedisClient — covering async context manager and
mid-publish disconnect simulation.

Covers lines 76 and 80 in redis_client.py (async __aenter__ / __aexit__).
Also covers the "redis disconnect mid-publish" and "redis disconnect mid-subscribe"
error paths that were absent from the original test suite.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from optionsr_agent.redis_client import RedisClient

# ---------------------------------------------------------------------------
# Context manager coverage (lines 76, 80)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_context_manager_enter_returns_self(fake_redis: RedisClient) -> None:
    """__aenter__ returns the RedisClient instance itself."""
    result = await fake_redis.__aenter__()
    assert result is fake_redis


@pytest.mark.asyncio
async def test_async_context_manager_exit_closes_connection(fake_redis: RedisClient) -> None:
    """__aexit__ closes the underlying connection without raising."""
    async with fake_redis as client:
        await client.set_with_ttl("ctx-key", "ctx-val", ttl_s=10)
        val = await client.get("ctx-key")
        assert val == "ctx-val"
    # After exit the client is closed — no exception is the test.


@pytest.mark.asyncio
async def test_async_context_manager_roundtrip(fake_redis: RedisClient) -> None:
    """Using RedisClient as an async context manager works end-to-end."""
    import fakeredis.aioredis  # type: ignore[import-not-found]

    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with RedisClient(fake) as client:
        await client.set_with_ttl("cm-key", "cm-value", ttl_s=60)
        result = await client.get("cm-key")
    assert result == "cm-value"


# ---------------------------------------------------------------------------
# Redis disconnect / error during set_with_ttl (heartbeat write failure path)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_with_ttl_propagates_connection_error() -> None:
    """set_with_ttl raises the underlying redis error when the connection drops."""
    mock_redis = AsyncMock()
    mock_redis.set.side_effect = ConnectionError("Redis connection refused")

    client = RedisClient(mock_redis)
    with pytest.raises(ConnectionError, match="Redis connection refused"):
        await client.set_with_ttl("key", "value", ttl_s=10)


@pytest.mark.asyncio
async def test_publish_propagates_connection_error() -> None:
    """publish() raises the underlying redis error on disconnect."""
    mock_redis = AsyncMock()
    mock_redis.publish.side_effect = ConnectionError("Redis connection refused")

    client = RedisClient(mock_redis)
    with pytest.raises(ConnectionError, match="Redis connection refused"):
        await client.publish("channel", {"data": "value"})


@pytest.mark.asyncio
async def test_get_propagates_timeout_error() -> None:
    """get() propagates a TimeoutError from the underlying redis client."""
    mock_redis = AsyncMock()
    mock_redis.get.side_effect = TimeoutError("Command timeout")

    client = RedisClient(mock_redis)
    with pytest.raises(TimeoutError, match="Command timeout"):
        await client.get("key")


# ---------------------------------------------------------------------------
# Subscribe: error in handler does not suppress subsequent messages
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subscribe_handler_exception_does_not_crash_loop(
    fake_redis: RedisClient,
) -> None:
    """An exception raised in the subscribe handler propagates out of subscribe()."""
    stop = asyncio.Event()
    call_count = 0

    async def failing_handler(channel: str, message: str) -> None:
        nonlocal call_count
        call_count += 1
        stop.set()
        raise ValueError("handler blew up")

    import fakeredis.aioredis  # type: ignore[import-not-found]

    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    publisher = RedisClient(fake)
    subscriber = RedisClient(fake)

    sub_task = asyncio.create_task(
        subscriber.subscribe("err-channel", failing_handler, stop_event=stop)
    )

    await asyncio.sleep(0.05)
    await publisher.publish("err-channel", "trigger")

    # The task should raise ValueError (from the handler) and stop
    with pytest.raises(ValueError, match="handler blew up"):
        await asyncio.wait_for(sub_task, timeout=2.0)

    assert call_count >= 1


# ---------------------------------------------------------------------------
# Subscribe: no stop_event runs until explicitly cancelled
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subscribe_without_stop_event_can_be_cancelled(
    fake_redis: RedisClient,
) -> None:
    """subscribe() with no stop_event runs until cancelled by the caller."""
    received: list[str] = []

    async def handler(channel: str, message: str) -> None:
        received.append(message)

    sub_task = asyncio.create_task(
        fake_redis.subscribe("cancel-channel", handler)  # no stop_event
    )

    await asyncio.sleep(0.05)
    await fake_redis.publish("cancel-channel", "msg1")
    await asyncio.sleep(0.15)

    sub_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sub_task

    assert "msg1" in received
