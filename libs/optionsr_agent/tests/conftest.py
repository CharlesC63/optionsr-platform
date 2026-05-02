"""Shared pytest fixtures for optionsr-agent tests.

Design decisions:
- No real network connections.  Postgres uses testcontainers (Docker must be
  available) or falls back to a local Postgres if POSTGRES_TEST_DSN is set.
- Redis uses fakeredis in-process (no real Redis required).
- AgentConfig always uses test overrides so there is never an attempt to read
  real environment variables from the CI runner.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncGenerator

import asyncpg
import pytest
import pytest_asyncio
from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.outbox import CREATE_TABLES_SQL
from optionsr_agent.redis_client import RedisClient
from optionsr_agent.schema_loader import SchemaLoader

# ---------------------------------------------------------------------------
# Event-loop fixture (pytest-asyncio session-scoped)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def event_loop_policy() -> asyncio.DefaultEventLoopPolicy:
    """Use the default event-loop policy throughout the test session."""
    return asyncio.DefaultEventLoopPolicy()


# ---------------------------------------------------------------------------
# AgentConfig fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def agent_config() -> AgentConfig:
    """Return a minimal AgentConfig suitable for unit tests.

    Uses model_validate to bypass env-file loading.
    """
    return AgentConfig.model_validate(
        {
            "agent_name": "test-agent",
            "postgres_url": "postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr_test",
            "redis_url": "redis://127.0.0.1:6379/0",
            "otel_endpoint": "http://localhost:4318",
            "log_level": "DEBUG",
            "port": 8000,
            "env": Environment.dev,
            "heartbeat_ttl_s": 30,
            "heartbeat_interval_s": 10,
        }
    )


# ---------------------------------------------------------------------------
# Postgres fixture (testcontainers or env-var override)
# ---------------------------------------------------------------------------


def _get_postgres_dsn() -> str | None:
    """Return a test DSN from environment if provided, else None."""
    return os.environ.get("POSTGRES_TEST_DSN")


@pytest_asyncio.fixture()
async def pg_pool() -> AsyncGenerator[asyncpg.Pool, None]:  # type: ignore[type-arg]
    """Provide an asyncpg pool backed by a real Postgres instance.

    Strategy (in order):
    1. If ``POSTGRES_TEST_DSN`` env var is set, use that DSN directly.
    2. Otherwise, spin up a testcontainers Postgres container.

    The ``agent_outbox`` and ``agent_dead_letter`` tables are created fresh
    for each test and dropped afterwards to ensure test isolation.
    """
    dsn = _get_postgres_dsn()

    if dsn:
        pool = await asyncpg.create_pool(dsn=dsn, min_size=2, max_size=5)
        assert pool is not None
    else:
        try:
            from testcontainers.postgres import PostgresContainer  # type: ignore[import-not-found]

            container = PostgresContainer("postgres:16-alpine")
            container.start()
            dsn = (
                container.get_connection_url()
                .replace("psycopg2", "asyncpg")
                .replace("postgresql+asyncpg", "postgresql")
            )
            pool = await asyncpg.create_pool(dsn=dsn, min_size=2, max_size=5)
            assert pool is not None
        except Exception:
            # If testcontainers is unavailable (no Docker), skip
            pytest.skip("Postgres not available (no POSTGRES_TEST_DSN and testcontainers failed)")
            return

    # Create tables
    async with pool.acquire() as conn:
        await conn.execute(CREATE_TABLES_SQL)

    yield pool

    # Teardown: drop tables to isolate between tests
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS agent_dead_letter CASCADE")
        await conn.execute("DROP TABLE IF EXISTS agent_outbox CASCADE")

    await pool.close()

    # Stop container if we started it
    if not _get_postgres_dsn():
        with contextlib.suppress(Exception):
            container.stop()  # type: ignore[possibly-undefined]


# ---------------------------------------------------------------------------
# FakeRedis fixture
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture()
async def fake_redis() -> AsyncGenerator[RedisClient, None]:
    """Provide a RedisClient backed by fakeredis (in-process, no network)."""
    import fakeredis.aioredis  # type: ignore[import-not-found]

    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    client = RedisClient(fake)
    yield client
    await client.aclose()


# ---------------------------------------------------------------------------
# SchemaLoader fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def schema_loader() -> SchemaLoader:
    """Return a SchemaLoader pointing at the bundled schemas/ directory."""
    return SchemaLoader()
