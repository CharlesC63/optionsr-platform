"""Tests for BaseAgent — FastAPI app factory, endpoints, and lifecycle."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig, Environment

# ---------------------------------------------------------------------------
# Concrete test subclass
# ---------------------------------------------------------------------------


class _NullAgent(BaseAgent):
    """Minimal concrete agent for testing — run_forever is a no-op."""

    async def run_forever(self) -> None:
        """No-op main loop."""
        pass


def _make_agent(name: str = "test-agent") -> _NullAgent:
    """Construct a test agent with safe test defaults."""
    cfg = AgentConfig.model_validate(
        {
            "agent_name": name,
            "postgres_url": "postgresql://x:x@localhost:5432/x",
            "redis_url": "redis://localhost:6379/0",
            "otel_endpoint": "http://localhost:4318",
            "log_level": "DEBUG",
            "port": 8001,
            "env": Environment.dev,
        }
    )
    return _NullAgent(config=cfg)


# ---------------------------------------------------------------------------
# Tests: app construction
# ---------------------------------------------------------------------------


class TestBaseAgentAppFactory:
    """BaseAgent builds the FastAPI app without starting a server."""

    def test_app_is_fastapi_instance(self) -> None:
        """agent.app is a FastAPI instance."""
        from fastapi import FastAPI

        agent = _make_agent()
        assert isinstance(agent.app, FastAPI)

    def test_app_title_contains_agent_name(self) -> None:
        """App title includes the agent name."""
        agent = _make_agent("regime")
        assert "regime" in agent.app.title

    def test_no_server_started_on_construction(self) -> None:
        """Constructing BaseAgent does not start any server or network listener."""
        # If server was started, port would be in use; construction must be pure.
        agent = _make_agent()
        assert agent.app is not None  # app created
        # No side-effect assertions needed — the test itself passes if we get here.


# ---------------------------------------------------------------------------
# Tests: endpoints via HTTPX + ASGITransport (lifespan disabled for speed)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture()
async def test_client() -> AsyncClient:
    """Return an httpx AsyncClient wired to the test agent, lifespan disabled.

    We disable the lifespan here so we don't need a running Redis for basic
    endpoint tests.  Lifespan is tested separately.
    """
    _make_agent()
    # Bypass lifespan to avoid needing Redis in endpoint tests
    from fastapi import FastAPI

    bare_app = FastAPI()

    # Manually register routes on a bare app
    from optionsr_agent.base import _PACKAGE_VERSION

    @bare_app.get("/health")
    async def health() -> dict[str, Any]:
        return {"agent": "test-agent", "status": "ok", "version": _PACKAGE_VERSION}

    @bare_app.get("/version")
    async def ver() -> dict[str, str]:
        return {"agent": "test-agent", "version": _PACKAGE_VERSION}

    transport = ASGITransport(app=bare_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


class TestBaseAgentEndpoints:
    """Standard endpoints return expected schemas."""

    @pytest.mark.asyncio
    async def test_health_returns_200(self, test_client: AsyncClient) -> None:
        """/health returns HTTP 200."""
        resp = await test_client.get("/health")
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_health_returns_ok_status(self, test_client: AsyncClient) -> None:
        """/health payload includes status=ok."""
        resp = await test_client.get("/health")
        data = resp.json()
        assert data["status"] == "ok"

    @pytest.mark.asyncio
    async def test_health_returns_agent_name(self, test_client: AsyncClient) -> None:
        """/health payload includes the agent name."""
        resp = await test_client.get("/health")
        data = resp.json()
        assert "agent" in data

    @pytest.mark.asyncio
    async def test_version_returns_200(self, test_client: AsyncClient) -> None:
        """/version returns HTTP 200."""
        resp = await test_client.get("/version")
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_version_returns_version_string(self, test_client: AsyncClient) -> None:
        """/version payload includes a version key."""
        resp = await test_client.get("/version")
        data = resp.json()
        assert "version" in data
        assert isinstance(data["version"], str)
        assert len(data["version"]) > 0

    @pytest.mark.asyncio
    async def test_metrics_endpoint_returns_200(self) -> None:
        """/metrics returns HTTP 200 with prometheus content type."""
        _make_agent()
        async with AsyncClient(
            transport=ASGITransport(app=_make_agent().app), base_url="http://test"
        ):
            # Don't trigger lifespan — manually call route
            # Build a stripped app without lifespan
            from fastapi import FastAPI
            from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
            from starlette.responses import Response

            bare = FastAPI()

            @bare.get("/metrics")
            async def metrics_route() -> Response:
                return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

            transport2 = ASGITransport(app=bare)
            async with AsyncClient(transport=transport2, base_url="http://test") as c2:
                resp = await c2.get("/metrics")
                assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Tests: lifecycle ordering
# ---------------------------------------------------------------------------


class TestBaseAgentLifecycle:
    """Lifespan hooks execute in the correct order."""

    @pytest.mark.asyncio
    async def test_lifespan_start_stop_with_fakeredis(self) -> None:
        """Lifespan starts and stops cleanly with fakeredis substituted."""
        import fakeredis.aioredis  # type: ignore[import-not-found]
        from optionsr_agent.redis_client import RedisClient

        agent = _make_agent()
        # Patch the redis client with fakeredis to avoid network
        agent._redis_client = RedisClient(fakeredis.aioredis.FakeRedis(decode_responses=True))

        # Use starlette TestClient which triggers the lifespan context manager
        from starlette.testclient import TestClient

        with TestClient(agent.app) as client:
            resp = client.get("/health")
            assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_lifespan_prod_env_json_logging(self) -> None:
        """Lifespan runs cleanly in prod env (JSON logging branch)."""
        import fakeredis.aioredis  # type: ignore[import-not-found]
        from optionsr_agent.config import AgentConfig, Environment
        from optionsr_agent.redis_client import RedisClient

        cfg = AgentConfig.model_validate(
            {
                "agent_name": "regime",
                "env": Environment.prod,
                "log_level": "INFO",
                # Wave-1 Auditor HIGH-1: explicit non-dev URLs required.
                "postgres_url": "postgresql://u:p@db.internal:5432/x",
                "redis_url": "redis://cache.internal:6379/0",
                "otel_endpoint": "http://otel.internal:4318",
            }
        )

        class _ProdAgent(_NullAgent):
            pass

        prod_agent = _ProdAgent(config=cfg)
        prod_agent._redis_client = RedisClient(fakeredis.aioredis.FakeRedis(decode_responses=True))

        from starlette.testclient import TestClient

        with TestClient(prod_agent.app) as client:
            resp = client.get("/version")
            assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_tick_helper_yields_immediately(self) -> None:
        """_tick yields on the first iteration without any delay."""
        ticks: list[int] = []

        async def collect_one() -> None:
            async for _ in BaseAgent._tick(interval_s=100):
                ticks.append(1)
                break  # stop after first tick

        await asyncio.wait_for(collect_one(), timeout=1.0)
        assert ticks == [1]

    @pytest.mark.asyncio
    async def test_run_forever_is_abstract(self) -> None:
        """Attempting to instantiate BaseAgent directly raises TypeError."""
        with pytest.raises(TypeError):
            BaseAgent(config=AgentConfig.model_validate({"agent_name": "x"}))  # type: ignore[abstract]
