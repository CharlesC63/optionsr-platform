"""Shared test fixtures for the Signal Research Agent.

Pattern mirrors ``agents/risk/tests/conftest.py``:

- ``signal_research_settings`` — deterministic :class:`SignalResearchSettings`.
- ``agent_config``  — :class:`AgentConfig` with stub Postgres / Redis URLs.
- ``mock_pool``     — :class:`MagicMock` asyncpg pool with async-context-manager
  ``acquire`` returning a connection whose ``execute`` / ``fetchrow`` are
  :class:`AsyncMock`.
- ``mock_redis_client`` / ``mock_outbox`` — async mocks compatible with the
  agent's published methods.
- ``signal_research_agent`` — :class:`SignalResearchAgent` with all external
  deps mocked.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.redis_client import RedisClient
from signal_research.agent import SignalResearchAgent
from signal_research.harnesses import HarnessRequest
from signal_research.policies import SignalResearchSettings

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Settings + config
# ---------------------------------------------------------------------------


@pytest.fixture()
def signal_research_settings() -> SignalResearchSettings:
    """Settings with deterministic, test-friendly thresholds."""
    return SignalResearchSettings(
        min_n_trades_for_promotion=30,
        min_n_trades_for_live=100,
        tier_2_sharpe_floor=0.7,
        tier_3_sharpe_floor=1.1,
        tier_4_sharpe_floor=1.5,
        tier_2_win_rate_floor=0.45,
        tier_3_win_rate_floor=0.52,
        tier_4_win_rate_floor=0.60,
        retire_max_dd_threshold=0.40,
        retire_sharpe_threshold=-0.20,
        default_lookback_days=252,
        consume_batch_size=50,
        kelly_cap=0.75,
    )


@pytest.fixture()
def agent_config() -> AgentConfig:
    """Minimal AgentConfig for tests."""
    return AgentConfig(
        agent_name="signal_research",
        postgres_url="postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr",
        redis_url="redis://127.0.0.1:6379/0",
        otel_endpoint="http://localhost:4318",
        env=Environment.dev,
        port=8006,
    )


# ---------------------------------------------------------------------------
# Async-friendly mocks
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_pool() -> MagicMock:
    """A mock asyncpg pool with async-context-manager acquire().

    Default ``fetchrow`` returns a row with a fresh ``finding_id`` so the
    persistence path treats each call as a successful insert. Tests that
    want to simulate a duplicate replay set ``conn.fetchrow.return_value
    = None`` directly.
    """
    pool = MagicMock()
    conn = MagicMock()
    conn.execute = AsyncMock(return_value=None)
    conn.fetchrow = AsyncMock(return_value={"finding_id": uuid.uuid4()})
    conn.fetch = AsyncMock(return_value=[])
    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    pool.close = AsyncMock(return_value=None)
    return pool


@pytest.fixture()
def mock_redis_client() -> MagicMock:
    """A mock RedisClient with all async methods stubbed."""
    redis = MagicMock(spec=RedisClient)
    redis.set_with_ttl = AsyncMock(return_value=None)
    redis.hset_with_ttl = AsyncMock(return_value=None)
    redis.hgetall = AsyncMock(return_value={})
    redis.get = AsyncMock(return_value=None)
    redis.publish = AsyncMock(return_value=1)
    redis.subscribe = AsyncMock(return_value=None)
    redis.aclose = AsyncMock(return_value=None)
    return redis


@pytest.fixture()
def mock_outbox() -> MagicMock:
    """A mock OutboxClient."""
    outbox = MagicMock(spec=OutboxClient)
    outbox.publish = AsyncMock(return_value=42)
    outbox.drain = AsyncMock(return_value={"processed": 0, "failed": []})
    return outbox


# ---------------------------------------------------------------------------
# Agent fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def signal_research_agent(
    agent_config: AgentConfig,
    signal_research_settings: SignalResearchSettings,
    mock_pool: MagicMock,
    mock_redis_client: MagicMock,
    mock_outbox: MagicMock,
) -> SignalResearchAgent:
    """SignalResearchAgent with all external deps mocked."""
    agt = SignalResearchAgent(
        config=agent_config,
        settings=signal_research_settings,
        pg_pool=mock_pool,
    )
    agt._redis_client = mock_redis_client
    agt.set_outbox_for_testing(mock_outbox)
    agt.set_pool_for_testing(mock_pool)
    return agt


# ---------------------------------------------------------------------------
# Common domain fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def harness_request() -> HarnessRequest:
    """A canonical harness request used by harness unit tests."""
    return HarnessRequest(
        sleeve_id="A",
        strategy_id="A.ema_stack.v3",
        regime_filter="risk_on_low_vol",
        lookback_days=252,
        evidence="{}",
    )


def _signal_library_update(**overrides: Any) -> dict[str, Any]:
    """Build a clean signal_library_update payload."""
    base: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 2,
        "emitted_at": datetime.datetime.now(tz=UTC).isoformat(),
        "signal_id": "A.ema_stack.v3",
        "sleeve_id": "A",
        "previous_status": "research",
        "new_status": "candidate",
        "reason": "promoted_after_paper_live",
    }
    base.update(overrides)
    return base


@pytest.fixture()
def signal_library_update_factory():
    """Factory returning a signal_library_update payload."""
    return _signal_library_update


def _sleeve_research_request(**overrides: Any) -> dict[str, Any]:
    """Build a clean sleeve_research_request payload (Hypothesis-issued)."""
    base: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "request_id": str(uuid.uuid4()),
        "emitted_at": datetime.datetime.now(tz=UTC).isoformat(),
        "sleeve_id": "A",
        "underlying": "SPY",
        "scanner_finding_type": "unusual_ensemble_score",
        "summary": "Unusual ensemble score on SPY",
        "evidence": {"ensemble_score": 14.2, "n_components": 5},
        "priority": "normal",
        "regime_snapshot": {"regime_label": "risk_on_low_vol"},
        "suggested_lookbacks": [126, 252],
        "candidate_signal_id": "A.ema_stack.v3",
    }
    base.update(overrides)
    return base


@pytest.fixture()
def sleeve_research_request_factory():
    """Factory returning a sleeve_research_request payload."""
    return _sleeve_research_request


def _regime_context(**overrides: Any) -> dict[str, Any]:
    """Build a clean regime_context payload."""
    base: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": datetime.datetime.now(tz=UTC).isoformat(),
        "snapshot_ts": datetime.datetime.now(tz=UTC).isoformat(),
        "snapshot_kind": "intraday",
        "regime_label": "risk_on_low_vol",
        "is_stressed_intraday": False,
        "effective_sizing_scalar": "1.00",
        "allocation_overrides": {},
        "halt_zero_dte": False,
    }
    base.update(overrides)
    return base


@pytest.fixture()
def regime_context_factory():
    """Factory returning a regime_context payload."""
    return _regime_context
