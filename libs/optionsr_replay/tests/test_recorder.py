"""Unit tests for :mod:`optionsr_replay.recorder`."""

from __future__ import annotations

import datetime
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from optionsr_replay.bus import EventBus
from optionsr_replay.recorder import Recorder, _json_default
from optionsr_replay.tracing import make_tracer_provider


@pytest.mark.asyncio
async def test_recorder_captures_published_events_in_order(tmp_path: Path) -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec = Recorder.start("run-1", bus, mem, seed=7)

    async def h(channel: str, payload: dict[str, Any]) -> None:
        return

    bus.subscribe("events.schedule", h)
    await bus.publish("events.schedule", {"cadence": "eod_reconcile", "i": 1})
    await bus.publish("events.schedule", {"cadence": "eod_reconcile", "i": 2})
    provider.shutdown()

    assert [e.payload["i"] for e in rec.events] == [1, 2]
    assert [e.seq for e in rec.events] == [0, 1]


@pytest.mark.asyncio
async def test_recorder_dump_writes_three_files(tmp_path: Path) -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec = Recorder.start("run-2", bus, mem, seed=0)

    async def h(channel: str, payload: dict[str, Any]) -> None:
        return

    bus.subscribe("events.x", h)
    await bus.publish("events.x", {"a": 1})
    provider.shutdown()

    out = rec.dump(tmp_path / "snapshot")
    assert (out / "events.jsonl").exists()
    assert (out / "spans.jsonl").exists()
    assert (out / "run.json").exists()

    run_meta = json.loads((out / "run.json").read_text())
    assert run_meta["run_id"] == "run-2"
    assert run_meta["seed"] == 0
    assert run_meta["event_count"] == 1


@pytest.mark.asyncio
async def test_recorder_clock_is_deterministic_and_monotonic() -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec = Recorder.start("run-3", bus, mem, seed=0)
    a = rec.clock()
    b = rec.clock()
    c = rec.clock()
    assert a < b < c
    # First tick is exactly the start anchor
    assert a == datetime.datetime(2026, 5, 4, 21, 0, 0, tzinfo=datetime.UTC)
    provider.shutdown()


@pytest.mark.asyncio
async def test_recorder_uuid_factory_is_deterministic() -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec_a = Recorder.start("a", bus, mem, seed=42)
    seq_a = [rec_a.uuid_factory() for _ in range(3)]

    provider2, mem2 = make_tracer_provider("optionsr.test", "0", "p")
    bus2 = EventBus(tracer=provider2.get_tracer("optionsr.bus"))
    rec_b = Recorder.start("b", bus2, mem2, seed=42)
    seq_b = [rec_b.uuid_factory() for _ in range(3)]

    assert seq_a == seq_b
    assert all(isinstance(u, uuid.UUID) for u in seq_a)
    provider.shutdown()
    provider2.shutdown()


@pytest.mark.asyncio
async def test_recorder_rng_seeded_by_caller() -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec = Recorder.start("r", bus, mem, seed=99)
    a = [rec.rng.random() for _ in range(5)]

    provider2, mem2 = make_tracer_provider("optionsr.test", "0", "p")
    bus2 = EventBus(tracer=provider2.get_tracer("optionsr.bus"))
    rec2 = Recorder.start("r", bus2, mem2, seed=99)
    b = [rec2.rng.random() for _ in range(5)]
    assert a == b
    provider.shutdown()
    provider2.shutdown()


@pytest.mark.asyncio
async def test_snapshot_spans_includes_parent_and_attributes() -> None:
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    parent_tracer = provider.get_tracer("optionsr.parent")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec = Recorder.start("s", bus, mem, seed=0)

    async def h(channel: str, payload: dict[str, Any]) -> None:
        return

    bus.subscribe("events.x", h)
    with parent_tracer.start_as_current_span("orch.tick"):
        await bus.publish("events.x", {"foo": 1})
    provider.shutdown()

    snap = rec.snapshot_spans()
    by_name = {s.name: s for s in snap}
    assert "orch.tick" in by_name
    assert "x" in by_name
    # Child has parent
    child = by_name["x"]
    parent = by_name["orch.tick"]
    assert child.parent_span_id == parent.span_id
    # Bus spans carry channel + seq attributes
    assert "optionsr.bus.channel" in child.attributes
    assert child.attributes["optionsr.bus.channel"] == "events.x"


def test_json_default_handles_datetime_uuid_set() -> None:
    dt = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    assert _json_default(dt).startswith("2026-01-01")
    u = uuid.uuid4()
    assert _json_default(u) == str(u)
    assert _json_default({3, 1, 2}) == [1, 2, 3]


def test_json_default_rejects_unknown_type() -> None:
    with pytest.raises(TypeError):
        _json_default(object())
