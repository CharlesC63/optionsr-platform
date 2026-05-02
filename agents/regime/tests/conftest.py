"""Shared fixtures for Regime Agent tests.

Keeps the original autouse ``OPTIONSR_RUN_MODE=backtest`` fixture so the
legacy stub's lifespan parity gate doesn't block the test client. Adds:

- ``regime_settings`` — :class:`RegimeSettings` with deterministic knobs.
- ``agent_config`` — minimal :class:`AgentConfig`.
- ``mock_pool`` — async-context-manager asyncpg pool with stubbed conn.
- ``mock_redis_client`` / ``mock_outbox`` — :class:`AsyncMock`s.
- ``static_provider`` — :class:`StaticFeatureProvider` factory.
- ``regime_agent`` — RegimeAgent with all external deps mocked.
"""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.redis_client import RedisClient
from regime.agent import RegimeAgent
from regime.classifiers import RegimeFeatures
from regime.data_adapters import StaticFeatureProvider
from regime.policies import RegimeSettings


@pytest.fixture(autouse=True)
def _backtest_mode_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tells the legacy stub agent to skip its parity gate."""
    monkeypatch.setenv("OPTIONSR_RUN_MODE", "backtest")


# ---------------------------------------------------------------------------
# Settings + config
# ---------------------------------------------------------------------------


@pytest.fixture()
def regime_settings() -> RegimeSettings:
    """RegimeSettings with deterministic, test-friendly thresholds."""
    return RegimeSettings(
        vix_low_max=15.0,
        vix_normal_max=25.0,
        vix_crisis_min=40.0,
        breadth_expansion_min=1.0,
        breadth_neutral_min=0.7,
        breadth_contraction_min=0.5,
        breadth_crisis_max=0.3,
        term_slope_contango_min=0.0,
        rv_high_threshold=0.30,
        rv_extreme_threshold=0.50,
        rth_tick_interval_s=60.0,
        off_hours_tick_interval_s=300.0,
        context_ttl_s=300,
        crisis_sleeve_multiplier=0.50,
        crisis_halt_zero_dte=True,
        risk_off_reduction_multiplier=0.75,
        risk_on_low_vol_boost_multiplier=1.15,
        zero_dte_sleeve_id="0DTE",
        risk_off_sleeve_reduction_set=["A", "A2", "I39"],
        risk_on_low_vol_boost_set=["MR"],
        spx_intraday_drop_threshold=-0.005,
    )


@pytest.fixture()
def agent_config() -> AgentConfig:
    """Minimal AgentConfig for tests."""
    return AgentConfig(
        agent_name="regime",
        postgres_url="postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr",
        redis_url="redis://127.0.0.1:6379/0",
        otel_endpoint="http://localhost:4318",
        env=Environment.dev,
        port=8002,
    )


# ---------------------------------------------------------------------------
# Async-friendly mocks
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_pool() -> MagicMock:
    """A mock asyncpg pool with async-context-manager acquire()."""
    pool = MagicMock()
    conn = MagicMock()
    conn.execute = AsyncMock(return_value=None)
    conn.fetchrow = AsyncMock(return_value=None)
    conn.fetch = AsyncMock(return_value=[])
    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    pool.close = AsyncMock(return_value=None)
    pool._test_conn = conn  # expose for assertion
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
# Feature provider factories
# ---------------------------------------------------------------------------


@pytest.fixture()
def static_provider() -> Callable[..., StaticFeatureProvider]:
    """Factory returning a StaticFeatureProvider with overridable features."""

    def _factory(**overrides: float | None) -> StaticFeatureProvider:
        defaults = {
            "vix_spot": 14.0,
            "vvix_spot": 80.0,
            "es_level": 5000.0,
            "vix_term_slope": 1.50,
            "breadth_ratio": 1.20,
            "rv_20d": 0.15,
            "rv_60d": 0.18,
            "spx_1min_return": 0.0001,
            "news_sentiment": 0.10,
        }
        defaults.update(overrides)
        return StaticFeatureProvider(features=RegimeFeatures(**defaults))

    return _factory


# ---------------------------------------------------------------------------
# Regime agent fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def regime_agent(
    agent_config: AgentConfig,
    regime_settings: RegimeSettings,
    mock_pool: MagicMock,
    mock_redis_client: MagicMock,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> RegimeAgent:
    """RegimeAgent with all external deps mocked."""
    provider = static_provider()
    agt = RegimeAgent(
        config=agent_config,
        regime_settings=regime_settings,
        feature_provider=provider,
        pg_pool=mock_pool,
    )
    agt._redis_client = mock_redis_client
    agt.set_outbox_for_testing(mock_outbox)
    agt.set_pool_for_testing(mock_pool)
    return agt
