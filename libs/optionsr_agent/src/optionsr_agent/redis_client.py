"""RedisClient — async wrapper around redis.asyncio for OptionsR agents.

Provides the canonical set of Redis operations used by the agent platform:
key-value with TTL, pub/sub channel messaging, and async context-manager
lifecycle.

Usage::

    async with RedisClient.from_url("redis://localhost:6379/0") as client:
        await client.set_with_ttl("heartbeat:orchestrator", "ok", ttl_s=30)
        val = await client.get("heartbeat:orchestrator")
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine
from typing import Any

import redis.asyncio as aioredis


class RedisClient:
    """Async Redis client wrapping ``redis.asyncio.Redis``.

    All operations are async-safe.  The client holds a single connection via
    the underlying redis-py connection pool.

    Attributes:
        _redis: The underlying ``redis.asyncio.Redis`` instance.
    """

    def __init__(self, redis_instance: aioredis.Redis[Any]) -> None:  # type: ignore[type-arg,unused-ignore]
        """Wrap an existing ``redis.asyncio.Redis`` instance.

        Prefer :meth:`from_url` for normal construction.

        Args:
            redis_instance: Pre-constructed ``redis.asyncio.Redis`` object.
        """
        self._redis: aioredis.Redis[Any] = redis_instance  # type: ignore[type-arg,unused-ignore]

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def from_url(cls, url: str, **kwargs: Any) -> RedisClient:
        """Construct a RedisClient from a redis:// URL.

        Args:
            url: Redis connection URL, e.g. ``redis://localhost:6379/0``.
            **kwargs: Additional keyword arguments forwarded to
                ``redis.asyncio.from_url``.

        Returns:
            A new :class:`RedisClient` instance.
        """
        r = aioredis.from_url(url, decode_responses=True, **kwargs)
        return cls(r)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def aclose(self) -> None:
        """Close the underlying Redis connection pool.

        After calling this method the client must not be used.
        """
        # ``aclose`` is the redis-py 5+ name; older stubs expose ``close``.
        close_fn = getattr(self._redis, "aclose", None) or self._redis.close
        await close_fn()

    async def __aenter__(self) -> RedisClient:
        """Support async context manager use."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """Close on context manager exit."""
        await self.aclose()

    # ------------------------------------------------------------------
    # Key-value operations
    # ------------------------------------------------------------------

    async def set_with_ttl(self, key: str, value: str, ttl_s: int) -> None:
        """Set a string key with an absolute TTL.

        Args:
            key: Redis key name.
            value: String value to store.  Complex objects should be
                JSON-serialised by the caller before passing.
            ttl_s: Time-to-live in seconds.  Must be ≥ 1.
        """
        await self._redis.set(key, value, ex=ttl_s)

    async def get(self, key: str) -> str | None:
        """Fetch the value for *key*, returning ``None`` if absent or expired.

        Args:
            key: Redis key name.

        Returns:
            The string value, or ``None`` if the key does not exist.
        """
        result: str | None = await self._redis.get(key)
        return result

    async def get_with_default(self, key: str, default: str) -> str:
        """Fetch *key*, falling back to *default* if absent.

        Args:
            key: Redis key name.
            default: Value to return when the key is absent.

        Returns:
            The stored string value or *default*.
        """
        val = await self.get(key)
        return val if val is not None else default

    async def delete(self, key: str) -> int:
        """Delete *key* and return the number of keys actually deleted.

        Args:
            key: Redis key name.

        Returns:
            ``1`` if the key existed and was deleted; ``0`` otherwise.
        """
        result: int = await self._redis.delete(key)
        return result

    async def hset_with_ttl(self, key: str, field: str, value: str, ttl_s: int) -> None:
        """Set a hash field *key*/*field* to *value* with a TTL on the key.

        Uses HSET + EXPIRE in a pipeline so the TTL is refreshed on every
        write (last-writer semantics for the key TTL).

        Args:
            key: Redis hash key name.
            field: Hash field name (e.g. breaker name).
            value: String value to store.
            ttl_s: Time-to-live in seconds for the entire hash key.
        """
        async with self._redis.pipeline() as pipe:
            pipe.hset(key, field, value)
            pipe.expire(key, ttl_s)
            await pipe.execute()

    async def hget(self, key: str, field: str) -> str | None:
        """Get the value of hash field *field* at *key*.

        Args:
            key: Redis hash key name.
            field: Hash field name.

        Returns:
            The stored string value, or ``None`` if absent.
        """
        result: str | None = await self._redis.hget(key, field)  # type: ignore[misc,unused-ignore]
        return result

    async def hgetall(self, key: str) -> dict[str, str]:
        """Return all fields and values of the hash at *key*.

        Args:
            key: Redis hash key name.

        Returns:
            Dict of field name → value.  Empty dict if key absent.
        """
        result: dict[str, str] = await self._redis.hgetall(key)  # type: ignore[misc,unused-ignore]
        return result

    # ------------------------------------------------------------------
    # Pub/sub operations
    # ------------------------------------------------------------------

    async def publish(self, channel: str, payload: dict[str, Any] | str) -> int:
        """Publish a message to *channel*.

        Args:
            channel: Redis pub/sub channel name.
            payload: Message body.  Dicts are JSON-serialised automatically.

        Returns:
            Number of subscribers that received the message.
        """
        message = json.dumps(payload) if isinstance(payload, dict) else payload
        result: int = await self._redis.publish(channel, message)
        return result

    async def subscribe(
        self,
        channel: str,
        handler: Callable[[str, str], Coroutine[Any, Any, None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Subscribe to *channel* and call *handler* for each message.

        This coroutine runs until *stop_event* is set (or forever if
        *stop_event* is ``None``).  It creates a separate ``PubSub``
        connection; callers that need to multiplex many channels should
        call this method once per channel or manage ``PubSub`` directly.

        Args:
            channel: Redis pub/sub channel to listen on.
            handler: Async callback ``(channel, message) -> None``.
            stop_event: When set, the subscription loop exits cleanly.
        """
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(channel)
        try:
            while stop_event is None or not stop_event.is_set():
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.1)
                if msg is not None:
                    raw_data = msg.get("data", "")
                    data: str = raw_data.decode() if isinstance(raw_data, bytes) else str(raw_data)
                    await handler(channel, data)
                elif stop_event is not None and stop_event.is_set():
                    break
                else:
                    await asyncio.sleep(0)
        finally:
            await pubsub.unsubscribe(channel)
            close_fn = getattr(pubsub, "aclose", None) or pubsub.close
            await close_fn()
