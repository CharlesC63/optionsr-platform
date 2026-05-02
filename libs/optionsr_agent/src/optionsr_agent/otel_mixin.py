"""OTELMixin — OpenTelemetry provider setup for OptionsR agents.

Sets up the OTEL tracer provider, meter provider, and instruments FastAPI,
asyncpg, and redis.  The OTLP HTTP exporter targets Jaeger-compatible
collectors (Lock 15: OTLP HTTP, Jaeger-compatible).

Usage::

    class MyAgent(OTELMixin, BaseAgent):
        ...
    # OTELMixin.setup_otel() is called by BaseAgent before the app starts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

if TYPE_CHECKING:
    from fastapi import FastAPI


class OTELMixin:
    """Mixin that configures OpenTelemetry for an OptionsR agent.

    Intended to be mixed into :class:`~optionsr_agent.base.BaseAgent` or
    any class that exposes:

    - ``self.config.agent_name: str``
    - ``self.config.otel_endpoint: str``

    Call :meth:`setup_otel` early in the agent lifecycle (before serving
    requests) and pass the FastAPI ``app`` for automatic instrumentation.

    Attributes:
        _tracer_provider: The configured SDK tracer provider.
        _meter_provider: The configured SDK meter provider.
    """

    _tracer_provider: TracerProvider | None
    _meter_provider: MeterProvider | None

    def _init_otel(self) -> None:
        """Initialise mixin state to None before ``setup_otel`` is called."""
        self._tracer_provider = None
        self._meter_provider = None

    def setup_otel(self, app: FastAPI) -> None:
        """Configure OTEL providers and instrument *app*.

        Sets the global tracer and meter providers so that ``trace.get_tracer``
        and ``metrics.get_meter`` return properly configured instances
        throughout the process lifetime.

        Instruments:
        - FastAPI (HTTP server spans)
        - asyncpg (database query spans, best-effort — instrument may be
          absent in test environments)
        - redis (command spans, best-effort)

        Args:
            app: The FastAPI application to instrument with HTTP middleware
                spans.
        """
        agent_name: str = self.config.agent_name  # type: ignore[attr-defined]
        endpoint: str = self.config.otel_endpoint  # type: ignore[attr-defined]

        resource = Resource.create({"service.name": f"optionsr-{agent_name}"})

        # Tracer provider
        tracer_provider = TracerProvider(resource=resource)
        tracer_provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"))
        )
        trace.set_tracer_provider(tracer_provider)
        self._tracer_provider = tracer_provider

        # Meter provider
        metric_reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics"),
            export_interval_millis=30_000,
        )
        meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
        metrics.set_meter_provider(meter_provider)
        self._meter_provider = meter_provider

        # Instrument FastAPI
        FastAPIInstrumentor.instrument_app(app, tracer_provider=tracer_provider)

        # Instrument asyncpg — optional; may not be available in all envs
        self._try_instrument_asyncpg(tracer_provider)

        # Instrument redis — optional
        self._try_instrument_redis(tracer_provider)

    def _try_instrument_asyncpg(self, tracer_provider: TracerProvider) -> None:
        """Attempt to instrument asyncpg; silently skip if unavailable.

        Args:
            tracer_provider: The SDK tracer provider to attach spans to.
        """
        try:
            from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor

            AsyncPGInstrumentor().instrument(tracer_provider=tracer_provider)  # type: ignore[no-untyped-call,unused-ignore]
        except Exception:  # pragma: no cover
            pass

    def _try_instrument_redis(self, tracer_provider: TracerProvider) -> None:
        """Attempt to instrument redis; silently skip if unavailable.

        Args:
            tracer_provider: The SDK tracer provider to attach spans to.
        """
        try:
            from opentelemetry.instrumentation.redis import RedisInstrumentor

            RedisInstrumentor().instrument(tracer_provider=tracer_provider)
        except Exception:  # pragma: no cover
            pass

    def shutdown_otel(self) -> None:
        """Flush and shut down OTEL providers.

        Should be called during agent shutdown to ensure all spans and metrics
        are exported before the process exits.
        """
        if self._tracer_provider is not None:
            self._tracer_provider.shutdown()
        if self._meter_provider is not None:
            self._meter_provider.shutdown()
