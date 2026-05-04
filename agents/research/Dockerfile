# Research / scanner agent. Same shape as execution but no ib_async extra.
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
RUN pip install --prefix=/install .

FROM --platform=linux/arm64 python:${PYTHON_VERSION} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN groupadd --system app && useradd --system --gid app --home /app app
WORKDIR /app

COPY --from=build /install /usr/local
COPY --from=build /app/src /app/src

USER app
ENV PYTHONPATH=/app/src
ENV AGENT_NAME=scanner
EXPOSE 8080
ENTRYPOINT ["python", "-m", "research"]
