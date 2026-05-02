"""optionsr-db — async engine factory + Alembic migrations for OptionsR.

Public API
----------
- :func:`get_engine` — create a SQLAlchemy async engine from a URL string.
- :func:`get_async_session_factory` — create an AsyncSessionMaker factory.

Both functions accept a ``url`` string in ``postgresql+asyncpg://...`` format.

Connection string at runtime is read from the environment variable
``OPTIONSR_PG_URL`` or fetched from AWS Secrets Manager key
``optionsr/postgres/url``.

Example::

    from optionsr_db import get_engine, get_async_session_factory

    engine = get_engine(url)
    SessionFactory = get_async_session_factory(url)

    async with SessionFactory() as session:
        result = await session.execute(text("SELECT 1"))
"""

from __future__ import annotations

from optionsr_db.connection import get_async_session_factory, get_engine

__all__ = ["get_async_session_factory", "get_engine"]
