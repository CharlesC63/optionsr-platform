# syntax=docker/dockerfile:1.7
# OptionsR DB Migrator — runs `alembic upgrade head` once, then exits.
#
# Used by docker-compose service `migrate`. Agents `depends_on:
# migrate: condition: service_completed_successfully` so they only boot after
# schema is current.
#
# Build context: repo root. Build:
#   docker build -t optionsr/migrate:dev -f infra/migrate/Dockerfile .

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

RUN pip install --no-cache-dir uv==0.4.18

WORKDIR /build
COPY pyproject.toml uv.lock ./
COPY libs ./libs
COPY agents ./agents
COPY services ./services

# Install only optionsr-db (alembic + sqlalchemy + asyncpg) plus psycopg2-binary
# (required by Alembic's sync engine — see libs/optionsr_db/migrations/env.py).
RUN uv sync --frozen --no-dev --package optionsr-db \
    && uv pip install --no-cache "psycopg2-binary>=2.9" \
    && uv cache clean

FROM python:3.12-slim AS runtime

ENV PATH="/build/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# postgres-client useful for ad-hoc psql, but the migrator itself only needs python.
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /build/.venv /build/.venv
COPY --from=builder /build/libs/optionsr_db /app/optionsr_db

# Lock 16: alembic.ini lives in libs/optionsr_db/. Run from that dir so
# the script_location = src/optionsr_db/migrations resolves correctly.
WORKDIR /app/optionsr_db

# Run as non-root.
RUN groupadd -r optionsr && useradd -r -g optionsr -d /app optionsr \
    && chown -R optionsr:optionsr /app /build/.venv
USER optionsr

# OPTIONSR_PG_URL is read by libs/optionsr_db/migrations/env.py and converted
# from asyncpg → psycopg2 automatically. The env.py also honors
# OPTIONSR_PG_URL_FORCE=1 to override alembic.ini's localhost default.
ENV OPTIONSR_PG_URL_FORCE=1

# One-shot: alembic upgrade head, then exit 0.
ENTRYPOINT ["alembic", "upgrade", "head"]
