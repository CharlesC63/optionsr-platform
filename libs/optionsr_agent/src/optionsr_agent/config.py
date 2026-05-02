"""AgentConfig — pydantic-settings model for all OptionsR agents.

Loaded from environment variables (prefixed OPTIONSR_) or a .env file.
Every runtime agent instantiates one AgentConfig and passes it to BaseAgent.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Wave-1 Auditor HIGH-1: explicit sentinel values for the dev defaults so we
# can hard-fail when the same string ships into staging/prod.
_INSECURE_DEV_PG_URL = "postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr"
_INSECURE_DEV_REDIS_URL = "redis://127.0.0.1:6379/0"
_INSECURE_DEV_OTEL_URL = "http://localhost:4318"


class Environment(str, Enum):
    """Deployment environment selector."""

    dev = "dev"
    staging = "staging"
    prod = "prod"


class AgentConfig(BaseSettings):
    """Runtime configuration for a single OptionsR agent.

    All fields can be overridden via environment variables prefixed with
    ``OPTIONSR_``.  Example: ``OPTIONSR_LOG_LEVEL=DEBUG``.

    Attributes:
        agent_name: Unique human-readable name used in logs, metrics, and
            Redis heartbeat keys (e.g. ``"orchestrator"``).
        postgres_url: asyncpg-compatible DSN for the shared Postgres instance.
            Example: ``postgresql://optionsr:pw@127.0.0.1:5432/optionsr``.
        redis_url: redis-py-compatible URL.
            Example: ``redis://127.0.0.1:6379/0``.
        otel_endpoint: OTLP HTTP endpoint for span + metric export.
            Example: ``http://jaeger:4318/v1/traces``.
        log_level: Python logging level string (DEBUG/INFO/WARNING/ERROR).
        port: TCP port the agent's uvicorn server binds to.
        env: Deployment environment — controls log renderer (JSON in prod,
            console in dev/staging).
        heartbeat_ttl_s: Redis TTL in seconds for heartbeat keys (Lock 15: 30s).
        heartbeat_interval_s: How often the HeartbeatMixin writes to Redis
            (Lock 15: 10s).
    """

    model_config = SettingsConfigDict(
        env_prefix="OPTIONSR_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    agent_name: str = Field(..., description="Unique agent name")
    postgres_url: str = Field(
        default=_INSECURE_DEV_PG_URL,
        description=(
            "asyncpg DSN for Postgres. The default is an INSECURE DEV-ONLY "
            "value. The model_validator below hard-fails when env != dev and "
            "this default is still in place. (Wave-1 Auditor HIGH-1.)"
        ),
    )
    redis_url: str = Field(
        default=_INSECURE_DEV_REDIS_URL,
        description="redis-py URL. INSECURE DEV-ONLY default; rejected when env != dev.",
    )
    otel_endpoint: str = Field(
        default=_INSECURE_DEV_OTEL_URL,
        description="OTLP HTTP base URL. INSECURE DEV-ONLY default; rejected when env != dev.",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        description="Python log level",
    )
    port: int = Field(
        default=8000,
        ge=1024,
        le=65535,
        description="TCP port for uvicorn",
    )
    env: Environment = Field(
        default=Environment.dev,
        description="Deployment environment",
    )
    heartbeat_ttl_s: int = Field(
        default=30,
        ge=5,
        description="Redis TTL in seconds for heartbeat keys",
    )
    heartbeat_interval_s: int = Field(
        default=10,
        ge=1,
        description="Interval in seconds between heartbeat writes",
    )
    pg_pool_min_size: int = Field(
        default=2,
        ge=1,
        description="Min asyncpg pool size per agent (Lock 16: 7 agents x 20 = 140 < 200)",
    )
    pg_pool_max_size: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Max asyncpg pool size per agent (Lock 16 ceiling)",
    )
    build_version: str = Field(
        default="0.1.0",
        description="Semver build version emitted on heartbeats",
    )

    @field_validator("agent_name")
    @classmethod
    def _agent_name_must_be_slug(cls, v: str) -> str:
        """Enforce lowercase-slug format to avoid Redis / OTEL key collisions.

        Wave-1 Auditor LOW: rejects pure-numeric names (e.g. ``"123"``).
        """
        if not v or not v.replace("-", "").replace("_", "").isalnum():
            raise ValueError(f"agent_name must be a non-empty alphanumeric slug, got {v!r}")
        if v.replace("-", "").replace("_", "").isdigit():
            raise ValueError(f"agent_name must contain at least one non-digit, got {v!r}")
        return v.lower()

    @model_validator(mode="after")
    def _reject_dev_defaults_outside_dev(self) -> AgentConfig:
        """Wave-1 Auditor HIGH-1: hard-fail when staging/prod ships dev defaults.

        Local pytest fixtures (``env=Environment.dev``) keep working with the
        baked-in defaults. Any deploy with ``OPTIONSR_ENV=staging|prod`` that
        forgets to set ``OPTIONSR_POSTGRES_URL`` / ``OPTIONSR_REDIS_URL`` /
        ``OPTIONSR_OTEL_ENDPOINT`` will refuse to construct — surfacing the
        misconfiguration immediately at process boot rather than silently
        connecting with a known-weak credential.
        """
        if self.env == Environment.dev:
            return self
        offenders: list[str] = []
        if self.postgres_url == _INSECURE_DEV_PG_URL:
            offenders.append("OPTIONSR_POSTGRES_URL")
        if self.redis_url == _INSECURE_DEV_REDIS_URL:
            offenders.append("OPTIONSR_REDIS_URL")
        if self.otel_endpoint == _INSECURE_DEV_OTEL_URL:
            offenders.append("OPTIONSR_OTEL_ENDPOINT")
        if offenders:
            raise ValueError(
                f"Refusing to start in env={self.env.value} with insecure "
                f"dev defaults. Set: {', '.join(offenders)}"
            )
        return self
