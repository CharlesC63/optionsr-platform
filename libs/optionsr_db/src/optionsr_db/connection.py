"""Async engine factory for OptionsR — asyncpg + SQLAlchemy 2.0.

This module provides the connection layer for all seven OptionsR agents.
The engine is configured for the Postgres-in-Docker deployment described
in Lock 16:

- Pool: min_size=2, max_size=20 per agent
- 7 agents x 20 = 140 max, within postgres max_connections=200
- Connection string injected from OPTIONSR_PG_URL env var (set from
  AWS Secrets Manager key optionsr/postgres/url at container start)

For RDS migration (Lock 16 trigger: AUM > $50k or TPS > 200): change
OPTIONSR_PG_URL only. No application code changes required.
"""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# Per-agent pool defaults — see Lock 16 capacity analysis
_DEFAULT_POOL_MIN = 2
_DEFAULT_POOL_MAX = 20
_DEFAULT_POOL_TIMEOUT = 30  # seconds before giving up on acquiring a connection
_DEFAULT_POOL_RECYCLE = 1800  # recycle connections every 30 minutes


def get_engine(
    url: str | None = None,
    pool_min_size: int = _DEFAULT_POOL_MIN,
    pool_max_size: int = _DEFAULT_POOL_MAX,
    pool_timeout: int = _DEFAULT_POOL_TIMEOUT,
    pool_recycle: int = _DEFAULT_POOL_RECYCLE,
    echo: bool = False,
    **engine_kwargs: Any,
) -> AsyncEngine:
    """Create a SQLAlchemy async engine backed by asyncpg.

    Args:
        url: PostgreSQL connection URL in ``postgresql+asyncpg://...`` format.
            Defaults to the ``OPTIONSR_PG_URL`` environment variable.
        pool_min_size: Minimum number of connections to maintain in the pool.
        pool_max_size: Maximum number of connections in the pool.
        pool_timeout: Seconds to wait for a connection before raising.
        pool_recycle: Seconds after which idle connections are recycled.
        echo: If True, log all SQL statements (use only in development).
        **engine_kwargs: Additional keyword arguments forwarded to
            :func:`sqlalchemy.ext.asyncio.create_async_engine`.

    Returns:
        A configured :class:`sqlalchemy.ext.asyncio.AsyncEngine`.

    Raises:
        ValueError: If no URL is provided and ``OPTIONSR_PG_URL`` is unset.
    """
    resolved_url = url or os.environ.get("OPTIONSR_PG_URL")
    if not resolved_url:
        raise ValueError("No database URL provided. Set OPTIONSR_PG_URL or pass url= explicitly.")

    return create_async_engine(
        resolved_url,
        echo=echo,
        pool_size=pool_min_size,
        max_overflow=pool_max_size - pool_min_size,
        pool_timeout=pool_timeout,
        pool_recycle=pool_recycle,
        pool_pre_ping=True,  # verify connection health before use
        **engine_kwargs,
    )


def get_async_session_factory(
    url: str | None = None,
    engine: AsyncEngine | None = None,
    expire_on_commit: bool = False,
    **engine_kwargs: Any,
) -> async_sessionmaker[AsyncSession]:
    """Create an AsyncSessionMaker factory.

    Exactly one of ``url`` or ``engine`` must be provided. Providing
    ``url`` creates a new engine internally; providing ``engine`` reuses
    an existing one (preferred when multiple factories share a pool).

    Args:
        url: PostgreSQL connection URL. Used to create an engine if
            ``engine`` is not provided.
        engine: An existing :class:`AsyncEngine` to bind the session factory
            to. Takes precedence over ``url``.
        expire_on_commit: Whether to expire all ORM objects after commit.
            Defaults to False for async usage (avoids lazy-load errors).
        **engine_kwargs: Additional kwargs forwarded to :func:`get_engine`
            when constructing a new engine from ``url``.

    Returns:
        An :class:`sqlalchemy.ext.asyncio.async_sessionmaker` instance.
        Call it as a context manager to get an :class:`AsyncSession`::

            async with factory() as session:
                ...

    Raises:
        ValueError: If neither ``url`` nor ``engine`` is provided.
    """
    if engine is None and url is None and not os.environ.get("OPTIONSR_PG_URL"):
        raise ValueError("Provide url= or engine= (or set OPTIONSR_PG_URL).")

    resolved_engine = engine if engine is not None else get_engine(url, **engine_kwargs)

    return async_sessionmaker(
        bind=resolved_engine,
        class_=AsyncSession,
        expire_on_commit=expire_on_commit,
        autocommit=False,
        autoflush=False,
    )
