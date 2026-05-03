"""Shared fixtures for Execution Agent tests.

Uses fakeredis for all Redis operations and an in-memory MockBroker for
broker-side state. No real Postgres or Redis is required for unit tests.
"""

from __future__ import annotations

import os
import sys

# Ensure tests/ is on sys.path so sibling modules (factories) are importable.
_tests_dir = os.path.dirname(os.path.abspath(__file__))
if _tests_dir not in sys.path:
    sys.path.insert(0, _tests_dir)

import asyncio  # noqa: E402

import fakeredis.aioredis  # type: ignore[import-untyped]  # noqa: E402
import pytest  # noqa: E402
from execution.broker import MockBroker  # noqa: E402
from execution.policies import ExecutionSettings  # noqa: E402
from optionsr_agent.config import AgentConfig, Environment  # noqa: E402
from optionsr_agent.redis_client import RedisClient  # noqa: E402

# ---------------------------------------------------------------------------
# Event loop scope (pytest-asyncio 0.23+)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def event_loop_policy() -> asyncio.DefaultEventLoopPolicy:
    return asyncio.DefaultEventLoopPolicy()


# ---------------------------------------------------------------------------
# Redis
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_redis_instance() -> fakeredis.aioredis.FakeRedis:
    """Create a fresh in-memory fakeredis instance."""
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture
def redis_client(fake_redis_instance: fakeredis.aioredis.FakeRedis) -> RedisClient:
    """Create a RedisClient wrapping fakeredis."""
    return RedisClient(redis_instance=fake_redis_instance)


# ---------------------------------------------------------------------------
# Config / Settings
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_config() -> AgentConfig:
    """Minimal dev AgentConfig for the Execution Agent."""
    return AgentConfig(
        agent_name="execution",
        env=Environment.dev,
        port=8006,
        heartbeat_ttl_s=30,
        heartbeat_interval_s=10,
        build_version="0.1.0",
    )


@pytest.fixture
def execution_settings() -> ExecutionSettings:
    """ExecutionSettings tuned for fast unit tests."""
    return ExecutionSettings(
        broker_mode="mock",
        default_order_type="LMT",
        midpoint_price_tolerance_pct=0.20,
        partial_fill_cancel_after_s=1,  # short for tests
        order_submission_timeout_s=2,
        drain_batch_size=10,
        drain_interval_s=0.05,
        slippage_window_size=50,
    )


# ---------------------------------------------------------------------------
# Broker
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_broker() -> MockBroker:
    """A fresh MockBroker for each test."""
    return MockBroker()
