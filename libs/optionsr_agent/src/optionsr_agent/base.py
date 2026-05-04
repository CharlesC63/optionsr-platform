"""BaseAgent — abstract base class for all OptionsR runtime agents.

Every agent service (Orchestrator, Regime, Hypothesis, Signal Research, Risk,
Execution, Monitor) subclasses :class:`BaseAgent`.  The base class:

- Constructs a FastAPI app with ``/health``, ``/version``, and ``/metrics``
  endpoints.
- Sets up ``structlog`` JSON/console structured logging.
- Sets up OpenTelemetry via :class:`~optionsr_agent.otel_mixin.OTELMixin`.
- Manages a Redis heartbeat via :class:`~optionsr_agent.heartbeat.HeartbeatMixin`.
- Exposes an async lifespan context manager consumed by the app.

**Lifecycle contract**::

    agent = MyAgent(config)
    # App is ready to uvicorn.run(agent.app, ...) — server not auto-started.
    # lifespan wires startup/shutdown hooks to the FastAPI lifespan protocol.

Subclasses must implement :meth:`run_forever`.

Usage::

    class RegimeAgent(BaseAgent):
        async def run_forever(self) -> None:
            async for _ in self._tick(interval_s=3600):
                await self._classify_regime()

    agent = RegimeAgent(config=AgentConfig(agent_name="regime", ...))
    uvicorn.run(agent.app, host="0.0.0.0", port=agent.config.port)
"""

from __future__ import annotations

import abc
import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from importlib.metadata import version as pkg_version
from typing import Any

import structlog
from fastapi import FastAPI
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.requests import Request
from starlette.responses import Response

from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.heartbeat import HeartbeatMixin
from optionsr_agent.otel_mixin import OTELMixin
from optionsr_agent.redis_client import RedisClient

try:
    _PACKAGE_VERSION = pkg_version("optionsr-agent")
except Exception:
    _PACKAGE_VERSION = "0.0.0"


def _configure_structlog(log_level: str, env: Environment) -> None:
    """Configure structlog for JSON output (prod) or console output (dev).

    Args:
        log_level: Python logging level string (e.g. ``"INFO"``).
        env: Deployment environment; determines renderer.
    """
    level = getattr(logging, log_level, logging.INFO)
    logging.basicConfig(level=level, format="%(message)s")

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if env == Environment.prod:
        renderer: Any = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=False)

    structlog.configure(
        processors=[*shared_processors, renderer],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


class BaseAgent(OTELMixin, HeartbeatMixin, abc.ABC):
    """Abstract base class for all OptionsR runtime agents.

    Subclasses **must** implement :meth:`run_forever`.

    Attributes:
        config: The resolved :class:`~optionsr_agent.config.AgentConfig`.
        app: The FastAPI application.  Pass to ``uvicorn.run``; do not call
            ``uvicorn.run`` from this class.
        log: A bound structlog logger tagged with the agent name.
        _redis_client: Lazily initialised :class:`~optionsr_agent.redis_client.RedisClient`.
    """

    def __init__(self, config: AgentConfig) -> None:
        """Initialise base agent.

        Args:
            config: Resolved agent configuration.
        """
        self.config = config
        self._redis_client: RedisClient = RedisClient.from_url(config.redis_url)

        # Init mixin state
        self._init_heartbeat()
        self._init_otel()

        # Configure logging
        _configure_structlog(config.log_level, config.env)
        self.log: structlog.stdlib.BoundLogger = structlog.get_logger(config.agent_name)

        # Build the FastAPI app — server NOT started here
        self.app: FastAPI = self._build_app()
        self._run_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # Abstract interface
    # ------------------------------------------------------------------

    @abc.abstractmethod
    async def run_forever(self) -> None:
        """Agent-specific main loop.

        This is the entry point for the agent's work.  It should run
        indefinitely (or until cancelled).  BaseAgent does not call this
        automatically; subclasses invoke it from a background task started in
        the lifespan hook.

        Example::

            async def run_forever(self) -> None:
                async for _ in self._tick(interval_s=3600):
                    await self._do_work()
        """

    # ------------------------------------------------------------------
    # App factory
    # ------------------------------------------------------------------

    def _build_app(self) -> FastAPI:
        """Construct and return the FastAPI application.

        Wires the lifespan context manager and registers standard endpoints.
        Instrumentation (OTEL) is applied via :meth:`setup_otel`.

        Returns:
            A configured :class:`fastapi.FastAPI` instance.
        """
        app = FastAPI(
            title=f"OptionsR Agent — {self.config.agent_name}",
            version=_PACKAGE_VERSION,
            lifespan=self.lifespan,
        )
        self._register_routes(app)
        return app

    def _register_routes(self, app: FastAPI) -> None:
        """Register standard agent endpoints onto *app*.

        Endpoints added:
        - ``GET /health`` — liveness probe.
        - ``GET /version`` — version info.
        - ``GET /metrics`` — Prometheus metrics exposition.

        Args:
            app: The FastAPI application to register routes on.
        """

        agent_name = self.config.agent_name

        @app.get("/health")
        async def health() -> dict[str, Any]:
            """Liveness check used by ECS health probes and bootstrap scripts."""
            return {
                "agent": agent_name,
                "status": "ok",
                "version": _PACKAGE_VERSION,
            }

        @app.get("/version")
        async def agent_version() -> dict[str, str]:
            """Return agent name and package version."""
            return {"agent": agent_name, "version": _PACKAGE_VERSION}

        @app.get("/metrics")
        async def metrics(_request: Request) -> Response:
            """Prometheus text-format metrics exposition."""
            return Response(
                content=generate_latest(),
                media_type=CONTENT_TYPE_LATEST,
            )

    # ------------------------------------------------------------------
    # Lifespan
    # ------------------------------------------------------------------

    @asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncGenerator[None, None]:
        """FastAPI lifespan context manager.

        Performs startup and shutdown in the correct order:

        Startup:
        1. Setup OTEL providers + instrumentation.
        2. Start Redis heartbeat task.
        3. Log agent alive.

        Shutdown:
        4. Stop heartbeat task.
        5. Flush + shutdown OTEL.
        6. Close Redis connection.
        7. Log agent shutdown.

        Args:
            app: The FastAPI application instance (passed by Starlette).

        Yields:
            Control back to Starlette while the application serves requests.
        """
        # --- Startup ---
        self.setup_otel(app)
        self.start_heartbeat()
        self.log.info(
            "agent_alive",
            agent=self.config.agent_name,
            version=_PACKAGE_VERSION,
            env=self.config.env.value,
        )

        try:
            yield
        finally:
            # --- Shutdown ---
            await self.stop_heartbeat()
            self.shutdown_otel()
            await self._redis_client.aclose()
            self.log.info("agent_shutdown", agent=self.config.agent_name)

    # ------------------------------------------------------------------
    # Helpers for subclasses
    # ------------------------------------------------------------------

    @staticmethod
    async def _tick(interval_s: float) -> AsyncGenerator[None, None]:
        """Async generator that yields at a fixed interval.

        Designed for use in :meth:`run_forever` implementations::

            async for _ in self._tick(interval_s=60):
                await self._do_work()

        Args:
            interval_s: Seconds between ticks.

        Yields:
            ``None`` on each tick (including immediately on first iteration).
        """
        while True:
            yield
            await asyncio.sleep(interval_s)
