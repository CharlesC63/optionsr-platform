# syntax=docker/dockerfile:1.7
# OptionsR Signal Research Agent — Wave-5 production image.
#
# Build context: repo root (the docker-compose `build.context` is `.`).
# This is required so the workspace's pyproject.toml + uv.lock + libs/ are visible.
#
# Build:
#   docker build -t optionsr/signal_research:dev -f agents/signal_research/Dockerfile .
# Run:
#   docker run -p 8004:8004 \
#     -e OPTIONSR_POSTGRES_URL=postgresql://optionsr:pw@host:5432/optionsr \
#     -e OPTIONSR_REDIS_URL=redis://host:6379/0 \
#     -e OPTIONSR_OTEL_ENDPOINT=http://host:4318 \
#     optionsr/signal_research:dev

# ---------- Stage 1: build the workspace venv via uv sync ----------
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# uv binary
RUN pip install --no-cache-dir uv==0.4.18

WORKDIR /build

# Copy lockfile + workspace manifest first so dep install layer is cached.
COPY pyproject.toml uv.lock ./
COPY libs ./libs
COPY agents ./agents
COPY services ./services

# Resolve and install the entire uv workspace into a venv.
# --no-dev to skip pytest/mypy/etc; runtime image stays slim.
# --frozen ensures we honor uv.lock byte-for-byte.
RUN uv sync --frozen --no-dev --all-packages \
    && uv cache clean

# ---------- Stage 2: runtime image ----------
FROM python:3.12-slim AS runtime

ENV PATH="/build/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPTIONSR_AGENT_NAME=signal_research

# curl for healthcheck. Postgres-client absent — agents talk asyncpg.
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy the prebuilt venv from builder.
COPY --from=builder /build/.venv /build/.venv

# Copy source so __main__ resolves at runtime.
WORKDIR /app
COPY --from=builder /build/libs ./libs
COPY --from=builder /build/agents ./agents

# Run as non-root.
RUN groupadd -r optionsr && useradd -r -g optionsr -d /app optionsr \
    && chown -R optionsr:optionsr /app /build/.venv
USER optionsr

EXPOSE 8004

# Liveness probe: BaseAgent serves /health (Wave-1 contract). 30s start grace
# while postgres handshake + Redis warmup completes.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://localhost:${OPTIONSR_PORT:-8004}/health || exit 1

# Wave-5 task spec: ENTRYPOINT runs `python -m <package>.__main__`.
# Each agent's __main__ reads OPTIONSR_* env vars for postgres/redis/otel
# and binds uvicorn on 0.0.0.0:OPTIONSR_PORT.
ENTRYPOINT ["python", "-m", "signal_research"]
