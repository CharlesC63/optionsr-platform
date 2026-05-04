"""Unit tests for :mod:`optionsr_replay.replay`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from optionsr_replay.bus import EventBus
from optionsr_replay.recorder import Recorder
from optionsr_replay.replay import Replayer, _attr_keys, _compare, _edge_counts
from optionsr_replay.tracing import make_tracer_provider


@pytest.mark.asyncio
async def test_round_trip_record_then_replay_isomorphic(tmp_path: Path) -> None:
    """Record a deterministic flow then replay it; assert isomorphism."""

    async def topology(bus: EventBus) -> None:
        async def on_schedule(channel: str, payload: dict[str, Any]) -> None:
            await bus.publish("events.kill", {"kill_type": "live_dd_kill"})

        async def on_kill(channel: str, payload: dict[str, Any]) -> None:
            return

        bus.subscribe("events.schedule", on_schedule, span_name="monitor.eod_reconcile")
        bus.subscribe("events.kill", on_kill, span_name="risk.circuit_breaker")

    # Record
    provider, mem = make_tracer_provider("optionsr.rec", "0", "p")
    orch = provider.get_tracer("optionsr.orchestrator")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec = Recorder.start("test", bus, mem, seed=1)

    # Wire topology synchronously (factory is async to mirror Replayer signature)
    async def on_schedule(channel: str, payload: dict[str, Any]) -> None:
        await bus.publish("events.kill", {"kill_type": "live_dd_kill"})

    async def on_kill(channel: str, payload: dict[str, Any]) -> None:
        return

    bus.subscribe("events.schedule", on_schedule, span_name="monitor.eod_reconcile")
    bus.subscribe("events.kill", on_kill, span_name="risk.circuit_breaker")

    with orch.start_as_current_span("orchestrator.schedule_tick"):
        await bus.publish("events.schedule", {"cadence": "eod_reconcile"})
    provider.shutdown()

    out = rec.dump(tmp_path / "rep1")

    # Replay
    def factory(replay_bus: EventBus) -> None:
        async def s(channel: str, payload: dict[str, Any]) -> None:
            await replay_bus.publish("events.kill", {"kill_type": "live_dd_kill"})

        async def k(channel: str, payload: dict[str, Any]) -> None:
            return

        replay_bus.subscribe("events.schedule", s, span_name="monitor.eod_reconcile")
        replay_bus.subscribe("events.kill", k, span_name="risk.circuit_breaker")

    result = await Replayer.from_path(out).run(factory)
    assert result.is_isomorphic, result.differences


def test_from_path_missing_files_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        Replayer.from_path(tmp_path)
    # Missing only spans.jsonl
    (tmp_path / "events.jsonl").write_text("")
    with pytest.raises(FileNotFoundError):
        Replayer.from_path(tmp_path)
    (tmp_path / "spans.jsonl").write_text("")
    with pytest.raises(FileNotFoundError):
        Replayer.from_path(tmp_path)


def test_compare_detects_missing_span() -> None:
    from optionsr_replay.recorder import RecordedSpan

    rec = [
        RecordedSpan("a", "t", "1", None, "INTERNAL", {}, 1, 2, "OK"),
        RecordedSpan("b", "t", "2", "1", "INTERNAL", {}, 3, 4, "OK"),
    ]
    rep = [RecordedSpan("a", "t", "1", None, "INTERNAL", {}, 1, 2, "OK")]
    res = _compare(rec, rep)
    assert not res.is_isomorphic
    assert any("span name counts" in d for d in res.differences)


def test_compare_detects_attribute_drift() -> None:
    from optionsr_replay.recorder import RecordedSpan

    rec = [
        RecordedSpan("a", "t", "1", None, "INTERNAL", {"x": 1, "y": 2}, 1, 2, "OK"),
    ]
    rep = [
        RecordedSpan("a", "t", "1", None, "INTERNAL", {"x": 1}, 1, 2, "OK"),
    ]
    res = _compare(rec, rep)
    assert not res.is_isomorphic
    assert any("attribute keys differ" in d for d in res.differences)


def test_compare_detects_edge_drift() -> None:
    from optionsr_replay.recorder import RecordedSpan

    # Recorded: a → b. Replayed: a, b (b is root)
    rec = [
        RecordedSpan("a", "t", "1", None, "INTERNAL", {}, 1, 2, "OK"),
        RecordedSpan("b", "t", "2", "1", "INTERNAL", {}, 3, 4, "OK"),
    ]
    rep = [
        RecordedSpan("a", "t", "1", None, "INTERNAL", {}, 1, 2, "OK"),
        RecordedSpan("b", "t", "2", None, "INTERNAL", {}, 3, 4, "OK"),
    ]
    res = _compare(rec, rep)
    assert not res.is_isomorphic
    assert any("edge counts" in d for d in res.differences)


def test_edge_counts_root_sentinel() -> None:
    from optionsr_replay.recorder import RecordedSpan

    spans = [
        RecordedSpan("root", "t", "1", None, "INTERNAL", {}, 1, 2, "OK"),
        RecordedSpan("child", "t", "2", "1", "INTERNAL", {}, 3, 4, "OK"),
    ]
    edges = _edge_counts(spans)
    assert edges[("<root>", "root")] == 1
    assert edges[("root", "child")] == 1


def test_edge_counts_orphan_parent_uses_root_sentinel() -> None:
    """Span whose parent_span_id is unknown is treated as root."""
    from optionsr_replay.recorder import RecordedSpan

    spans = [
        RecordedSpan("orphan", "t", "1", "deadbeef", "INTERNAL", {}, 1, 2, "OK"),
    ]
    edges = _edge_counts(spans)
    assert edges[("<root>", "orphan")] == 1


def test_attr_keys_unions_across_duplicate_names() -> None:
    from optionsr_replay.recorder import RecordedSpan

    spans = [
        RecordedSpan("dup", "t", "1", None, "INTERNAL", {"a": 1}, 1, 2, "OK"),
        RecordedSpan("dup", "t", "2", None, "INTERNAL", {"b": 2}, 3, 4, "OK"),
    ]
    out = _attr_keys(spans)
    assert out["dup"] == {"a", "b"}


@pytest.mark.asyncio
async def test_replay_strips_recorded_traceparent_from_carrier(tmp_path: Path) -> None:
    """Recorded events carry a traceparent; replay must strip it so the
    new tracer doesn't think it has an external parent."""

    provider, mem = make_tracer_provider("optionsr.rec", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec = Recorder.start("strip", bus, mem, seed=2)

    async def h(channel: str, payload: dict[str, Any]) -> None:
        return

    bus.subscribe("events.solo", h, span_name="solo.span")
    with provider.get_tracer("optionsr.parent").start_as_current_span("root"):
        await bus.publish("events.solo", {"k": "v"})
    provider.shutdown()

    # Make sure the recorded event has a traceparent
    out = rec.dump(tmp_path / "stripcheck")
    recorded = rec.events[0]
    assert "traceparent" in recorded.payload

    captured: list[dict[str, Any]] = []

    def factory(b: EventBus) -> None:
        async def cap(channel: str, payload: dict[str, Any]) -> None:
            captured.append(payload)

        b.subscribe("events.solo", cap, span_name="solo.span")

    await Replayer.from_path(out).run(factory)
    # The replay handler should NOT see the original recorded traceparent;
    # bus injects a fresh one based on the new tracer context (or none if
    # publish happens outside a span). The key invariant is that we don't
    # carry the recorded traceparent verbatim.
    assert len(captured) == 1
    # The replay started publishes without an active root span, so no
    # traceparent should be injected on the carrier the handler sees.
    assert (
        "traceparent" not in captured[0]
        or captured[0]["traceparent"] != recorded.payload["traceparent"]
    )
