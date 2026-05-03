"""Wave-2 Tester — Circuit-breaker edge-case tests.

Targets:
- Double-trip idempotency: tripping an already-open breaker produces no new event.
- Untrip (manual_reset) without intermediate reset: breaker goes open→closed.
- Both daily and weekly breakers can be open simultaneously.
- trip_count increments correctly on each distinct trip.
- Payload from CircuitBreakerEvent.to_outbox_payload() validates against
  circuit_breaker_set.v1.json.
- Trace-id propagation: event.trace_id appears in outbox payload.
- Consecutive-rejects breaker: fill received while counter < threshold is a no-op.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import uuid
from typing import Any

import pytest
from orchestrator.circuit_breakers import (
    CircuitBreakerEvent,
    CircuitBreakerManager,
)
from orchestrator.policies import OrchestratorSettings

UTC = datetime.UTC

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


@pytest.fixture()
def tight() -> OrchestratorSettings:
    return OrchestratorSettings(
        daily_loss_hard_pct=0.01,
        weekly_loss_hard_pct=0.02,
        consecutive_rejects=3,
    )


@pytest.fixture()
def mgr(tight: OrchestratorSettings) -> CircuitBreakerManager:
    return CircuitBreakerManager(tight, initial_aum=10_000.0)


# ---------------------------------------------------------------------------
# Double-trip idempotency
# ---------------------------------------------------------------------------


class TestDoubleTripIdempotency:
    def test_double_trip_daily_loss_produces_single_event(self, mgr: CircuitBreakerManager) -> None:
        """daily_loss breaker must not fire a second time after it is already open.

        Note: the second record_pnl() may still trigger weekly_loss (a separate breaker).
        This test verifies that daily_loss specifically does not double-fire.
        """
        today = datetime.date(2026, 5, 4)
        events1 = mgr.record_pnl(-100.0, today)  # trips daily_loss
        events2 = mgr.record_pnl(-200.0, today)  # daily_loss already open

        daily_events1 = [e for e in events1 if e.breaker_name == "daily_loss"]
        daily_events2 = [e for e in events2 if e.breaker_name == "daily_loss"]

        assert len(daily_events1) == 1, "daily_loss should trip exactly once"
        assert len(daily_events2) == 0, "daily_loss should not double-fire"

    def test_double_trip_weekly_loss_produces_single_event(
        self, mgr: CircuitBreakerManager
    ) -> None:
        """Tripping weekly_loss twice must produce exactly one event."""
        # Build up weekly loss in one burst (bypass daily by using manual reset)
        for i in range(5):
            day = datetime.date(2026, 5, 4) + datetime.timedelta(days=i)
            mgr.manual_reset("daily_loss", "test")
            mgr.record_pnl(-50.0, day)  # accumulates to 2.5% → weekly trips

        # Try to trip weekly again — breaker already open
        day6 = datetime.date(2026, 5, 9)
        mgr.manual_reset("daily_loss", "test")
        events = mgr.record_pnl(-500.0, day6)
        weekly_events = [e for e in events if e.breaker_name == "weekly_loss"]
        assert len(weekly_events) == 0

    def test_double_trip_consecutive_rejects_no_extra_event(
        self, mgr: CircuitBreakerManager
    ) -> None:
        """After consecutive_rejects trips, more rejections produce no new events."""
        now = datetime.datetime(2026, 5, 4, 10, 0, tzinfo=UTC)
        for _ in range(3):
            mgr.record_rejection(now)
        assert mgr.is_paused()
        # Extra rejections after open
        extra_events = [mgr.record_rejection(now) for _ in range(5)]
        for evs in extra_events:
            assert evs == []

    def test_trip_count_increments_on_each_new_trip(self, mgr: CircuitBreakerManager) -> None:
        """trip_count on _BreakerState must increment on each fresh trip."""
        today = datetime.date(2026, 5, 4)
        mgr.record_pnl(-100.0, today)  # first trip
        trip_count_after_first = mgr._breakers["daily_loss"].trip_count
        assert trip_count_after_first == 1

        # Reset and trip again
        mgr.manual_reset("daily_loss", "test")
        tomorrow = datetime.date(2026, 5, 5)
        mgr.record_pnl(-100.0, tomorrow)  # second trip
        assert mgr._breakers["daily_loss"].trip_count == 2


# ---------------------------------------------------------------------------
# Untrip without intermediate reset
# ---------------------------------------------------------------------------


class TestUntripWithoutReset:
    def test_manual_reset_from_open_returns_event(self, mgr: CircuitBreakerManager) -> None:
        """manual_reset on an open breaker must return a resume event."""
        today = datetime.date(2026, 5, 4)
        mgr.record_pnl(-100.0, today)  # open
        assert mgr.is_halted()

        event = mgr.manual_reset("daily_loss", by="charles")
        assert event is not None
        assert event.status == "closed"
        assert event.action == "resume"
        assert not mgr.is_halted()

    def test_manual_reset_on_closed_breaker_is_noop(self, mgr: CircuitBreakerManager) -> None:
        """manual_reset on an already-closed breaker must return None."""
        result = mgr.manual_reset("daily_loss", by="charles")
        assert result is None

    def test_untrip_weekly_without_full_reset(self, mgr: CircuitBreakerManager) -> None:
        """Weekly breaker can be manually reset while still in the weekly window."""
        for i in range(5):
            day = datetime.date(2026, 5, 4) + datetime.timedelta(days=i)
            mgr.manual_reset("daily_loss", "test")
            mgr.record_pnl(-50.0, day)

        assert mgr.is_halted()
        event = mgr.manual_reset("weekly_loss", by="charles")
        assert event is not None
        assert event.status == "closed"
        # After reset, no longer halted by weekly_loss
        # (daily might still be open depending on accumulation)

    def test_manual_reset_unknown_breaker_returns_none(self, mgr: CircuitBreakerManager) -> None:
        """Resetting a non-existent breaker must not raise and must return None."""
        result = mgr.manual_reset("does_not_exist", by="test")
        assert result is None


# ---------------------------------------------------------------------------
# Both breakers simultaneously open
# ---------------------------------------------------------------------------


class TestSimultaneousBreakers:
    def test_daily_and_consecutive_rejects_both_open(self, mgr: CircuitBreakerManager) -> None:
        """Daily_loss and consecutive_rejects can both be open at the same time."""
        today = datetime.date(2026, 5, 4)
        mgr.record_pnl(-100.0, today)  # daily_loss open
        now = datetime.datetime.now(tz=UTC)
        for _ in range(3):
            mgr.record_rejection(now)  # consecutive_rejects open

        assert mgr.is_halted()
        assert mgr.is_paused()
        status = mgr.get_status()
        assert status["daily_loss"] == "open"
        assert status["consecutive_rejects"] == "open"

    def test_closing_one_breaker_does_not_affect_other(self, mgr: CircuitBreakerManager) -> None:
        """Resetting daily_loss should leave consecutive_rejects unchanged."""
        today = datetime.date(2026, 5, 4)
        mgr.record_pnl(-100.0, today)
        now = datetime.datetime.now(tz=UTC)
        for _ in range(3):
            mgr.record_rejection(now)

        mgr.manual_reset("daily_loss", "charles")
        assert not mgr.is_halted()
        assert mgr.is_paused()
        assert mgr._breakers["consecutive_rejects"].status == "open"


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------


class TestCircuitBreakerSchemaValidation:
    def test_halt_event_payload_validates_against_json_schema(self) -> None:
        """circuit_breaker_set payload from a halt event must pass JSON schema."""
        import jsonschema

        schema = _load_schema("circuit_breaker_set.v1.json")
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="halt",
            reason="daily loss exceeded",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        payload = event.to_outbox_payload(triggered_by="orchestrator")
        jsonschema.validate(instance=payload, schema=schema)

    def test_resume_event_payload_validates_against_json_schema(self) -> None:
        """circuit_breaker_set payload from a resume event must pass JSON schema."""
        import jsonschema

        schema = _load_schema("circuit_breaker_set.v1.json")
        event = CircuitBreakerEvent(
            breaker_name="consecutive_rejects",
            scope="signal_research",
            status="closed",
            action="resume",
            reason="fill received",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        payload = event.to_outbox_payload(triggered_by="orchestrator")
        jsonschema.validate(instance=payload, schema=schema)

    def test_pause_event_payload_validates_against_json_schema(self) -> None:
        """circuit_breaker_set payload from a pause event must pass JSON schema."""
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
        payload = event.to_outbox_payload(triggered_by="orchestrator")
        jsonschema.validate(instance=payload, schema=schema)

    def test_all_real_breaker_events_validate_schema(self, mgr: CircuitBreakerManager) -> None:
        """Every event produced by the real breaker manager must pass JSON schema."""
        import jsonschema

        schema = _load_schema("circuit_breaker_set.v1.json")
        today = datetime.date(2026, 5, 4)
        now = datetime.datetime.now(tz=UTC)

        # Trip daily_loss
        events = mgr.record_pnl(-100.0, today)
        for ev in events:
            jsonschema.validate(instance=ev.to_outbox_payload(), schema=schema)

        # Manual reset produces resume event
        reset_event = mgr.manual_reset("daily_loss", "charles")
        if reset_event:
            jsonschema.validate(instance=reset_event.to_outbox_payload(), schema=schema)

        # Trip consecutive_rejects
        for _ in range(3):
            evs = mgr.record_rejection(now)
            for ev in evs:
                jsonschema.validate(instance=ev.to_outbox_payload(), schema=schema)

        # Record fill → resume event
        fill_events = mgr.record_fill()
        for ev in fill_events:
            jsonschema.validate(instance=ev.to_outbox_payload(), schema=schema)


# ---------------------------------------------------------------------------
# Trace-id propagation
# ---------------------------------------------------------------------------


class TestCircuitBreakerTraceIdPropagation:
    def test_event_trace_id_in_outbox_payload(self, mgr: CircuitBreakerManager) -> None:
        """The event's trace_id must appear verbatim in to_outbox_payload()."""
        today = datetime.date(2026, 5, 4)
        events = mgr.record_pnl(-100.0, today)
        assert len(events) == 1
        event = events[0]
        payload = event.to_outbox_payload(triggered_by="orchestrator")
        assert str(event.trace_id) == payload["trace_id"]

    def test_event_trace_id_is_uuid4(self, mgr: CircuitBreakerManager) -> None:
        """Each CircuitBreakerEvent must carry a valid UUID4 trace_id."""
        today = datetime.date(2026, 5, 4)
        events = mgr.record_pnl(-100.0, today)
        assert len(events) == 1
        parsed = uuid.UUID(str(events[0].trace_id))
        assert parsed.version == 4

    def test_consecutive_events_have_distinct_trace_ids(self, mgr: CircuitBreakerManager) -> None:
        """Two separate trip→reset→trip cycles must produce distinct trace_ids."""
        today = datetime.date(2026, 5, 4)
        events1 = mgr.record_pnl(-100.0, today)
        trace_1 = events1[0].trace_id

        mgr.manual_reset("daily_loss", "test")
        tomorrow = datetime.date(2026, 5, 5)
        events2 = mgr.record_pnl(-100.0, tomorrow)
        trace_2 = events2[0].trace_id

        assert trace_1 != trace_2


# ---------------------------------------------------------------------------
# Fill on clean counter
# ---------------------------------------------------------------------------


class TestFillWithCleanCounter:
    def test_fill_on_zero_counter_emits_no_events(self, mgr: CircuitBreakerManager) -> None:
        """record_fill() with zero consecutive rejects and closed breaker → no events."""
        events = mgr.record_fill()
        assert events == []

    def test_fill_on_nonzero_counter_below_threshold_resets_count(
        self, mgr: CircuitBreakerManager
    ) -> None:
        """record_fill() resets counter even when breaker is still closed
        (rejects below threshold but count > 0)."""
        now = datetime.datetime.now(tz=UTC)
        mgr.record_rejection(now)  # count = 1, below threshold=3
        mgr.record_rejection(now)  # count = 2

        # Fill arrives — counter resets but no resume event (breaker is still closed)
        events = mgr.record_fill()
        # Counter should be reset
        assert mgr.get_consecutive_rejects() == 0
        # No resume event because breaker was not open
        assert events == []
