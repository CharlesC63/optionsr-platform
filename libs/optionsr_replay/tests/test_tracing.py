"""Unit tests for :mod:`optionsr_replay.tracing`."""

from __future__ import annotations

import pytest
from optionsr_replay.tracing import (
    InMemorySpans,
    extract_traceparent,
    get_active_traceparent,
    inject_traceparent,
    make_tracer_provider,
)


def test_make_tracer_provider_resource_attrs() -> None:
    """Resource carries service.name + service.version + optionsr.phase."""
    provider, _exporter = make_tracer_provider(
        service_name="optionsr.foo",
        service_version="1.2.3",
        optionsr_phase="phase-7",
    )
    attrs = dict(provider.resource.attributes)
    assert attrs["service.name"] == "optionsr.foo"
    assert attrs["service.version"] == "1.2.3"
    assert attrs["optionsr.phase"] == "phase-7"
    provider.shutdown()


def test_make_tracer_provider_extra_attrs_merged() -> None:
    provider, _ = make_tracer_provider(
        "optionsr.bar",
        "0.1.0",
        "phase-7.5",
        extra_resource_attrs={"team": "quant"},
    )
    attrs = dict(provider.resource.attributes)
    assert attrs["team"] == "quant"
    assert attrs["service.name"] == "optionsr.bar"
    provider.shutdown()


def test_in_memory_spans_export_collects() -> None:
    """End-to-end: SimpleSpanProcessor → InMemorySpans → buffer grows."""
    provider, mem = make_tracer_provider("optionsr.t", "0", "p")
    t = provider.get_tracer("optionsr.t.test")
    with t.start_as_current_span("alpha"), t.start_as_current_span("beta"):
        pass
    provider.shutdown()
    names = [s.name for s in mem.spans]
    # Spans export in end-time order: beta closes before alpha
    assert names == ["beta", "alpha"]


def test_in_memory_spans_reset() -> None:
    mem = InMemorySpans()
    # Manually inject a fake span object — we only assert reset() empties.
    mem.spans.append(object())  # type: ignore[arg-type]
    assert len(mem.spans) == 1
    mem.reset()
    assert mem.spans == []


def test_in_memory_spans_force_flush_and_shutdown() -> None:
    mem = InMemorySpans()
    assert mem.force_flush() is True
    mem.shutdown()
    # After shutdown, export returns FAILURE
    from opentelemetry.sdk.trace.export import SpanExportResult

    assert mem.export([]) == SpanExportResult.FAILURE


def test_inject_traceparent_no_active_span_is_noop() -> None:
    """Outside any span, inject does not add traceparent (W3C-compliant)."""
    carrier: dict[str, object] = {"hello": "world"}
    out = inject_traceparent(carrier)
    assert out is carrier
    assert "traceparent" not in carrier


def test_inject_then_extract_round_trips_trace_id() -> None:
    """Inside a span, traceparent injection captures the active context."""
    provider, _mem = make_tracer_provider("optionsr.t", "0", "p")
    t = provider.get_tracer("optionsr.t.test")
    with t.start_as_current_span("root") as span:
        recorded_trace = span.get_span_context().trace_id
        carrier: dict[str, object] = {}
        inject_traceparent(carrier)
        assert "traceparent" in carrier
        assert isinstance(carrier["traceparent"], str)
        # Extract returns a Context. Start a new span under it; its
        # trace_id must equal the recorded one.
        ctx = extract_traceparent(carrier)
    # Outside the original span, attach the extracted ctx and confirm.
    with t.start_as_current_span("child", context=ctx) as child:
        child_trace = child.get_span_context().trace_id
    provider.shutdown()
    assert child_trace == recorded_trace


def test_extract_with_empty_carrier_yields_empty_context() -> None:
    """Empty carrier ⇒ a child span starts a fresh trace."""
    provider, _ = make_tracer_provider("optionsr.t", "0", "p")
    t = provider.get_tracer("optionsr.t.test")
    ctx = extract_traceparent({})
    with t.start_as_current_span("orphan", context=ctx) as span:
        assert span.get_span_context().is_valid
    provider.shutdown()


def test_get_active_traceparent_inside_and_outside() -> None:
    """Returns the current 4-part string inside a span, ``None`` outside."""
    assert get_active_traceparent() is None
    provider, _ = make_tracer_provider("optionsr.t", "0", "p")
    t = provider.get_tracer("optionsr.t.test")
    with t.start_as_current_span("active"):
        tp = get_active_traceparent()
        assert tp is not None
        assert tp.startswith("00-")
        # 4 dash-delimited parts
        assert len(tp.split("-")) == 4
    assert get_active_traceparent() is None
    provider.shutdown()


@pytest.mark.parametrize("svc,ver,phase", [("a", "0", "p"), ("b", "1.0", "phase-7.5")])
def test_make_tracer_provider_returns_distinct_exporters(svc: str, ver: str, phase: str) -> None:
    """Each call yields a fresh exporter — important for replay."""
    p1, e1 = make_tracer_provider(svc, ver, phase)
    p2, e2 = make_tracer_provider(svc, ver, phase)
    assert e1 is not e2
    p1.shutdown()
    p2.shutdown()
