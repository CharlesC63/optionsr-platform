# syntax=docker/dockerfile:1.6
# Multi-stage build: frontend → static; backend image runs nginx + uvicorn.
# Targets ARM64 Fargate (Graviton) by default; build with --platform=linux/amd64 for amd64.

ARG PYTHON_VERSION=3.12
ARG NODE_VERSION=20

# ---------- Stage 1: frontend bundle ----------
FROM --platform=$BUILDPLATFORM node:${NODE_VERSION}-alpine AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- Stage 2: backend deps ----------
FROM python:${PYTHON_VERSION}-slim AS backend-deps
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY backend/pyproject.toml ./pyproject.toml
RUN pip install --upgrade pip && pip install \
    "fastapi==0.115.4" \
    "uvicorn[standard]==0.32.0" \
    "boto3==1.35.50" \
    "pydantic==2.9.2" \
    "pydantic-settings==2.6.0" \
    "python-jose[cryptography]==3.3.0" \
    "httpx==0.27.2" \
    "cachetools==5.5.0"

# ---------- Stage 3: runtime ----------
FROM python:${PYTHON_VERSION}-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    COCKPIT_AWS_REGION=us-east-1
RUN apt-get update -y \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends nginx tini ca-certificates \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Backend
COPY --from=backend-deps /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=backend-deps /usr/local/bin /usr/local/bin
COPY backend/ /app/backend/
WORKDIR /app/backend
RUN pip install --no-deps -e .

# Frontend bundle served by nginx
COPY --from=frontend /app/backend/static /var/www/cockpit
COPY nginx.conf /etc/nginx/nginx.conf

# Non-root user
RUN useradd -r -u 1100 -m -d /home/cockpit cockpit \
    && chown -R cockpit:cockpit /var/log/nginx /var/lib/nginx /run /var/www/cockpit /app

EXPOSE 8080
ENV COCKPIT_AUTH_DISABLED=false
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/bin/bash", "-c", "uvicorn cockpit.main:app --host 127.0.0.1 --port 8000 & nginx -g 'daemon off;'"]
