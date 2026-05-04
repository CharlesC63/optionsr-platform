# Observability — Trace Propagation Contract

This document defines the OpenTelemetry trace propagation contract that
every OptionsR agent MUST honor. It is the operational sibling of
`docs/gate_8_otel_replay.md`, which validates the contract with an
integration test.

## Principles

1. **One trace per business workflow.** Every cross-agent workflow —
   `eod_reconcile`, `risk.evaluate`, `execution.submit`, etc. — must
   surface as a single OTel `trace_id` from kickoff through terminal
   span (success or kill).
2. **Spans must be parent-linked across the bus.** The Redis pub/sub
   topology and the Postgres outbox are not transparent to OTel. Trace
   context is therefore propagated **inside the event payload** under
   the `traceparent` key (W3C TraceContext §3.2).
3. **Inbound `trace_id` is preserved.** Subscribers extract
   `traceparent` before opening any span. M18 already enforces this on
   `monitor.eod_reconcile`; M19 extends it to the orchestrator emit and
   to the risk circuit-breaker handler via `libs/optionsr_replay`.
4. **Span attributes are stable.** Bus-tagged spans carry
   `optionsr.bus.channel` and `optionsr.bus.seq`. The Recorder uses
   these as a sentinel filter (`bus_only=True`) when checking replay
   isomorphism.

## W3C traceparent format

The traceparent header is a single ASCII string of the form

    00-<trace_id_hex32>-<span_id_hex16>-<flags_hex2>

The `00` is the W3C version. `flags=01` means sampled. Agents do not
need to parse this manually — `libs/optionsr_replay/tracing.py`
provides:

- `inject_traceparent(payload: dict) -> dict` — copies the active
  span context into `payload["traceparent"]`.
- `extract_traceparent(payload: dict) -> Context | None` — returns an
  OTel `Context` suitable for passing to `tracer.start_as_current_span(
  ..., context=ctx)`.
- `get_active_traceparent() -> str | None` — for logging.

## Producer contract

Every site that publishes a cross-agent event MUST inject a traceparent
into the event payload before handing it to Redis or the outbox.

**Canonical pattern** (already wired in `EventBus.publish`):

```python
from optionsr_replay.tracing import inject_traceparent

with tracer.start_as_current_span("orchestrator.eod_reconcile_emit") as span:
    payload = {"cadence": "eod_reconcile", "ts": now_iso()}
    payload = inject_traceparent(payload)
    await bus.publish("orchestrator.schedule_tick", payload)
```

Production code paths that bypass `EventBus` (direct `RedisClient.publish`
or `OutboxClient.publish`) must call `inject_traceparent` immediately
before serialization. Reviewers MUST flag any new publish site that
omits it.

## Consumer contract

Every subscriber MUST extract the traceparent and open its top-level
handler span under that context. **Canonical pattern**:

```python
from optionsr_replay.tracing import extract_traceparent

async def on_schedule_tick(payload: dict) -> None:
    parent_ctx = extract_traceparent(payload)
    with tracer.start_as_current_span(
        "monitor.eod_reconcile",
        context=parent_ctx,
    ) as span:
        # handler body
        ...
```

If `parent_ctx` is `None` (legacy event, replay scenario without
context), `start_as_current_span` will create a new root span — which
is the correct fallback. The Replayer asserts that the recorded
producer always supplied `traceparent`; failures here surface as
`assert "traceparent" in event["payload"]` in tests.

## Cascade depth

When a handler publishes a follow-up event under the same trace, the
contextvar `_INSIDE_HANDLER` (set in `EventBus._dispatch`) marks the
cascaded event with `is_root=False` in its envelope. The Replayer uses
this flag to dedupe — only `is_root=True` events are re-published; the
agents themselves regenerate the cascade.

This mirrors the production semantics: monitor's `risk_kill` span
publishes `circuit_breaker_set`, which the risk handler consumes and
writes the no-trade ledger entry. On replay, only the orchestrator's
initial `schedule_tick` is replayed — the rest cascades naturally.

## Where context lives

| Layer | Carrier | Set by | Read by |
| ----- | ------- | ------ | ------- |
| In-process | OTel `Context` (contextvar) | `start_as_current_span` | child spans |
| Redis pub/sub | `payload["traceparent"]` | `EventBus.publish` (or `inject_traceparent` for direct calls) | `EventBus._dispatch` (or `extract_traceparent` for direct callers) |
| Postgres outbox | `payload["traceparent"]` (same field) | producer at outbox-insert time | dispatcher at outbox-drain time |
| HTTP (FastAPI agents) | standard W3C headers | OTel FastAPI instrumentation | OTel FastAPI instrumentation |

## Adding a new event type

1. Producer: open a span, inject traceparent, publish.
2. Consumer: extract traceparent, open span under it.
3. Add a Gate 8-style assertion to `tests/integration/` if the event
   participates in a span tree the audit cares about.
4. Update the table in `docs/gate_8_otel_replay.md` if the new event
   joins the canonical Gate 8 scenario.

## Diagnostics

To dump the live trace tree for a workflow during development:

```python
from optionsr_replay.tracing import make_tracer_provider, InMemorySpans

spans = InMemorySpans()
provider = make_tracer_provider(exporters=[spans.exporter])
# ... drive the workflow ...
provider.force_flush()
for s in spans.finished_spans():
    print(f"{s.name:40s} parent={s.parent.span_id if s.parent else None}")
```

For production, the OTLP/HTTP exporter wired by
`optionsr_agent.OTELMixin` ships spans to the configured collector
(`OTEL_EXPORTER_OTLP_ENDPOINT`).

## References

- W3C TraceContext spec: <https://www.w3.org/TR/trace-context/>
- OptionsR Master Plan §8 (Gate 8): observability + replay closure.
- M18 (PR #65): inbound trace_id preservation on `eod_reconcile`.
- M19 (this PR): cross-agent propagation + deterministic replay harness.
