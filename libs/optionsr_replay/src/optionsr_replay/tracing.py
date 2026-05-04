"""Tracer provider factory + W3C traceparent helpers + in-memory span store.

This module intentionally does **not** mutate the global OTel state. Each
call to :func:`make_tracer_provider` returns a fresh
:class:`~opentelemetry.sdk.trace.TracerProvider` plus an
:class:`InMemorySpans` exporter that captures every span emitted by that
provider. Callers can either keep the provider local (for tests) or
register it as the global one via
``opentelemetry.trace.set_tracer_provider``.

The W3C ``traceparent`` propagator is the single mechanism by which
context flows across the in-process event bus and across any future
network hop. We use the SDK's :class:`TraceContextTextMapPropagator`
unchanged.
"""

from __future__ import annotations

from typing import Any

from opentelemetry import context as ot_context
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


class InMemorySpans(SpanExporter):
    """Span exporter that retains every span in memory.

    Test-only / replay-only. Not safe for production export volumes — use
    the OTLP exporter (already wired in :class:`OTELMixin`) for real
    deployments.

    Attributes:
        spans: Ordered list of every :class:`ReadableSpan` exported.
    """

    def __init__(self) -> None:
        self.spans: list[ReadableSpan] = []
        self._shutdown = False

    def export(self, spans: list[ReadableSpan]) -> SpanExportResult:  # type: ignore[override]
        """Append *spans* to the in-memory buffer.

        Args:
            spans: Batch of finished spans handed in by the SDK.

        Returns:
            :data:`SpanExportResult.SUCCESS` always.
        """
        if self._shutdown:
            return SpanExportResult.FAILURE
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        """Mark the exporter as shut down. Subsequent exports return FAILURE."""
        self._shutdown = True

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """No-op — buffer is synchronous so nothing to flush.

        Args:
            timeout_millis: Ignored.

        Returns:
            ``True`` always.
        """
        return True

    def reset(self) -> None:
        """Clear the buffer. Useful when reusing an exporter across runs."""
        self.spans.clear()


def make_tracer_provider(
    service_name: str,
    service_version: str,
    optionsr_phase: str,
    *,
    extra_resource_attrs: dict[str, str] | None = None,
) -> tuple[TracerProvider, InMemorySpans]:
    """Build a fresh :class:`TracerProvider` + :class:`InMemorySpans` exporter.

    Resource attributes always include:

    - ``service.name``
    - ``service.version``
    - ``optionsr.phase``

    The provider uses :class:`SimpleSpanProcessor` so every span is
    exported synchronously when it ends — no batching, deterministic for
    replay.

    Args:
        service_name: e.g. ``"optionsr.monitor"``. Becomes ``service.name``.
        service_version: Semver string. Becomes ``service.version``.
        optionsr_phase: Phase tag, e.g. ``"phase-7"`` or ``"phase-7.5"``.
        extra_resource_attrs: Optional additional resource attributes.

    Returns:
        ``(provider, in_memory_exporter)`` — caller owns both.
    """
    attrs: dict[str, Any] = {
        "service.name": service_name,
        "service.version": service_version,
        "optionsr.phase": optionsr_phase,
    }
    if extra_resource_attrs:
        attrs.update(extra_resource_attrs)

    resource = Resource.create(attrs)
    provider = TracerProvider(resource=resource)
    exporter = InMemorySpans()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


# ---------------------------------------------------------------------------
# W3C traceparent inject / extract helpers
# ---------------------------------------------------------------------------

_PROPAGATOR = TraceContextTextMapPropagator()


def inject_traceparent(carrier: dict[str, Any]) -> dict[str, Any]:
    """Inject the **current** OTel context into *carrier* as ``traceparent``.

    Mutates and returns *carrier* in place for ergonomic chaining. If
    no span is active the carrier is returned unchanged (no
    ``traceparent`` key added). This means events published outside any
    span produce a fresh root trace on the consumer side, which is the
    correct W3C behaviour.

    Args:
        carrier: Dict to inject into. Typically the event payload.

    Returns:
        The same *carrier* with ``traceparent`` (and possibly
        ``tracestate``) keys added.
    """
    _PROPAGATOR.inject(carrier)
    return carrier


def extract_traceparent(carrier: dict[str, Any]) -> ot_context.Context:
    """Extract a parent OTel :class:`Context` from *carrier*.

    If the carrier has no ``traceparent`` key the returned context is
    empty — starting a span in it produces a new root trace.

    Args:
        carrier: Dict to extract from. Typically the event payload.

    Returns:
        An OTel context that can be passed to ``tracer.start_as_current_span(context=...)``.
    """
    return _PROPAGATOR.extract(carrier)


def get_active_traceparent() -> str | None:
    """Return the current span's W3C ``traceparent`` string, or ``None``.

    Useful for logging / debugging. Returns ``None`` when no span is active.

    Returns:
        The 4-part ``00-<trace>-<span>-<flags>`` string, or ``None``.
    """
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if not ctx.is_valid:
        return None
    return f"00-{ctx.trace_id:032x}-{ctx.span_id:016x}-{ctx.trace_flags:02x}"
