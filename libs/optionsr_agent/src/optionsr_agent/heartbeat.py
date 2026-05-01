"""HeartbeatMixin — periodic Redis heartbeat for OptionsR agents.

Every OptionsR agent mixes in :class:`HeartbeatMixin` to write a TTL-keyed
value to Redis every :attr:`~optionsr_agent.config.AgentConfig.heartbeat_interval_s`
seconds.  The Orchestrator polls these keys to detect stale agents.

Key format (Lock 15): ``heartbeat:{agent_id}``
TTL (Lock 15): 30 seconds (configurable via ``AgentConfig.heartbeat_ttl_s``)
Write cadence (Lock 15): 10 seconds (configurable via ``AgentConfig.heartbeat_interval_s``)

Usage::

    class MyAgent(HeartbeatMixin, BaseAgent):
        ...

    # HeartbeatMixin.start_heartbeat() is called by BaseAgent.lifespan
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import uuid

from opentelemetry import trace

from optionsr_agent.redis_client import RedisClient

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)


class HeartbeatMixin:
    """Mixin that adds a periodic Redis heartbeat to any OptionsR agent.

    Intended to be mixed into :class:`~optionsr_agent.base.BaseAgent` or
    any class that exposes:

    - ``self._redis_client: RedisClient``
    - ``self.config.agent_name: str``
    - ``self.config.heartbeat_ttl_s: int``
    - ``self.config.heartbeat_interval_s: int``

    Attributes:
        _heartbeat_task: Background asyncio task, or ``None`` if not started.
        _heartbeat_stop: Event used to request a clean shutdown of the task.
    """

    _heartbeat_task: asyncio.Task[None] | None
    _heartbeat_stop: asyncio.Event

    def _init_heartbeat(self) -> None:
        """Initialise mixin state.  Must be called before ``start_heartbeat``."""
        self._heartbeat_task = None
        self._heartbeat_stop = asyncio.Event()

    def start_heartbeat(self) -> None:
        """Spawn the heartbeat background task.

        Safe to call multiple times — calling when already running is a no-op.
        Requires a running event loop.
        """
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            return
        self._heartbeat_stop.clear()
        # Wave-1 Auditor MED-1: get_running_loop() is the supported async path.
        loop = asyncio.get_running_loop()
        self._heartbeat_task = loop.create_task(
            self._heartbeat_loop(),
            name=f"heartbeat:{self.config.agent_name}",  # type: ignore[attr-defined]
        )

    async def stop_heartbeat(self) -> None:
        """Signal the heartbeat task to stop and await its completion.

        Safe to call when the task is not running.
        """
        self._heartbeat_stop.set()
        if self._heartbeat_task is not None:
            try:
                await asyncio.wait_for(self._heartbeat_task, timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                self._heartbeat_task.cancel()
            self._heartbeat_task = None

    async def _heartbeat_loop(self) -> None:
        """Continuously write heartbeat keys to Redis until stopped.

        Wave-1 fix HIGH-2 / Quant-C F-BLK-3: payload now conforms to
        ``heartbeat.v1.json`` (additionalProperties: false). Required keys:
        ``trace_id``, ``schema_version``, ``emitted_at``, ``agent_id``,
        ``status``. Optional ``build_version`` is included when the agent
        config provides one.
        """
        agent_name: str = self.config.agent_name  # type: ignore[attr-defined]
        redis: RedisClient = self._redis_client  # type: ignore[attr-defined]
        ttl_s: int = self.config.heartbeat_ttl_s  # type: ignore[attr-defined]
        interval_s: int = self.config.heartbeat_interval_s  # type: ignore[attr-defined]
        build_version: str | None = getattr(self.config, "build_version", None)  # type: ignore[attr-defined]
        key = f"heartbeat:{agent_name}"

        # Wave-1 Auditor MED-2: spawn the stop-waiter ONCE outside the loop.
        stop_waiter: asyncio.Task[bool] | None = None

        try:
            while not self._heartbeat_stop.is_set():
                with _tracer.start_as_current_span(f"heartbeat.{agent_name}") as span:
                    span_ctx = span.get_span_context()
                    # Lock 15: every emitted message carries a trace_id.
                    if span_ctx.is_valid:
                        trace_uuid = str(uuid.UUID(int=span_ctx.trace_id))
                    else:
                        trace_uuid = str(uuid.uuid4())
                    body: dict[str, str | int] = {
                        "trace_id": trace_uuid,
                        "schema_version": 1,
                        "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
                        "agent_id": agent_name,
                        "status": "ok",
                    }
                    if build_version:
                        body["build_version"] = build_version
                    payload = json.dumps(body)
                    try:
                        await redis.set_with_ttl(key, payload, ttl_s=ttl_s)
                    except Exception as exc:
                        logger.warning(
                            "heartbeat_write_failed",
                            extra={"agent": agent_name, "error": str(exc)},
                        )

                if stop_waiter is None or stop_waiter.done():
                    stop_waiter = asyncio.create_task(
                        self._heartbeat_stop.wait(),
                        name=f"heartbeat-stop-waiter:{agent_name}",
                    )
                try:
                    await asyncio.wait_for(
                        asyncio.shield(stop_waiter),
                        timeout=float(interval_s),
                    )
                    # stop was set during the wait — exit
                    break
                except TimeoutError:
                    # Normal case: interval elapsed, loop again
                    pass
        finally:
            if stop_waiter is not None and not stop_waiter.done():
                stop_waiter.cancel()
