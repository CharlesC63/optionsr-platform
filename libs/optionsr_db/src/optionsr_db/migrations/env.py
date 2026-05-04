"""Alembic env.py — standard Alembic migration environment for optionsr-db.

Supports both synchronous (alembic upgrade head) and offline (--sql) modes.
Connection string resolution order:
1. OPTIONSR_PG_URL environment variable (psycopg2 URL, sync driver required by Alembic)
2. alembic.ini sqlalchemy.url config value

Note: Alembic requires a *synchronous* driver URL. asyncpg is for the
application; psycopg2 is for Alembic migrations.
Runtime format: postgresql+psycopg2://optionsr:<pw>@127.0.0.1:5432/optionsr
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# Alembic Config object — access to alembic.ini values
config = context.config

# Override sqlalchemy.url from environment if set.
# Wave-1 Tester F4: only override when the alembic.ini did not specify a URL
# (or when an explicit OPTIONSR_PG_URL_FORCE=1 is set), so SQLite fixture
# tests can drive Alembic via their own ini file without env var collision.
env_url = os.environ.get("OPTIONSR_PG_URL")
ini_url = config.get_main_option("sqlalchemy.url")
force = os.environ.get("OPTIONSR_PG_URL_FORCE") == "1"
if env_url and (force or not ini_url or ini_url.startswith("driver://")):
    # Convert asyncpg URL to psycopg2 for Alembic if needed
    if "+asyncpg" in env_url:
        env_url = env_url.replace("+asyncpg", "+psycopg2")
    config.set_main_option("sqlalchemy.url", env_url)

# Interpret the config file for Python logging.
# disable_existing_loggers=False keeps pytest's caplog and other pre-existing
# log handlers intact across alembic.command.upgrade() calls in the test suite.
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# add your model's MetaData object here for 'autogenerate' support
# from optionsr_db.models import Base
# target_metadata = Base.metadata
target_metadata = None  # explicit DDL approach; no ORM models in Quant-C scope


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (--sql flag).

    Configures the context with just a URL and not an Engine.
    Calls to context.execute() emit the given string to the output.
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode (default).

    Creates an Engine and associates a connection with the migration context.
    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
