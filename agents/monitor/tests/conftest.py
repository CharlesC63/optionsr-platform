"""Shared fixtures for Monitor Agent tests.

Uses fakeredis for all Redis operations and in-memory state for Postgres-
dependent tests (no real DB needed for unit tests).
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
from monitor.cemetery import CemeteryWriter  # noqa: E402
from monitor.decay import DecayDetector  # noqa: E402
from monitor.heartbeat_watcher import HeartbeatWatcher  # noqa: E402
from monitor.kill_criteria import (  # noqa: E402
    KillCriteriaEngine,
)
from monitor.policies import MonitorSettings  # noqa: E402
from monitor.reconciliation import ReconciliationEngine  # noqa: E402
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
    """Minimal dev AgentConfig for Monitor."""
    return AgentConfig(
        agent_name="monitor",
        env=Environment.dev,
        port=8007,
        heartbeat_ttl_s=30,
        heartbeat_interval_s=10,
        build_version="0.1.0",
    )


@pytest.fixture
def monitor_settings() -> MonitorSettings:
    """MonitorSettings with low thresholds suitable for unit tests."""
    return MonitorSettings(
        heartbeat_staleness_s=20,
        decay_window_trades=10,
        rolling_sharpe_63d_warn=0.3,
        rolling_sharpe_21d_warn=0.0,
        sprt_alpha=0.10,
        sprt_beta=0.20,
        cusum_threshold_k=0.5,
        cusum_threshold_h=5.0,
        page_hinkley_delta=0.1,
        page_hinkley_threshold=50.0,
        velocity_kill_min_annual_pct=30.0,
        velocity_kill_quarters=2,
        concentration_kill_pnl_pct=60.0,
        concentration_kill_months=6,
        capacity_kill_slippage_ratio=1.5,
        capacity_kill_days=3,  # lower for test speed
        reconciliation_interval_s=300,
        health_report_interval_s=60,
        reconciliation_divergence_usd=1.0,
        pagerduty_alert_on_stale=False,
    )


# ---------------------------------------------------------------------------
# Sub-component fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def heartbeat_watcher(
    redis_client: RedisClient, monitor_settings: MonitorSettings
) -> HeartbeatWatcher:
    """HeartbeatWatcher with low staleness threshold."""
    return HeartbeatWatcher(
        redis_client=redis_client,
        staleness_threshold_s=monitor_settings.heartbeat_staleness_s,
        pagerduty_alert=False,
    )


@pytest.fixture
def reconciliation_engine() -> ReconciliationEngine:
    """ReconciliationEngine with $1 divergence threshold."""
    return ReconciliationEngine(divergence_threshold_usd=1.0)


@pytest.fixture
def decay_detector(monitor_settings: MonitorSettings) -> DecayDetector:
    """DecayDetector with test-friendly settings."""
    return DecayDetector(
        cusum_k=monitor_settings.cusum_threshold_k,
        cusum_h=monitor_settings.cusum_threshold_h,
        ph_delta=monitor_settings.page_hinkley_delta,
        ph_threshold=monitor_settings.page_hinkley_threshold,
        sprt_alpha=monitor_settings.sprt_alpha,
        sprt_beta=monitor_settings.sprt_beta,
        sharpe_63d_warn=monitor_settings.rolling_sharpe_63d_warn,
        sharpe_21d_warn=monitor_settings.rolling_sharpe_21d_warn,
    )


@pytest.fixture
def kill_engine(monitor_settings: MonitorSettings) -> KillCriteriaEngine:
    """KillCriteriaEngine with test thresholds."""
    return KillCriteriaEngine(
        velocity_min_annual_pct=monitor_settings.velocity_kill_min_annual_pct,
        velocity_quarters=monitor_settings.velocity_kill_quarters,
        concentration_max_pct=monitor_settings.concentration_kill_pnl_pct,
        concentration_months=monitor_settings.concentration_kill_months,
        capacity_max_ratio=monitor_settings.capacity_kill_slippage_ratio,
        capacity_days=monitor_settings.capacity_kill_days,
    )


@pytest.fixture
def cemetery_writer(redis_client: RedisClient) -> CemeteryWriter:
    """CemeteryWriter backed by fakeredis."""
    return CemeteryWriter(redis_client=redis_client)
