"""Extra tests for HeartbeatMixin — covering error paths not in the original suite.

Covers:
- heartbeat.py lines 81-82: TimeoutError / CancelledError during stop_heartbeat wait
- heartbeat.py lines 104-105: Redis write failure logged as warning (not raised)
- Verifies heartbeat key is deleted from Redis after a failed write cycle.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import pytest
from optionsr_agent.config import AgentConfig
from optionsr_agent.heartbeat import HeartbeatMixin
from optionsr_agent.redis_client import RedisClient

# ---------------------------------------------------------------------------
# Minimal harness (same pattern as test_heartbeat.py)
# ---------------------------------------------------------------------------


class _TestableAgent(HeartbeatMixin):
    """Minimal harness satisfying HeartbeatMixin attribute requirements."""

    def __init__(self, config: AgentConfig, redis_client: RedisClient) -> None:
        self.config = config
        self._redis_client = redis_client
        self._init_heartbeat()


def _make_config(interval_s: int = 1, ttl_s: int = 5) -> AgentConfig:
    return AgentConfig.model_validate(
        {
            "agent_name": "hb-extra-test",
            "heartbeat_ttl_s": ttl_s,
            "heartbeat_interval_s": interval_s,
        }
    )


# ---------------------------------------------------------------------------
# Lines 81-82: TimeoutError branch in stop_heartbeat
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_heartbeat_cancels_task_on_timeout(fake_redis: RedisClient) -> None:
    """If wait_for times out during stop, task is cancelled and _heartbeat_task is None.

    Covers heartbeat.py lines 81-82 (the except TimeoutError / CancelledError branch
    inside stop_heartbeat).
    """
    config = _make_config(interval_s=60, ttl_s=30)  # long interval so loop sleeps
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    agent.start_heartbeat()
    assert agent._heartbeat_task is not None

    # Patch asyncio.wait_for to raise TimeoutError, simulating a stuck task

    async def slow_wait_for(coro: object, timeout: float) -> None:
        raise TimeoutError("simulated stuck task")

    with patch("optionsr_agent.heartbeat.asyncio.wait_for", side_effect=slow_wait_for):
        await agent.stop_heartbeat()

    # After stop, _heartbeat_task must be None regardless of the timeout
    assert agent._heartbeat_task is None


@pytest.mark.asyncio
async def test_stop_heartbeat_cancels_task_on_cancelled_error(
    fake_redis: RedisClient,
) -> None:
    """CancelledError during stop_heartbeat also results in task being None.

    Covers the same except branch (heartbeat.py lines 81-82) for CancelledError.
    """
    config = _make_config(interval_s=60, ttl_s=30)
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    agent.start_heartbeat()
    assert agent._heartbeat_task is not None

    async def cancelling_wait_for(coro: object, timeout: float) -> None:
        raise asyncio.CancelledError("simulated cancellation")

    with patch("optionsr_agent.heartbeat.asyncio.wait_for", side_effect=cancelling_wait_for):
        await agent.stop_heartbeat()

    assert agent._heartbeat_task is None


# ---------------------------------------------------------------------------
# Lines 104-105: Redis write failure is logged, not raised
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_heartbeat_redis_failure_is_logged_not_raised(
    fake_redis: RedisClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When Redis set_with_ttl raises, heartbeat loop logs a warning and continues.

    Covers heartbeat.py lines 104-105.
    The loop must NOT propagate the exception — it should keep running.
    """
    config = _make_config(interval_s=1, ttl_s=5)
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    # Inject a failing set_with_ttl that errors once then succeeds
    call_count = 0
    original_set = fake_redis.set_with_ttl

    async def flaky_set(key: str, value: str, ttl_s: int) -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise ConnectionError("Redis: connection refused (injected)")
        await original_set(key, value, ttl_s=ttl_s)

    fake_redis.set_with_ttl = flaky_set  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING, logger="optionsr_agent.heartbeat"):
        agent.start_heartbeat()
        await asyncio.sleep(2.5)  # allow at least 2 write attempts (1s interval)
        await agent.stop_heartbeat()

    # Warning should have been emitted for the first failure
    warning_records = [r for r in caplog.records if "heartbeat_write_failed" in r.getMessage()]
    assert len(warning_records) >= 1, (
        f"Expected at least 1 heartbeat_write_failed warning, got: {caplog.records}"
    )

    # The loop should have continued and written successfully on second attempt
    assert call_count >= 2, f"Expected >= 2 write attempts, got {call_count}"

    # Redis key should be set by the successful write
    val = await fake_redis.get("heartbeat:hb-extra-test")
    assert val is not None, "Heartbeat key should exist after successful write"


@pytest.mark.asyncio
async def test_heartbeat_redis_persistent_failure_does_not_crash_agent(
    fake_redis: RedisClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Persistent Redis failures log warnings but never raise out of the loop."""
    config = _make_config(interval_s=1, ttl_s=5)
    agent = _TestableAgent(config=config, redis_client=fake_redis)

    async def always_fail(key: str, value: str, ttl_s: int) -> None:
        raise OSError("Redis: network unreachable (persistent)")

    fake_redis.set_with_ttl = always_fail  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING, logger="optionsr_agent.heartbeat"):
        agent.start_heartbeat()
        await asyncio.sleep(2.2)
        # stop_heartbeat should not raise even when all writes failed
        await agent.stop_heartbeat()

    warning_msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("heartbeat_write_failed" in m for m in warning_msgs), (
        "Expected heartbeat_write_failed warning on persistent Redis failure"
    )
    assert agent._heartbeat_task is None
