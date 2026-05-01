"""Shared test fixtures for the Risk Agent.

Pattern mirrors ``agents/orchestrator/tests/conftest.py``:

- ``risk_settings`` — :class:`RiskSettings` with test-friendly knobs.
- ``agent_config``  — :class:`AgentConfig` with stub Postgres / Redis URLs.
- ``mock_pool``     — :class:`MagicMock` asyncpg pool with async-context-manager
  ``acquire`` returning a connection whose ``execute`` / ``fetchrow`` are
  :class:`AsyncMock`.
- ``mock_redis_client`` / ``mock_outbox`` — mocks compatible with the
  agent's published methods.
- ``risk_agent``    — :class:`RiskAgent` with all external deps mocked.
"""

from __future__ import annotations

import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.redis_client import RedisClient
from risk.agent import RiskAgent
from risk.kelly_sizing import RegimeSnapshot, SleeveAllocation
from risk.policies import RiskSettings
from risk.portfolio_state import PortfolioState

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Settings + config
# ---------------------------------------------------------------------------


@pytest.fixture()
def risk_settings() -> RiskSettings:
    """RiskSettings with deterministic, test-friendly thresholds."""
    return RiskSettings(
        kelly_cap=0.75,
        bp_utilization_max=0.95,
        per_name_cap_pct=0.05,
        per_sleeve_cap_pct=0.25,
        per_day_risk_cap_pct=0.10,
        max_gross_delta_per_aum=0.50,
        max_net_delta_per_aum=0.20,
        max_vega_per_aum=0.01,
        spx_spy_pair_factor=10.0,
        correlation_threshold=0.85,
        gate_4_ev_min=0.05,
        gate_2_ensemble_min=10.0,
        gate_5_haircut_pp=0.05,
        gate_6_max_spread_pct=0.15,
        regime_death_cross_directional_scalar=0.25,
        regime_vix_elevated_premium_scalar=1.50,
        execution_context_max_age_s=120,
        starting_aum=100_000.0,
    )


@pytest.fixture()
def agent_config() -> AgentConfig:
    """Minimal AgentConfig for tests."""
    return AgentConfig(
        agent_name="risk",
        postgres_url="postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr",
        redis_url="redis://127.0.0.1:6379/0",
        otel_endpoint="http://localhost:4318",
        env=Environment.dev,
        port=8005,
    )


# ---------------------------------------------------------------------------
# Async-friendly mocks (mirror orchestrator/tests/test_agent_e2e.py)
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_pool() -> MagicMock:
    """A mock asyncpg pool with async-context-manager acquire()."""
    pool = MagicMock()
    conn = MagicMock()
    conn.execute = AsyncMock(return_value=None)
    conn.fetchrow = AsyncMock(return_value={"no_trade_id": None})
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
def risk_agent(
    agent_config: AgentConfig,
    risk_settings: RiskSettings,
    mock_pool: MagicMock,
    mock_redis_client: MagicMock,
    mock_outbox: MagicMock,
) -> RiskAgent:
    """RiskAgent with all external deps mocked."""
    agt = RiskAgent(
        config=agent_config,
        risk_settings=risk_settings,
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
def sleeve_alloc() -> SleeveAllocation:
    """A validated-tier sleeve allocation."""
    return SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
        status="active",
    )


@pytest.fixture()
def neutral_regime() -> RegimeSnapshot:
    """A neutral regime snapshot — no death-cross or VIX elevation."""
    return RegimeSnapshot(
        sizing_scalar=1.0,
        death_cross=False,
        vix_elevated=False,
        is_stressed_intraday=False,
    )


@pytest.fixture()
def empty_portfolio() -> PortfolioState:
    """An empty portfolio with $100k AUM."""
    return PortfolioState(aum=100_000.0)


def _candidate(**overrides) -> dict:
    """Build a clean passing candidate dict."""
    base = {
        "signal_id": "sig-001",
        "sleeve_id": "A",
        "underlying": "SPY",
        "strategy_type": "debit_spread",
        "expiry_date": "2026-06-19",
        "ema_stack_aligned": True,
        "ensemble_score": "12.0",
        "tenor_matched": True,
        "expected_ev_per_dollar": "0.10",
        "p_win_base": "0.60",
        "p_win_haircut": "0.55",
        "current_spread_pct": "0.05",
        "debit_per_contract": 1.25,
        "contract_multiplier": 100.0,
        "delta_per_contract": 0.30,
        "vega_per_contract": 0.05,
        "signal_legs_hint": [
            {"strike_hint": "550", "right": "C", "action": "buy", "ratio": 1},
            {"strike_hint": "555", "right": "C", "action": "sell", "ratio": 1},
        ],
    }
    base.update(overrides)
    return base


@pytest.fixture()
def candidate_factory():
    """Factory for building candidate dicts with overrides."""
    return _candidate


@pytest.fixture()
def passing_candidate() -> dict:
    """A candidate that should pass every gate."""
    return _candidate()
