"""optionsr-agent — shared base library for all OptionsR runtime agents.

Public API exports:
- :class:`BaseAgent` — abstract base class; subclass for every agent service.
- :class:`HeartbeatMixin` — Redis heartbeat mixin (already wired into BaseAgent).
- :class:`OTELMixin` — OpenTelemetry provider mixin (already wired into BaseAgent).
- :class:`OutboxClient` — Postgres transactional outbox.
- :class:`RedisClient` — async Redis wrapper.
- :class:`AgentConfig` — pydantic-settings config model.
- :class:`SchemaLoader` — JSON schema validator for message contracts.
"""

from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig
from optionsr_agent.heartbeat import HeartbeatMixin
from optionsr_agent.otel_mixin import OTELMixin
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.redis_client import RedisClient
from optionsr_agent.schema_loader import SchemaLoader

__all__ = [
    "AgentConfig",
    "BaseAgent",
    "HeartbeatMixin",
    "OTELMixin",
    "OutboxClient",
    "RedisClient",
    "SchemaLoader",
]
