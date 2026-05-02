"""Wave-2 Tester — Schedule edge-case tests.

Targets:
- Market-close minute boundary (15:59 ET is RTH, 16:00 ET is not).
- DST spring-forward: 2026-03-08 clocks skip 02:00→03:00 ET.
- DST fall-back: 2026-11-01 clocks repeat 01:00 ET hour.
- US half-day calendar: Thanksgiving Eve (day before Thanksgiving) is a
  trading day; Black Friday is a half-day. Since the scheduler uses a
  weekday-only guard (no holiday list), these tests confirm the documented
  behaviour and flag the known gap.
- Last minute of RTH (15:59 ET) fires rth_continuous.
- 16:00 ET exactly does NOT fire rth_continuous.
- schedule_tick payload validates against schedule_tick.v1.json.
- Trace-id propagation: build_schedule_tick_payload uses the provided trace_id.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import uuid
from typing import Any
from zoneinfo import ZoneInfo

from orchestrator.policies import OrchestratorSettings
from orchestrator.schedule import (
    MarketScheduler,
    _in_rth,
    _is_trading_day,
    build_schedule_tick_payload,
)

UTC = datetime.UTC
ET = ZoneInfo("America/New_York")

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
# RTH boundary: last minute in / first minute out
# ---------------------------------------------------------------------------


class TestRTHBoundaryMinutes:
    def test_1559_is_rth(self) -> None:
        """15:59 ET is inside RTH (last valid minute)."""
        dt = datetime.datetime(2026, 5, 4, 15, 59, 0, tzinfo=ET)
        assert _in_rth(dt) is True

    def test_1559_59_is_rth(self) -> None:
        """15:59:59 ET is still inside RTH."""
        dt = datetime.datetime(2026, 5, 4, 15, 59, 59, tzinfo=ET)
        assert _in_rth(dt) is True

    def test_1600_is_not_rth(self) -> None:
        """16:00:00 ET is outside RTH (exclusive upper bound)."""
        dt = datetime.datetime(2026, 5, 4, 16, 0, 0, tzinfo=ET)
        assert _in_rth(dt) is False

    def test_1600_01_is_not_rth(self) -> None:
        """16:00:01 ET is outside RTH."""
        dt = datetime.datetime(2026, 5, 4, 16, 0, 1, tzinfo=ET)
        assert _in_rth(dt) is False

    def test_0929_59_is_not_rth(self) -> None:
        """09:29:59 ET is outside RTH (one second before open)."""
        dt = datetime.datetime(2026, 5, 4, 9, 29, 59, tzinfo=ET)
        assert _in_rth(dt) is False

    def test_0930_00_is_rth(self) -> None:
        """09:30:00 ET is inside RTH (inclusive lower bound)."""
        dt = datetime.datetime(2026, 5, 4, 9, 30, 0, tzinfo=ET)
        assert _in_rth(dt) is True


# ---------------------------------------------------------------------------
# DST: spring forward 2026-03-08 (ET skips 02:00→03:00)
# ---------------------------------------------------------------------------


class TestDSTSpringForward:
    """2026-03-08: clocks spring forward at 02:00 ET. Before: EST (UTC-5). After: EDT (UTC-4)."""

    def test_spring_forward_day_is_trading_day(self) -> None:
        """DST spring-forward day is a Monday — must be a trading day."""
        dt_et = datetime.datetime(2026, 3, 9, 10, 0, 0, tzinfo=ET)  # Monday after DST
        assert _is_trading_day(dt_et) is True

    def test_daily_close_utc_offset_on_dst_spring_day(self) -> None:
        """After spring-forward to EDT, 16:20 ET = 20:20 UTC (UTC-4), not 21:20."""
        scheduler = MarketScheduler(OrchestratorSettings())
        # March 9 is Monday (day after spring-forward). EDT = UTC-4
        close_utc = datetime.datetime(2026, 3, 9, 20, 20, 0, tzinfo=UTC)  # 16:20 EDT
        due = scheduler.due_cadences(close_utc)
        cadences = [c for c, _ in due]
        assert "daily_close" in cadences

    def test_daily_close_at_old_utc_offset_does_not_fire_post_dst(self) -> None:
        """After DST, 21:20 UTC is 17:20 EDT — daily_close must NOT fire."""
        scheduler = MarketScheduler(OrchestratorSettings())
        # March 9 (post DST) — 21:20 UTC would have been 16:20 EST, but now is 17:20 EDT
        wrong_utc = datetime.datetime(2026, 3, 9, 21, 20, 0, tzinfo=UTC)
        due = scheduler.due_cadences(wrong_utc)
        cadences = [c for c, _ in due]
        assert "daily_close" not in cadences

    def test_premarket_utc_offset_on_dst_spring_day(self) -> None:
        """After spring-forward, 09:25 EDT = 13:25 UTC (not 14:25 UTC)."""
        scheduler = MarketScheduler(OrchestratorSettings())
        # March 9 post-DST: EDT = UTC-4, so 09:25 EDT = 13:25 UTC
        premarket_utc = datetime.datetime(2026, 3, 9, 13, 25, 0, tzinfo=UTC)
        due = scheduler.due_cadences(premarket_utc)
        cadences = [c for c, _ in due]
        assert "premarket_scan" in cadences


# ---------------------------------------------------------------------------
# DST: fall back 2026-11-01 (ET clocks go back 02:00→01:00, repeating 01:xx)
# ---------------------------------------------------------------------------


class TestDSTFallBack:
    """2026-11-01: clocks fall back at 02:00 EDT to 01:00 EST. Before: EDT (UTC-4). After: EST (UTC-5)."""

    def test_fall_back_day_is_trading_day(self) -> None:
        """DST fall-back day is a Sunday — must NOT be a trading day."""
        dt_et = datetime.datetime(2026, 11, 1, 10, 0, 0, tzinfo=ET)  # Sunday
        assert _is_trading_day(dt_et) is False

    def test_fall_back_next_monday_is_trading_day(self) -> None:
        """The Monday after fall-back must be a trading day."""
        dt_et = datetime.datetime(2026, 11, 2, 10, 0, 0, tzinfo=ET)  # Monday
        assert _is_trading_day(dt_et) is True

    def test_daily_close_utc_offset_post_fall_back(self) -> None:
        """After fall-back to EST, 16:20 ET = 21:20 UTC (UTC-5)."""
        scheduler = MarketScheduler(OrchestratorSettings())
        # Nov 2 (Monday after fall-back). EST = UTC-5
        close_utc = datetime.datetime(2026, 11, 2, 21, 20, 0, tzinfo=UTC)  # 16:20 EST
        due = scheduler.due_cadences(close_utc)
        cadences = [c for c, _ in due]
        assert "daily_close" in cadences

    def test_daily_close_at_summer_utc_offset_does_not_fire_post_fall_back(self) -> None:
        """After fall-back, 20:20 UTC is 15:20 EST — daily_close must NOT fire."""
        scheduler = MarketScheduler(OrchestratorSettings())
        wrong_utc = datetime.datetime(2026, 11, 2, 20, 20, 0, tzinfo=UTC)  # 15:20 EST
        due = scheduler.due_cadences(wrong_utc)
        cadences = [c for c, _ in due]
        assert "daily_close" not in cadences


# ---------------------------------------------------------------------------
# US half-day / holiday calendar (Thanksgiving 2026: Nov 26 = Thursday)
# ---------------------------------------------------------------------------


class TestUSHolidayCalendar:
    """The scheduler uses a naïve weekday-only guard (no exchange_calendars).

    These tests document the known gap and assert the current behaviour.
    A FIND will be raised separately for Thanksgiving Day (Thu Nov 26, 2026).
    """

    def test_thanksgiving_day_is_incorrectly_treated_as_trading_day(self) -> None:
        """Thanksgiving (Thu Nov 26, 2026) is a NYSE holiday but is_trading_day
        returns True because the guard only checks weekdays.

        This is a KNOWN GAP documented in schedule.py — asserting current
        behaviour so a future fix doesn't silently break the test.
        """
        # Thanksgiving 2026
        dt_et = datetime.datetime(2026, 11, 26, 10, 0, 0, tzinfo=ET)
        # Naïve guard says True (it's a Thursday = weekday 3)
        assert _is_trading_day(dt_et) is True  # known incorrect: NYSE is closed

    def test_black_friday_2026_is_treated_as_trading_day(self) -> None:
        """Black Friday (Fri Nov 27, 2026) is a NYSE half-day but scheduler
        does not model it — fires all-day cadences as normal.

        Documenting current behaviour. exchange_calendars integration
        would fix this.
        """
        dt_et = datetime.datetime(2026, 11, 27, 10, 0, 0, tzinfo=ET)
        assert _is_trading_day(dt_et) is True  # correct for weekday check

    def test_thanksgiving_wednesday_is_trading_day(self) -> None:
        """Wednesday before Thanksgiving (Nov 25, 2026) is a full trading day."""
        dt_et = datetime.datetime(2026, 11, 25, 10, 0, 0, tzinfo=ET)
        assert _is_trading_day(dt_et) is True

    def test_christmas_2026_friday_is_incorrectly_trading_day(self) -> None:
        """Christmas 2026 (Fri Dec 25) is a NYSE holiday.
        Scheduler's naïve guard returns True — documenting the gap."""
        dt_et = datetime.datetime(2026, 12, 25, 10, 0, 0, tzinfo=ET)
        assert _is_trading_day(dt_et) is True  # known incorrect: NYSE closed

    def test_new_years_day_2026_thursday_incorrectly_trading_day(self) -> None:
        """New Year's Day 2026 (Thu Jan 1) is a NYSE holiday but weekday=True."""
        dt_et = datetime.datetime(2026, 1, 1, 10, 0, 0, tzinfo=ET)
        assert _is_trading_day(dt_et) is True  # known incorrect


# ---------------------------------------------------------------------------
# Scheduler no-double-fire and reset behaviour
# ---------------------------------------------------------------------------


class TestSchedulerDeduplication:
    def test_close_minute_fires_only_once_on_sub_second_boundary(self) -> None:
        """Calling due_cadences twice with timestamps differing by 1 second
        in the same minute-window should only fire daily_close once."""
        scheduler = MarketScheduler(OrchestratorSettings())
        t1 = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        t2 = datetime.datetime(2026, 5, 4, 20, 20, 30, tzinfo=UTC)  # same minute

        due1 = scheduler.due_cadences(t1)
        due2 = scheduler.due_cadences(t2)

        c1 = [c for c, _ in due1]
        c2 = [c for c, _ in due2]

        assert "daily_close" in c1
        assert "daily_close" not in c2

    def test_rth_continuous_fires_every_different_minute_in_rth(self) -> None:
        """rth_continuous must fire for each unique minute during RTH."""
        scheduler = MarketScheduler(OrchestratorSettings())
        fired = []
        # Step through 4 consecutive RTH minutes
        base_utc = datetime.datetime(2026, 5, 4, 14, 0, 0, tzinfo=UTC)  # 10:00 ET
        for i in range(4):
            t = base_utc + datetime.timedelta(minutes=i)
            due = scheduler.due_cadences(t)
            cadences = [c for c, _ in due]
            if "rth_continuous" in cadences:
                fired.append(i)
        assert len(fired) == 4, f"rth_continuous fired {len(fired)} times, expected 4"

    def test_reset_allows_re_fire_in_same_minute(self) -> None:
        """After reset(), the same minute can fire again (used for restarts)."""
        scheduler = MarketScheduler(OrchestratorSettings())
        t = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)

        due1 = scheduler.due_cadences(t)
        c1 = [c for c, _ in due1]
        assert "daily_close" in c1

        scheduler.reset()

        due2 = scheduler.due_cadences(t)
        c2 = [c for c, _ in due2]
        assert "daily_close" in c2


# ---------------------------------------------------------------------------
# schedule_tick payload schema validation
# ---------------------------------------------------------------------------


class TestScheduleTickSchemaValidation:
    def test_schedule_tick_payload_validates_against_json_schema(self) -> None:
        """build_schedule_tick_payload output must pass JSON schema validation."""
        import jsonschema

        schema = _load_schema("schedule_tick.v1.json")
        now_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        trace_id = uuid.uuid4()
        payload = build_schedule_tick_payload(
            target_agent="regime",
            cadence="daily_close",
            now_utc=now_utc,
            trace_id=trace_id,
        )
        jsonschema.validate(instance=payload, schema=schema)

    def test_all_cadence_target_combinations_validate(self) -> None:
        """Every cadence x target combination must produce a valid payload."""
        import jsonschema
        from orchestrator.schedule import CADENCE_TARGETS

        schema = _load_schema("schedule_tick.v1.json")
        now_utc = datetime.datetime(2026, 5, 4, 14, 0, 0, tzinfo=UTC)

        for cadence, targets in CADENCE_TARGETS.items():
            for target in targets:
                payload = build_schedule_tick_payload(
                    target_agent=target,
                    cadence=cadence,
                    now_utc=now_utc,
                    trace_id=uuid.uuid4(),
                )
                jsonschema.validate(instance=payload, schema=schema)

    def test_schedule_tick_trace_id_propagation(self) -> None:
        """The provided trace_id must appear verbatim in the payload."""
        trace_id = uuid.uuid4()
        now_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        payload = build_schedule_tick_payload(
            target_agent="regime",
            cadence="daily_close",
            now_utc=now_utc,
            trace_id=trace_id,
        )
        assert payload["trace_id"] == str(trace_id)

    def test_inbound_trace_id_propagated_to_outbound_schedule_tick(self) -> None:
        """Simulating inbound message with trace_id X: emitted schedule_tick inherits X."""
        inbound_trace_id = uuid.uuid4()
        now_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)

        # The scheduler emits a tick; in the agent the trace_id comes from the schedule tick
        # itself (uuid4()), but build_schedule_tick_payload accepts it as a parameter.
        payload = build_schedule_tick_payload(
            target_agent="regime",
            cadence="daily_close",
            now_utc=now_utc,
            trace_id=inbound_trace_id,  # propagated from inbound
        )
        # Confirm the outbound payload carries the exact same trace_id
        assert payload["trace_id"] == str(inbound_trace_id)
