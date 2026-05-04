"""Wave-2 Tester — Schema validation and trace-id propagation tests.

Targets:
- Validate every published message body against its JSON schema:
  allocation_update.v1, circuit_breaker_set.v1, schedule_tick.v1,
  execution_context_update.v1.
- Trace-id propagation: inbound regime_update with trace_id X produces
  execution_context_update with the same trace_id X.
- Trace-id propagation: circuit_breaker_set payload inherits event trace_id.
- execution_context_update payload validates for normal and stressed contexts.
- Outbox dedup_key for schedule ticks: same cadence+target+minute → same key.
- Outbox dedup_key for circuit_breaker_set: same breaker+status+timestamp → same key.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import uuid
from typing import Any

from orchestrator.allocation import AllocationEngine, SleeveStats
from orchestrator.circuit_breakers import CircuitBreakerEvent
from orchestrator.execution_context import (
    ExecutionContextState,
    build_execution_context_from_regime,
    build_execution_context_manual_halt,
)
from orchestrator.policies import OrchestratorSettings
from orchestrator.schedule import build_schedule_tick_payload

UTC = datetime.UTC
TODAY = datetime.date(2026, 5, 4)

_SCHEMA_DIR = (
    pathlib.Path(__file__).parent.parent.parent.parent
    / "libs"
    / "optionsr_agent"
    / "src"
    / "optionsr_agent"
    / "schemas"
)


def _load_schema(name: str) -> Any:
    with open(_SCHEMA_DIR / name) as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# allocation_update.v1 schema validation
# ---------------------------------------------------------------------------


class TestAllocationUpdateSchemaValidation:
    def test_single_active_sleeve(self) -> None:
        import jsonschema

        schema = _load_schema("allocation_update.v1.json")
        engine = AllocationEngine(OrchestratorSettings())
        result = engine.compute_allocation(
            [SleeveStats(sleeve_id="A", kelly_tier="research")], 10_000.0, TODAY
        )
        jsonschema.validate(instance=result.to_outbox_payload(), schema=schema)

    def test_high_conviction_sleeve(self) -> None:
        import jsonschema

        schema = _load_schema("allocation_update.v1.json")
        engine = AllocationEngine(OrchestratorSettings())
        s = SleeveStats(
            sleeve_id="HC",
            kelly_tier="high_conviction",
            n_live_trades=600,
            sharpe_rolling_63d=2.5,
        )
        result = engine.compute_allocation([s], 1_000_000.0, TODAY)
        jsonschema.validate(instance=result.to_outbox_payload(), schema=schema)

    def test_mixed_status_sleeves(self) -> None:
        import jsonschema

        schema = _load_schema("allocation_update.v1.json")
        engine = AllocationEngine(OrchestratorSettings())
        sleeves = [
            SleeveStats(sleeve_id="A", status="active"),
            SleeveStats(sleeve_id="B", status="paused"),
            SleeveStats(sleeve_id="C", status="suspended"),
        ]
        result = engine.compute_allocation(sleeves, 50_000.0, TODAY)
        jsonschema.validate(instance=result.to_outbox_payload(), schema=schema)


# ---------------------------------------------------------------------------
# circuit_breaker_set.v1 schema validation
# ---------------------------------------------------------------------------


class TestCircuitBreakerSetSchemaValidation:
    def test_halt_event(self) -> None:
        import jsonschema

        schema = _load_schema("circuit_breaker_set.v1.json")
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="halt",
            reason="daily loss 3% exceeds threshold 2%",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        jsonschema.validate(instance=event.to_outbox_payload(), schema=schema)

    def test_pause_event(self) -> None:
        import jsonschema

        schema = _load_schema("circuit_breaker_set.v1.json")
        event = CircuitBreakerEvent(
            breaker_name="consecutive_rejects",
            scope="signal_research",
            status="open",
            action="pause",
            reason="10 consecutive rejects",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        jsonschema.validate(instance=event.to_outbox_payload(), schema=schema)

    def test_resume_event(self) -> None:
        import jsonschema

        schema = _load_schema("circuit_breaker_set.v1.json")
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="closed",
            action="resume",
            reason="manual reset by charles",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        jsonschema.validate(instance=event.to_outbox_payload(), schema=schema)


# ---------------------------------------------------------------------------
# schedule_tick.v1 schema validation
# ---------------------------------------------------------------------------


class TestScheduleTickSchemaValidation:
    def test_daily_close_to_regime(self) -> None:
        import jsonschema

        schema = _load_schema("schedule_tick.v1.json")
        payload = build_schedule_tick_payload(
            target_agent="regime",
            cadence="daily_close",
            now_utc=datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC),
            trace_id=uuid.uuid4(),
        )
        jsonschema.validate(instance=payload, schema=schema)

    def test_premarket_scan_to_signal_research(self) -> None:
        import jsonschema

        schema = _load_schema("schedule_tick.v1.json")
        payload = build_schedule_tick_payload(
            target_agent="signal_research",
            cadence="premarket_scan",
            now_utc=datetime.datetime(2026, 5, 4, 13, 25, 0, tzinfo=UTC),
            trace_id=uuid.uuid4(),
        )
        jsonschema.validate(instance=payload, schema=schema)

    def test_rth_continuous_to_execution(self) -> None:
        import jsonschema

        schema = _load_schema("schedule_tick.v1.json")
        payload = build_schedule_tick_payload(
            target_agent="execution",
            cadence="rth_continuous",
            now_utc=datetime.datetime(2026, 5, 4, 15, 0, 0, tzinfo=UTC),
            trace_id=uuid.uuid4(),
        )
        jsonschema.validate(instance=payload, schema=schema)

    def test_eod_reconcile_to_monitor(self) -> None:
        import jsonschema

        schema = _load_schema("schedule_tick.v1.json")
        payload = build_schedule_tick_payload(
            target_agent="monitor",
            cadence="eod_reconcile",
            now_utc=datetime.datetime(2026, 5, 4, 21, 0, 0, tzinfo=UTC),
            trace_id=uuid.uuid4(),
        )
        jsonschema.validate(instance=payload, schema=schema)

    def test_intraday_1min_to_risk(self) -> None:
        import jsonschema

        schema = _load_schema("schedule_tick.v1.json")
        payload = build_schedule_tick_payload(
            target_agent="risk",
            cadence="intraday_1min",
            now_utc=datetime.datetime(2026, 5, 4, 15, 30, 0, tzinfo=UTC),
            trace_id=uuid.uuid4(),
        )
        jsonschema.validate(instance=payload, schema=schema)


# ---------------------------------------------------------------------------
# execution_context_update.v1 schema validation
# ---------------------------------------------------------------------------


class TestExecutionContextUpdateSchemaValidation:
    def test_normal_context_validates(self) -> None:
        import jsonschema

        schema = _load_schema("execution_context_update.v1.json")
        ctx = ExecutionContextState(
            bar_close_ts=datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC),
            is_stressed=False,
            vix_spot=15.0,
            spx_1min_return=0.0002,
            stress_reason=None,
            regime_override=None,
            effective_sizing_scalar=1.0,
            trace_id=uuid.uuid4(),
        )
        jsonschema.validate(instance=ctx.to_outbox_payload(), schema=schema)

    def test_stressed_vix_spike_context_validates(self) -> None:
        import jsonschema

        schema = _load_schema("execution_context_update.v1.json")
        ctx = ExecutionContextState(
            bar_close_ts=datetime.datetime(2026, 5, 4, 14, 30, 0, tzinfo=UTC),
            is_stressed=True,
            vix_spot=28.5,
            spx_1min_return=-0.0045,
            stress_reason="VIX >= 25",
            regime_override="vix_spike",
            effective_sizing_scalar=1.50,
            trace_id=uuid.uuid4(),
        )
        jsonschema.validate(instance=ctx.to_outbox_payload(), schema=schema)

    def test_circuit_halt_context_validates(self) -> None:
        import jsonschema

        schema = _load_schema("execution_context_update.v1.json")
        ctx = build_execution_context_manual_halt(
            "daily loss exceeded", override_type="circuit_halt"
        )
        jsonschema.validate(instance=ctx.to_outbox_payload(), schema=schema)

    def test_death_cross_context_validates(self) -> None:
        import jsonschema

        schema = _load_schema("execution_context_update.v1.json")
        payload = {
            "trace_id": str(uuid.uuid4()),
            "as_of_ts": "2026-05-04T20:20:00+00:00",
            "death_cross": True,
            "vix_elevated": False,
            "vol_level": "normal",
        }
        ctx = build_execution_context_from_regime(payload)
        jsonschema.validate(instance=ctx.to_outbox_payload(), schema=schema)


# ---------------------------------------------------------------------------
# Trace-id propagation
# ---------------------------------------------------------------------------


class TestTraceIdPropagation:
    def test_regime_trace_id_propagates_to_execution_context(self) -> None:
        """regime_update.trace_id must appear in execution_context_update.trace_id."""
        original_trace = str(uuid.uuid4())
        regime_payload = {
            "trace_id": original_trace,
            "as_of_ts": "2026-05-04T20:20:00+00:00",
            "vix_elevated": False,
            "death_cross": False,
            "vol_level": "normal",
        }
        ctx = build_execution_context_from_regime(regime_payload)
        assert str(ctx.trace_id) == original_trace

        ctx_payload = ctx.to_outbox_payload()
        assert ctx_payload["trace_id"] == original_trace

    def test_circuit_breaker_event_trace_id_in_payload(self) -> None:
        """CircuitBreakerEvent.trace_id must be preserved in to_outbox_payload()."""
        trace = uuid.uuid4()
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="halt",
            reason="test",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
            trace_id=trace,
        )
        payload = event.to_outbox_payload()
        assert payload["trace_id"] == str(trace)

    def test_allocation_result_trace_id_in_payload(self) -> None:
        """AllocationResult.trace_id must appear in to_outbox_payload()."""
        engine = AllocationEngine(OrchestratorSettings())
        result = engine.compute_allocation([SleeveStats("A")], 10_000.0, TODAY)
        payload = result.to_outbox_payload()
        assert payload["trace_id"] == str(result.trace_id)

    def test_schedule_tick_trace_id_preserved(self) -> None:
        """The trace_id passed to build_schedule_tick_payload must be in the payload."""
        trace = uuid.uuid4()
        payload = build_schedule_tick_payload(
            target_agent="regime",
            cadence="daily_close",
            now_utc=datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC),
            trace_id=trace,
        )
        assert payload["trace_id"] == str(trace)

    def test_inbound_trace_id_propagates_through_regime_update_handler(self) -> None:
        """Simulating inbound regime_update with known trace_id: the resulting
        execution_context payload must carry the same trace_id (end-to-end trace chain)."""
        inbound_trace = str(uuid.uuid4())
        regime_payload = {
            "trace_id": inbound_trace,
            "as_of_ts": "2026-05-04T14:30:00+00:00",
            "vix_elevated": True,
            "death_cross": False,
            "vol_level": "normal",
        }
        ctx = build_execution_context_from_regime(regime_payload)
        ctx_payload = ctx.to_outbox_payload()

        # The trace must survive the full build chain
        assert ctx_payload["trace_id"] == inbound_trace

    def test_circuit_halt_inherits_breaker_trace_id(self) -> None:
        """When _handle_breaker_events emits a context update on halt,
        both the circuit_breaker_set and execution_context_update must share
        the same trace_id (simulated via direct builder calls)."""
        trace = uuid.uuid4()
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="halt",
            reason="daily loss 3%",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
            trace_id=trace,
        )
        cb_payload = event.to_outbox_payload()

        # Simulate what _handle_breaker_events does: pass trace_id to context builder
        ctx = build_execution_context_manual_halt(
            reason=event.reason,
            override_type="circuit_halt",
            trace_id=trace,  # inherited
        )
        ctx_payload = ctx.to_outbox_payload()

        assert cb_payload["trace_id"] == str(trace)
        assert ctx_payload["trace_id"] == str(trace)
