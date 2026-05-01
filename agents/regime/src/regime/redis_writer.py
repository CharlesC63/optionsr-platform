"""Redis ``regime:context:current`` writer for the Regime Agent.

F-I-01 (Wave-4 fix): the Regime Agent's classifier-derived snapshot is now
written to its **own** Redis key, ``regime:context:current``, separate from
the Wave-3 Orchestrator-owned ``context:current`` key. This avoids the
key-collision and TTL-conflation that arose when both agents wrote the
same key with different schemas and different TTLs (60s vs 300s) —
Execution's freshness check on the live ``context:current`` is preserved,
and Risk/Execution can optionally read the new snapshot key as a richer
superset.

Design contract:

- Key: ``regime:context:current`` (string).
- Value: JSON-encoded :class:`regime_context.v1` payload.
- TTL: configurable via :class:`RegimeSettings.context_ttl_s` (default 300s).
- The payload is validated against ``regime_context.v1.json`` before write
  so a corrupt classifier output never reaches Risk/Execution.

The agent additionally publishes the same payload via Redis pub/sub on
``events.regime_context`` (separate from Orchestrator's
``events.context``) so subscribers can react without polling. That call
lives in :mod:`regime.agent` — this module is intentionally narrow:
serialise + validate + ``SET ... EX``.
"""

from __future__ import annotations

import json
from typing import Any

from optionsr_agent.redis_client import RedisClient
from optionsr_agent.schema_loader import SchemaLoader

CONTEXT_KEY = "regime:context:current"
"""The dedicated Regime-Agent snapshot key (F-I-01).

Replaces the legacy collision with Orchestrator's ``context:current``.
"""

CONTEXT_PUBSUB_CHANNEL = "events.regime_context"
"""Pub/sub channel used by the Regime Agent (separate from
``events.context`` which is owned by Orchestrator)."""

REGIME_CONTEXT_MESSAGE_TYPE = "regime_context"
"""Schema key for :func:`SchemaLoader.validate`."""


class RedisContextWriter:
    """Validates and writes regime context payloads to Redis.

    The class is intentionally stateless beyond the schema loader and TTL,
    so a single instance is safe to share across the agent's tasks.

    Attributes:
        _schema_loader: Validates payloads against ``regime_context.v1``.
        _ttl_s: TTL applied to every ``SET`` (default 300s).
    """

    def __init__(
        self,
        schema_loader: SchemaLoader,
        ttl_s: int = 300,
    ) -> None:
        """Initialise the writer.

        Args:
            schema_loader: Loader pre-populated with ``regime_context.v1``.
            ttl_s: Time-to-live applied to ``regime:context:current`` (seconds).
                Must be positive.

        Raises:
            ValueError: If *ttl_s* <= 0.
        """
        if ttl_s <= 0:
            raise ValueError(f"ttl_s must be positive, got {ttl_s}")
        self._schema_loader = schema_loader
        self._ttl_s = ttl_s

    @property
    def ttl_s(self) -> int:
        """The TTL (in seconds) applied to every ``regime:context:current`` write."""
        return self._ttl_s

    async def write(
        self,
        client: RedisClient,
        payload: dict[str, Any],
    ) -> None:
        """Validate *payload* and write it to ``regime:context:current``.

        Args:
            client: Connected :class:`RedisClient`.
            payload: A dict matching ``regime_context.v1.json``.

        Raises:
            ContractValidationError: If *payload* does not validate.
        """
        # Validate before serialising — fail loud on a contract violation.
        self._schema_loader.validate(
            REGIME_CONTEXT_MESSAGE_TYPE,
            payload,
            schema_version=1,
        )
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        # F-I-01: write to the regime-owned key, not Orchestrator's
        # ``context:current``.
        await client.set_with_ttl(CONTEXT_KEY, encoded, ttl_s=self._ttl_s)

    async def publish(
        self,
        client: RedisClient,
        payload: dict[str, Any],
    ) -> int:
        """Publish *payload* to the ``events.context`` pub/sub channel.

        This is a separate step from :meth:`write` because the channel is
        a fan-out signal whereas the key is a durable read-cache. Some
        deployments turn off pub/sub but keep the key.

        Args:
            client: Connected :class:`RedisClient`.
            payload: A dict matching ``regime_context.v1.json``.

        Returns:
            The number of pub/sub subscribers that received the message.
        """
        return await client.publish(CONTEXT_PUBSUB_CHANNEL, payload)


__all__ = [
    "CONTEXT_KEY",
    "CONTEXT_PUBSUB_CHANNEL",
    "REGIME_CONTEXT_MESSAGE_TYPE",
    "RedisContextWriter",
]
