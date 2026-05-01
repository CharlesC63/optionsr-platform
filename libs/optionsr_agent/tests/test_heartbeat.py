"""Tests for HeartbeatMixin — Redis heartbeat writes and clean cancellation."""

from __future__ import annotations

import asyncio
import json

import pytest
from optionsr_agent.config import AgentConfig
from optionsr_agent.heartbeat import HeartbeatMixin
from optionsr_agent.redis_client import RedisClient

# ---------------------------------------------------------------------------
# Minimal concrete class that mixes in HeartbeatMixin
# ---------------------------------------------------------------------------


class _TestableAgent(HeartbeatMixin):
    """Minimal harness that satisfies HeartbeatMixin's attribute requirements."""

    def __init__(self, config: AgentConfig, redis_client: RedisClient) -> None:
        self.config = config
        self._redis_client = redis_client
        self._init_heartbeat()


def _make_config(interval_s: int = 1, ttl_s: int = 5) -> AgentConfig:
    return AgentConfig.model_validate(
        {
            "agent_name": "hb-test",
            "heartbeat_ttl_s": ttl_s,
            "heartbeat_interval_s": interval_s,
        }
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_heartbeat_writes_key_to_redis(fake_redis: RedisClient) -> None:
    """HeartbeatMixin writes 'heartbeat:{agent_name}' to Redis."""
    config = _make_config(interval_s=1, ttl_s=5)
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    agent.start_heartbeat()
    # Give it time to execute at least one write (interval=1s)
    await asyncio.sleep(1.2)
    await agent.stop_heartbeat()

    val = await fake_redis.get("heartbeat:hb-test")
    assert val is not None, "Expected heartbeat key to be set in Redis"


@pytest.mark.asyncio
async def test_heartbeat_value_is_valid_json(fake_redis: RedisClient) -> None:
    """Heartbeat value is a JSON object with expected keys."""
    config = _make_config(interval_s=1, ttl_s=5)
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    agent.start_heartbeat()
    await asyncio.sleep(1.2)
    await agent.stop_heartbeat()

    raw = await fake_redis.get("heartbeat:hb-test")
    assert raw is not None
    data = json.loads(raw)
    assert data["agent_id"] == "hb-test"
    assert data["status"] == "ok"
    # Heartbeat Redis cache uses ts_utc field (fast-path, not outbox schema)
    assert "ts_utc" in data or "emitted_at" in data


@pytest.mark.asyncio
async def test_heartbeat_cancels_cleanly(fake_redis: RedisClient) -> None:
    """stop_heartbeat() returns without raising even if called immediately."""
    config = _make_config(interval_s=10, ttl_s=30)
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    agent.start_heartbeat()
    # Stop immediately — should not raise
    await agent.stop_heartbeat()
    assert agent._heartbeat_task is None


@pytest.mark.asyncio
async def test_heartbeat_stop_when_not_started(fake_redis: RedisClient) -> None:
    """stop_heartbeat() is a no-op when the task was never started."""
    config = _make_config()
    agent = _TestableAgent(config=config, redis_client=fake_redis)
    # No start_heartbeat() — stop should still be safe
    await agent.stop_heartbeat()


@pytest.mark.asyncio
async def test_heartbeat_start_idempotent(fake_redis: RedisClient) -> None:
    """Calling start_heartbeat() twice does not spawn duplicate tasks."""
    config = _make_config(interval_s=10)
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    agent.start_heartbeat()
    task_first = agent._heartbeat_task
    agent.start_heartbeat()  # second call — should be a no-op
    task_second = agent._heartbeat_task

    assert task_first is task_second, "Second start should not replace the task"

    await agent.stop_heartbeat()


@pytest.mark.asyncio
async def test_heartbeat_writes_multiple_times(fake_redis: RedisClient) -> None:
    """HeartbeatMixin writes the key more than once over multiple intervals."""
    config = _make_config(interval_s=1, ttl_s=30)
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    write_count: list[int] = []
    original_set = fake_redis.set_with_ttl

    async def counting_set(key: str, value: str, ttl_s: int) -> None:
        if key.startswith("heartbeat:"):
            write_count.append(1)
        await original_set(key, value, ttl_s)

    fake_redis.set_with_ttl = counting_set  # type: ignore[method-assign]

    agent.start_heartbeat()
    await asyncio.sleep(2.5)
    await agent.stop_heartbeat()

    # Should have written at least twice in ~2.5 seconds with 1s interval
    assert len(write_count) >= 2, f"Expected >= 2 writes, got {len(write_count)}"
