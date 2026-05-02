# syntax=docker/dockerfile:1.7
# OptionsR Phase 6 Hypothesis Agent (nightly).
#
# ARM64. Runs as `python -m hypothesis.nightly`. Designed for AWS Batch
# Spot Fargate ARM64 — long-running, off-hours, single shot.
#
# Build (from repo root):
#   docker buildx build --platform linux/arm64 \
#     -t optionsr/hypothesis-nightly:latest \
#     -f agents/hypothesis/Dockerfile .

FROM --platform=linux/arm64 python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc git \
    && rm -rf /var/lib/apt/lists/*

COPY agents/hypothesis/pyproject.toml ./pyproject.toml
COPY agents/hypothesis/README.md ./README.md
COPY agents/hypothesis/src ./src

RUN pip install --upgrade pip build \
    && pip install . \
    && pip install boto3 anthropic pandas numpy pydantic structlog tenacity PyGithub


FROM --platform=linux/arm64 python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system optionsr \
    && useradd --system --gid optionsr --home /app --shell /usr/sbin/nologin optionsr

WORKDIR /app

COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY --from=builder /build/src /app/src

ENV PYTHONPATH=/app/src

USER optionsr

ENTRYPOINT ["python", "-m", "optionsr_hypothesis.nightly"]
