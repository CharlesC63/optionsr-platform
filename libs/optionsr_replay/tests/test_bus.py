"""Unit tests for :mod:`optionsr_replay.bus`."""

from __future__ import annotations

from typing import Any

import pytest
from optionsr_replay.bus import EventBus, EventEnvelope
from optionsr_replay.tracing import make_tracer_provider


@pytest.mark.asyncio
async def test_publish_injects_traceparent_when_inside_span() -> None:
    provider, _mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    parent_tracer = provider.get_tracer("optionsr.parent")

    with parent_tracer.start_as_current_span("orchestrator.tick"):
        env = await bus.publish("events.schedule", {"cadence": "eod_reconcile"})

    assert "traceparent" in env.payload
    assert env.seq == 0
    provider.shutdown()


@pytest.mark.asyncio
async def test_publish_no_traceparent_when_no_active_span() -> None:
    provider, _mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    env = await bus.publish("events.schedule", {"cadence": "eod_reconcile"})
    assert "traceparent" not in env.payload
    provider.shutdown()


@pytest.mark.asyncio
async def test_subscribe_runs_handler_under_child_span() -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    parent_tracer = provider.get_tracer("optionsr.parent")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))

    async def h(channel: str, payload: dict[str, Any]) -> None:
        return

    bus.subscribe("events.schedule", h, span_name="monitor.eod_reconcile")
    with parent_tracer.start_as_current_span("orchestrator.tick"):
        await bus.publish("events.schedule", {"cadence": "eod_reconcile"})
    provider.shutdown()

    names = [s.name for s in mem.spans]
    assert "monitor.eod_reconcile" in names
    assert "orchestrator.tick" in names
    # All spans share one trace id
    trace_ids = {s.get_span_context().trace_id for s in mem.spans}
    assert len(trace_ids) == 1


@pytest.mark.asyncio
async def test_subscribe_default_span_name_strips_events_prefix() -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))

    async def h(channel: str, payload: dict[str, Any]) -> None:
        return

    bus.subscribe("events.foo", h)
    await bus.publish("events.foo", {})
    provider.shutdown()
    assert "foo" in [s.name for s in mem.spans]


@pytest.mark.asyncio
async def test_publish_deep_copies_payload() -> None:
    """Caller mutations after publish must not bleed into the recorded envelope."""
    provider, _mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    payload = {"foo": ["a", "b"]}
    env = await bus.publish("events.test", payload)
    payload["foo"].append("c")  # mutate after publish
    assert env.payload["foo"] == ["a", "b"]
    provider.shutdown()


@pytest.mark.asyncio
async def test_publish_assigns_monotonic_seq() -> None:
    provider, _ = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    seqs = []
    for _ in range(3):
        env = await bus.publish("events.test", {})
        seqs.append(env.seq)
    assert seqs == [0, 1, 2]
    provider.shutdown()


@pytest.mark.asyncio
async def test_handler_exception_recorded_on_span_then_reraised() -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))

    class BoomError(RuntimeError):
        pass

    async def bad(channel: str, payload: dict[str, Any]) -> None:
        raise BoomError("nope")

    bus.subscribe("events.broken", bad)
    with pytest.raises(BoomError):
        await bus.publish("events.broken", {})
    provider.shutdown()
    # span recorded the exception
    span = next(s for s in mem.spans if s.name == "broken")
    assert span.status.status_code.name == "ERROR"


@pytest.mark.asyncio
async def test_attach_recorder_after_construction() -> None:
    provider, _ = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))

    class Sink:
        def __init__(self) -> None:
            self.envs: list[EventEnvelope] = []

        def on_publish(self, env: EventEnvelope) -> None:
            self.envs.append(env)

    sink = Sink()
    bus.attach_recorder(sink)
    await bus.publish("events.x", {"hi": 1})
    assert len(sink.envs) == 1
    provider.shutdown()


@pytest.mark.asyncio
async def test_multiple_handlers_same_channel_run_in_order() -> None:
    provider, _ = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))

    order: list[str] = []

    async def first(channel: str, payload: dict[str, Any]) -> None:
        order.append("first")

    async def second(channel: str, payload: dict[str, Any]) -> None:
        order.append("second")

    bus.subscribe("events.fanout", first, span_name="h.first")
    bus.subscribe("events.fanout", second, span_name="h.second")
    await bus.publish("events.fanout", {})
    provider.shutdown()
    assert order == ["first", "second"]
