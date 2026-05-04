# optionsr-replay

Gate 8 OTel trace recorder + deterministic replay harness.

## What this library guarantees

1. **A single OpenTelemetry `trace_id` propagates across the full
   orchestrator → monitor → risk → cemetery sequence.** The
   :class:`EventBus` injects a W3C ``traceparent`` header into every
   published event envelope and extracts it on the consumer side to start
   a child span. This is the missing primitive that lets the in-process
   pub/sub topology produce a single connected trace tree.

2. **A recorded run is deterministically replayable.** The
   :class:`Recorder` captures every published event plus every emitted
   span. The :class:`Replayer` re-emits the events into a fresh agent
   topology under injected clock / RNG / UUID factories and asserts that
   the resulting span tree is structurally isomorphic to the recorded
   one (same parent/child shape, same span names, same attribute keys
   modulo non-deterministic fields).

## On-disk layout

A recorder dump is two JSONL files in a directory:

    <run_dir>/
        events.jsonl   # one event per line, original publish order
        spans.jsonl    # one span per line, flat list (parent_id link)

### `events.jsonl`

Each line is a single JSON object:

```json
{
  "seq": 0,
  "channel": "events.schedule",
  "payload": {
    "trace_id": "550e8400-e29b-41d4-a716-446655440000",
    "schema_version": 1,
    "emitted_at": "2026-05-04T21:00:00+00:00",
    "target_agent": "monitor",
    "cadence": "eod_reconcile",
    "tick_date": "2026-05-04",
    "tick_ts": "2026-05-04T21:00:00+00:00",
    "traceparent": "00-..."
  }
}
```

### `spans.jsonl`

Each line is a single JSON object:

```json
{
  "name": "monitor.eod_reconcile",
  "trace_id": "0xabc...",
  "span_id": "0xdef...",
  "parent_span_id": "0x123...",
  "attributes": {"optionsr.cadence": "eod_reconcile"},
  "kind": "SpanKind.INTERNAL",
  "start_time_ns": 1730000000000000000
}
```

Timestamps and span/trace IDs are recorded for inspection but the
isomorphism check ignores them — only structural shape and attribute
keys are asserted.

## Determinism contract

Replay produces an identical span tree iff the caller injects the same:

- ``clock: Callable[[], datetime.datetime]`` — replaces ``datetime.now``.
- ``rng: random.Random`` — seeded RNG.
- ``uuid_factory: Callable[[], uuid.UUID]`` — replaces ``uuid.uuid4``.

These are injected via :class:`Recorder` constructor and re-applied by
:class:`Replayer.run`.

## Public API

```python
from optionsr_replay import (
    EventBus,
    Recorder,
    Replayer,
    InMemorySpans,
    make_tracer_provider,
)

# Set up tracing
provider, mem = make_tracer_provider("optionsr.gate8", "0.1.0", "phase-7")

# Wire bus
bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))

# Record
rec = Recorder.start(run_id="gate8-001", bus=bus, span_collector=mem)
# ... drive the agent topology ...
rec.dump("/tmp/gate8")

# Replay
result = Replayer.from_path("/tmp/gate8").run(
    topology=lambda bus: build_gate8_topology(bus),
)
assert result.is_isomorphic
```

See :mod:`optionsr_replay.bus`, :mod:`optionsr_replay.recorder`,
:mod:`optionsr_replay.replay`, :mod:`optionsr_replay.tracing` for full
docstrings.

## Extending for new event types

1. Publish through the :class:`EventBus` instead of calling
   ``redis.publish`` directly. The bus injects ``traceparent``
   automatically.
2. Subscribe via :meth:`EventBus.subscribe` — the bus starts a child
   span named after the channel and binds your handler to it.
3. Add structural assertions to your integration test by passing the
   expected ``(parent, [children])`` shape into
   :meth:`Replayer.run(expected_shape=...)`.

For full Gate 8 narrative see ``docs/gate_8_otel_replay.md``.
