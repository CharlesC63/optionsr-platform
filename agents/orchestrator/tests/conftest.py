"""Shared test fixtures for Orchestrator Agent tests."""

from __future__ import annotations

import datetime
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from optionsr_agent.config import AgentConfig, Environment
from orchestrator.allocation import AllocationEngine
from orchestrator.circuit_breakers import CircuitBreakerManager
from orchestrator.policies import OrchestratorSettings
from orchestrator.schedule import MarketScheduler

UTC = datetime.UTC
ET = ZoneInfo("America/New_York")


@pytest.fixture()
def orch_settings() -> OrchestratorSettings:
    """Default OrchestratorSettings with test-friendly values."""
    return OrchestratorSettings(
        daily_loss_hard_pct=0.02,
        weekly_loss_hard_pct=0.05,
        consecutive_rejects=5,
        ratchet_ev_threshold=0.10,
        agent_stale_multiplier=2.0,
        heartbeat_cadence_s=10,
        schedule_tick_interval_s=60,
        circuit_redis_ttl_s=120,
        context_redis_ttl_s=60,
        allocation_drain_batch_size=10,
        per_name_cap_pct=0.05,
        per_day_risk_cap_pct=0.02,
    )


@pytest.fixture()
def agent_config() -> AgentConfig:
    """Minimal AgentConfig for tests."""
    return AgentConfig(
        agent_name="orchestrator",
        postgres_url="postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr",
        redis_url="redis://127.0.0.1:6379/0",
        otel_endpoint="http://localhost:4318",
        env=Environment.dev,
    )


@pytest.fixture()
def breaker_manager(orch_settings: OrchestratorSettings) -> CircuitBreakerManager:
    """CircuitBreakerManager with default test settings."""
    return CircuitBreakerManager(orch_settings, initial_aum=10_000.0)


@pytest.fixture()
def allocation_engine(orch_settings: OrchestratorSettings) -> AllocationEngine:
    """AllocationEngine with default test settings."""
    return AllocationEngine(orch_settings)


@pytest.fixture()
def scheduler(orch_settings: OrchestratorSettings) -> MarketScheduler:
    """MarketScheduler with default test settings."""
    return MarketScheduler(orch_settings)


@pytest.fixture()
def trading_day_et() -> datetime.datetime:
    """A Monday at 10:00 AM ET — guaranteed RTH trading day."""
    return datetime.datetime(2026, 5, 4, 10, 0, 0, tzinfo=ET)


@pytest.fixture()
def trading_day_utc(trading_day_et: datetime.datetime) -> datetime.datetime:
    """The Monday 10:00 AM ET above converted to UTC."""
    return trading_day_et.astimezone(UTC)


@pytest.fixture()
def mock_redis() -> MagicMock:
    """A mock RedisClient."""
    redis = MagicMock()
    redis.set_with_ttl = AsyncMock(return_value=None)
    redis.get = AsyncMock(return_value=None)
    redis.publish = AsyncMock(return_value=1)
    return redis


@pytest.fixture()
def mock_outbox() -> MagicMock:
    """A mock OutboxClient."""
    outbox = MagicMock()
    outbox.publish = AsyncMock(return_value=1)
    outbox.drain = AsyncMock(return_value={"processed": 0, "failed": []})
    return outbox
