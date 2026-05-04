# Multi-stage Python 3.12 build for the execution agent.
# Stage 1: build wheels with build deps available.
# Stage 2: slim runtime — copy wheels + source, no compilers shipped.
#
# ARM64 only — match the ECS Fargate task runtime_platform.

ARG PYTHON_VERSION=3.12-slim-bookworm

FROM --platform=linux/arm64 python:${PYTHON_VERSION} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential gcc \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --prefix=/install ".[ibkr]"

FROM --platform=linux/arm64 python:${PYTHON_VERSION} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN groupadd --system app && useradd --system --gid app --home /app app
WORKDIR /app

COPY --from=build /install /usr/local
COPY --from=build /app/src /app/src

USER app
ENV PYTHONPATH=/app/src
ENV AGENT_NAME=execution
EXPOSE 8080
ENTRYPOINT ["python", "-m", "execution"]
