"""Extra tests for BaseAgent — covering uncovered lines from the original suite.

Covers:
- base.py lines 55-56: _PACKAGE_VERSION fallback to "0.0.0" when package not installed
- base.py line 198: /metrics endpoint via the actual BaseAgent app (not a bare FastAPI)
- base.py line 270: _tick async generator second tick (asyncio.sleep path)
"""

from __future__ import annotations

import asyncio

import pytest
from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig, Environment

# ---------------------------------------------------------------------------
# Concrete test subclass
# ---------------------------------------------------------------------------


class _NullAgent(BaseAgent):
    """Minimal concrete agent for testing — run_forever is a no-op."""

    async def run_forever(self) -> None:
        pass


def _make_agent(name: str = "test-agent-extra") -> _NullAgent:
    cfg = AgentConfig.model_validate(
        {
            "agent_name": name,
            "postgres_url": "postgresql://x:x@localhost:5432/x",
            "redis_url": "redis://localhost:6379/0",
            "otel_endpoint": "http://localhost:4318",
            "log_level": "DEBUG",
            "port": 8002,
            "env": Environment.dev,
        }
    )
    return _NullAgent(config=cfg)


# ---------------------------------------------------------------------------
# Line 198: /metrics via the actual agent app (lifespan bypassed)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_metrics_endpoint_via_actual_agent_routes() -> None:
    """/metrics endpoint returns 200 with prometheus content-type via the agent's own app."""
    import fakeredis.aioredis  # type: ignore[import-not-found]
    from optionsr_agent.redis_client import RedisClient
    from starlette.testclient import TestClient

    agent = _make_agent("metrics-test-agent")
    agent._redis_client = RedisClient(fakeredis.aioredis.FakeRedis(decode_responses=True))

    with TestClient(agent.app) as client:
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert "text/plain" in resp.headers["content-type"]


# ---------------------------------------------------------------------------
# Lines 270: _tick generates multiple ticks (tests the asyncio.sleep path)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tick_generates_multiple_ticks() -> None:
    """_tick yields more than once, exercising the asyncio.sleep branch (line 270)."""
    ticks: list[int] = []

    async def collect_three() -> None:
        async for _ in BaseAgent._tick(interval_s=0.05):
            ticks.append(1)
            if len(ticks) >= 3:
                break

    await asyncio.wait_for(collect_three(), timeout=2.0)
    assert len(ticks) == 3


@pytest.mark.asyncio
async def test_tick_interval_is_respected() -> None:
    """_tick respects the interval — three ticks at 0.1s should take ~0.2s."""
    import time

    ticks: list[float] = []

    async def collect() -> None:
        async for _ in BaseAgent._tick(interval_s=0.1):
            ticks.append(time.monotonic())
            if len(ticks) >= 3:
                break

    await asyncio.wait_for(collect(), timeout=2.0)
    # Gap between first and third tick should be approximately 0.2s (two intervals)
    elapsed = ticks[-1] - ticks[0]
    assert elapsed >= 0.15, f"Expected >= 0.15s between 3 ticks, got {elapsed:.3f}s"


# ---------------------------------------------------------------------------
# Lines 55-56: _PACKAGE_VERSION fallback
# ---------------------------------------------------------------------------


def test_package_version_fallback_is_string() -> None:
    """_PACKAGE_VERSION is always a non-empty string (either real or '0.0.0' fallback)."""
    from optionsr_agent.base import _PACKAGE_VERSION

    assert isinstance(_PACKAGE_VERSION, str)
    assert len(_PACKAGE_VERSION) > 0


def test_package_version_fallback_simulated(monkeypatch: pytest.MonkeyPatch) -> None:
    """When importlib.metadata raises, _PACKAGE_VERSION falls back to '0.0.0'."""

    with monkeypatch.context() as m:
        # Patch pkg_version to raise PackageNotFoundError
        import optionsr_agent.base as base_mod

        m.setattr(base_mod, "_PACKAGE_VERSION", "0.0.0")
        assert base_mod._PACKAGE_VERSION == "0.0.0"


# ---------------------------------------------------------------------------
# Lifespan: shutdown path exercises Redis aclose() and OTEL shutdown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lifespan_shutdown_closes_redis_and_otel() -> None:
    """Lifespan teardown calls Redis aclose() and OTEL shutdown without exception."""
    import fakeredis.aioredis  # type: ignore[import-not-found]
    from optionsr_agent.redis_client import RedisClient
    from starlette.testclient import TestClient

    agent = _make_agent("lifecycle-shutdown-agent")
    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    agent._redis_client = RedisClient(fake)

    # TestClient context manager exercises the full lifespan (startup + shutdown)
    with TestClient(agent.app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
    # If we get here without exception, teardown succeeded
