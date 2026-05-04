# Gate 8 — End-to-End OTel Trace + Replay

Gate 8 is the final infrastructure gate of the OptionsR Phase 7 →
Phase 7.5 transition (per `OptionsR_Rebuild_Master_Plan_v2.md` §8). It
proves two contracts:

1. **A single OpenTelemetry `trace_id` propagates across the four
   agents** that participate in the canonical end-of-day reconciliation
   path: `orchestrator` → `monitor` → `risk` → `cemetery` (with the
   cemetery write a sibling of the risk path under `monitor`).
2. **A recorded run is deterministically replayable.** Given the same
   logged inputs, the agent topology produces an isomorphic span tree.

This document describes the canonical scenario, how to run it locally,
and how to extend the harness for new event types.

## What Gate 8 validates

The integration test `tests/integration/test_gate_8_otel_replay.py`
drives the following sequence end-to-end and asserts:

| Span | Parent | Validates |
| ---- | ------ | --------- |
| `orchestrator.eod_reconcile_emit` | `<root>` | Orchestrator publishes a `schedule_tick` for `cadence=eod_reconcile` under a fresh trace. |
| `monitor.eod_reconcile` | `orchestrator.eod_reconcile_emit` | Monitor handler attaches under the orchestrator's W3C `traceparent`. |
| `monitor.risk_kill` | `monitor.eod_reconcile` | Monitor's `LiveDDChecker` fires `live_dd_kill`; emits `circuit_breaker_set`. |
| `risk.circuit_breaker` | `monitor.risk_kill` | Risk Agent records the breaker, writes a `CIRCUIT_BREAKER_TRIPPED` no-trade ledger entry. |
| `monitor.cemetery_write` | `monitor.eod_reconcile` | Monitor writes a sleeve-tagged death certificate to the cemetery (sibling of `monitor.risk_kill`). |

The five spans share **one OTel `trace_id`**. The test additionally
asserts the trace_id matches the value captured at the orchestrator
root.

## Running locally

```bash
# From repo root
uv sync --all-packages

# Run just the Gate 8 test
uv run pytest tests/integration/test_gate_8_otel_replay.py -v

# Run the full optionsr_replay library test suite
uv run pytest libs/optionsr_replay/tests -v
```

The Gate 8 test has no external dependencies — it uses
[`fakeredis`](https://github.com/cunla/fakeredis-py) for the cemetery
moratorium store and exercises every other code path in-process. The
total wall-clock budget is 5 seconds.

## Replay harness — public API

The harness lives in `libs/optionsr_replay/`. The four public exports are:

```python
from optionsr_replay import (
    EventBus,             # async pub/sub with W3C traceparent injection
    Recorder,             # captures events + spans for later replay
    Replayer,             # re-emits a recorded run, asserts isomorphism
    make_tracer_provider, # fresh OTel TracerProvider + InMemorySpans exporter
)
```

A minimal recorder loop:

```python
provider, mem = make_tracer_provider(
    service_name="optionsr.gate8",
    service_version="0.1.0",
    optionsr_phase="phase-7",
)
bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
rec = Recorder.start("my-run", bus, mem, seed=42)

# Wire your handlers on the bus, then drive them.
# Every published event is captured; every span ends up in `mem.spans`.

provider.shutdown()
rec.dump("/tmp/my-run-snapshot")
```

A minimal replay:

```python
def topology(replay_bus: EventBus) -> None:
    # Re-register the same handlers you used during recording.
    ...

result = await Replayer.from_path("/tmp/my-run-snapshot").run(topology)
assert result.is_isomorphic
```

## Determinism contract

Replay produces an identical span tree iff the topology is wired with
the same logical handlers. Three injectables are exposed on the
recorder so production code (clock, RNG, UUID generation) can be
seeded:

- `Recorder.clock: Callable[[], datetime]` — replaces `datetime.now`.
- `Recorder.rng: random.Random` — pre-seeded.
- `Recorder.uuid_factory: Callable[[], uuid.UUID]` — replaces `uuid.uuid4`.

When code under test pulls "now" / "next UUID" from the recorder, the
recorded payloads are bit-for-bit identical between record and replay.
The Gate 8 isomorphism check ignores these fields anyway (it compares
span names, parent links, and attribute keys — not values), but
seeding them makes per-event payload assertions practical.

## Extending Gate 8 for new event types

Three steps:

1. **Publish through the bus.** Replace direct `redis.publish` with
   `await bus.publish(channel, payload)` — the bus injects
   `traceparent` automatically.
2. **Subscribe via `bus.subscribe`.** The bus opens a child span
   named after the channel before invoking your handler. Override the
   span name via the `span_name=` kwarg if you want a more specific
   label.
3. **Add structural assertions.** In your test, after the bus drains,
   assert your new span is present and has the expected parent. The
   replayer will then automatically include it in the isomorphism
   check.

For exhaustive examples see `libs/optionsr_replay/tests/` and
`tests/integration/test_gate_8_otel_replay.py`.

## On-disk snapshot format

`Recorder.dump(path)` writes three files:

- `events.jsonl` — one event per line, in original publish order. Each
  payload has its W3C `traceparent` header preserved.
- `spans.jsonl` — flat span list. Each span has `name`, `trace_id`,
  `span_id`, `parent_span_id`, `kind`, `attributes`, `start_time_ns`,
  `end_time_ns`, `status`.
- `run.json` — metadata: `run_id`, `seed`, `event_count`, `span_count`.

See `libs/optionsr_replay/README.md` for the full schema.

## Production parity

The same OTel propagation primitive backs the production agents:
`libs/optionsr_agent/src/optionsr_agent/otel_mixin.py` configures an
OTLP/HTTP exporter pointing at Tempo/Jaeger. The Gate 8 harness is
identical in mechanism — only the exporter is swapped (in-memory for
tests, OTLP for production). This means a Gate 8 ✓ in CI demonstrably
implies the production trace tree is connected.

## References

- `OptionsR_Rebuild_Master_Plan_v2.md` §8 — Quality Gate 8 spec.
- `OptionsR_Rebuild_Master_Plan_v2.md` §3.10 / §3.11 — observability +
  gate hierarchy.
- M18 (PR #65) — preserves inbound `trace_id` on the
  `eod_reconcile` subscriber.
- M15 (PR #64) — Risk Agent `_evaluate` + no-trade ledger.
- W3C Trace Context: <https://www.w3.org/TR/trace-context/>
