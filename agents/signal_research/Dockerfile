# syntax=docker/dockerfile:1.7

FROM python:3.12-slim AS builder
WORKDIR /build
RUN pip install --no-cache-dir uv==0.4.18
COPY pyproject.toml ./
COPY libs ./libs
COPY agents/signal_research ./agents/signal_research
RUN uv venv /opt/venv \
    && . /opt/venv/bin/activate \
    && uv pip install \
        ./libs/optionsr_core \
        ./libs/optionsr_data \
        ./libs/optionsr_safety \
        ./agents/signal_research

FROM python:3.12-slim AS runtime
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
EXPOSE 8004
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:8004/health').raise_for_status()" || exit 1
CMD ["uvicorn", "optionsr_agent_signal_research.main:app", "--host", "0.0.0.0", "--port", "8004"]
