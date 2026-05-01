"""Tests for orchestrator.schedule."""

from __future__ import annotations

import datetime
import uuid
from zoneinfo import ZoneInfo

import pytest
from orchestrator.policies import OrchestratorSettings
from orchestrator.schedule import (
    MarketScheduler,
    _in_rth,
    _is_trading_day,
    build_schedule_tick_payload,
)

UTC = datetime.UTC
ET = ZoneInfo("America/New_York")


@pytest.fixture()
def scheduler() -> MarketScheduler:
    return MarketScheduler(OrchestratorSettings())


# ---------------------------------------------------------------------------
# Helper function tests
# ---------------------------------------------------------------------------


class TestIsTradingDay:
    def test_monday_is_trading_day(self) -> None:
        dt = datetime.datetime(2026, 5, 4, 10, 0, tzinfo=ET)  # Monday
        assert _is_trading_day(dt) is True

    def test_friday_is_trading_day(self) -> None:
        dt = datetime.datetime(2026, 5, 8, 10, 0, tzinfo=ET)  # Friday
        assert _is_trading_day(dt) is True

    def test_saturday_is_not_trading_day(self) -> None:
        dt = datetime.datetime(2026, 5, 9, 10, 0, tzinfo=ET)  # Saturday
        assert _is_trading_day(dt) is False

    def test_sunday_is_not_trading_day(self) -> None:
        dt = datetime.datetime(2026, 5, 10, 10, 0, tzinfo=ET)  # Sunday
        assert _is_trading_day(dt) is False


class TestInRTH:
    def test_930_is_rth(self) -> None:
        dt = datetime.datetime(2026, 5, 4, 9, 30, 0, tzinfo=ET)
        assert _in_rth(dt) is True

    def test_1200_is_rth(self) -> None:
        dt = datetime.datetime(2026, 5, 4, 12, 0, 0, tzinfo=ET)
        assert _in_rth(dt) is True

    def test_1559_is_rth(self) -> None:
        dt = datetime.datetime(2026, 5, 4, 15, 59, 0, tzinfo=ET)
        assert _in_rth(dt) is True

    def test_1600_is_not_rth(self) -> None:
        dt = datetime.datetime(2026, 5, 4, 16, 0, 0, tzinfo=ET)
        assert _in_rth(dt) is False

    def test_929_is_not_rth(self) -> None:
        dt = datetime.datetime(2026, 5, 4, 9, 29, 0, tzinfo=ET)
        assert _in_rth(dt) is False

    def test_before_market_open(self) -> None:
        dt = datetime.datetime(2026, 5, 4, 8, 0, 0, tzinfo=ET)
        assert _in_rth(dt) is False


# ---------------------------------------------------------------------------
# MarketScheduler.due_cadences
# ---------------------------------------------------------------------------


class TestMarketSchedulerCadences:
    def test_no_cadences_on_weekend(self, scheduler: MarketScheduler) -> None:
        # Saturday
        sat_utc = datetime.datetime(2026, 5, 9, 15, 0, 0, tzinfo=UTC)
        due = scheduler.due_cadences(sat_utc)
        assert due == []

    def test_daily_close_fires_at_correct_time(self, scheduler: MarketScheduler) -> None:
        # 16:20 ET on a Monday = 20:20 UTC in summer (EDT = UTC-4)
        # May 4, 2026 is in EDT
        close_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        due = scheduler.due_cadences(close_utc)
        cadences = [c for c, _ in due]
        assert "daily_close" in cadences

    def test_premarket_fires_at_0925_et(self, scheduler: MarketScheduler) -> None:
        # 09:25 ET = 13:25 UTC in EDT
        premarket_utc = datetime.datetime(2026, 5, 4, 13, 25, 0, tzinfo=UTC)
        due = scheduler.due_cadences(premarket_utc)
        cadences = [c for c, _ in due]
        assert "premarket_scan" in cadences

    def test_eod_reconcile_fires_at_1700_et(self, scheduler: MarketScheduler) -> None:
        # 17:00 ET = 21:00 UTC in EDT
        eod_utc = datetime.datetime(2026, 5, 4, 21, 0, 0, tzinfo=UTC)
        due = scheduler.due_cadences(eod_utc)
        cadences = [c for c, _ in due]
        assert "eod_reconcile" in cadences

    def test_rth_continuous_fires_during_rth(self, scheduler: MarketScheduler) -> None:
        # 11:00 ET = 15:00 UTC in EDT
        rth_utc = datetime.datetime(2026, 5, 4, 15, 0, 0, tzinfo=UTC)
        due = scheduler.due_cadences(rth_utc)
        cadences = [c for c, _ in due]
        assert "rth_continuous" in cadences

    def test_intraday_1min_fires_during_rth(self, scheduler: MarketScheduler) -> None:
        rth_utc = datetime.datetime(2026, 5, 4, 15, 0, 0, tzinfo=UTC)
        due = scheduler.due_cadences(rth_utc)
        cadences = [c for c, _ in due]
        assert "intraday_1min" in cadences

    def test_no_rth_cadences_before_rth(self, scheduler: MarketScheduler) -> None:
        # 08:00 ET = 12:00 UTC in EDT
        pre_rth_utc = datetime.datetime(2026, 5, 4, 12, 0, 0, tzinfo=UTC)
        due = scheduler.due_cadences(pre_rth_utc)
        cadences = [c for c, _ in due]
        assert "rth_continuous" not in cadences
        assert "intraday_1min" not in cadences

    def test_no_double_fire_same_minute(self, scheduler: MarketScheduler) -> None:
        # Call due_cadences twice in the same minute
        close_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        due1 = scheduler.due_cadences(close_utc)
        due2 = scheduler.due_cadences(close_utc)
        cadences1 = [c for c, _ in due1]
        cadences2 = [c for c, _ in due2]
        if "daily_close" in cadences1:
            assert "daily_close" not in cadences2

    def test_fires_on_different_minutes(self, scheduler: MarketScheduler) -> None:
        # 11:00 and 11:01 ET both trigger rth_continuous
        rth1 = datetime.datetime(2026, 5, 4, 15, 0, 0, tzinfo=UTC)  # 11:00 ET
        rth2 = datetime.datetime(2026, 5, 4, 15, 1, 0, tzinfo=UTC)  # 11:01 ET
        due1 = scheduler.due_cadences(rth1)
        due2 = scheduler.due_cadences(rth2)
        c1 = [c for c, _ in due1]
        c2 = [c for c, _ in due2]
        assert "rth_continuous" in c1
        assert "rth_continuous" in c2

    def test_targets_for_daily_close(self, scheduler: MarketScheduler) -> None:
        close_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        due = scheduler.due_cadences(close_utc)
        for cadence, targets in due:
            if cadence == "daily_close":
                assert "regime" in targets

    def test_targets_for_premarket(self, scheduler: MarketScheduler) -> None:
        premarket_utc = datetime.datetime(2026, 5, 4, 13, 25, 0, tzinfo=UTC)
        due = scheduler.due_cadences(premarket_utc)
        for cadence, targets in due:
            if cadence == "premarket_scan":
                assert "signal_research" in targets

    def test_reset_clears_last_fired(self, scheduler: MarketScheduler) -> None:
        close_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        scheduler.due_cadences(close_utc)
        scheduler.reset()
        due = scheduler.due_cadences(close_utc)
        cadences = [c for c, _ in due]
        assert "daily_close" in cadences


# ---------------------------------------------------------------------------
# build_schedule_tick_payload
# ---------------------------------------------------------------------------


class TestBuildScheduleTickPayload:
    def test_valid_payload_structure(self) -> None:
        trace_id = uuid.uuid4()
        now = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        payload = build_schedule_tick_payload(
            target_agent="regime",
            cadence="daily_close",
            now_utc=now,
            trace_id=trace_id,
        )
        assert payload["schema_version"] == 1
        assert payload["target_agent"] == "regime"
        assert payload["cadence"] == "daily_close"
        assert str(trace_id) in str(payload["trace_id"])
        assert "emitted_at" in payload
        assert "tick_date" in payload
        assert "tick_ts" in payload

    def test_override_reason_included(self) -> None:
        trace_id = uuid.uuid4()
        now = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        payload = build_schedule_tick_payload(
            target_agent="regime",
            cadence="daily_close",
            now_utc=now,
            trace_id=trace_id,
            override_reason="manual test fire",
        )
        assert payload["override_reason"] == "manual test fire"

    def test_no_override_reason_by_default(self) -> None:
        trace_id = uuid.uuid4()
        now = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        payload = build_schedule_tick_payload(
            target_agent="regime",
            cadence="daily_close",
            now_utc=now,
            trace_id=trace_id,
        )
        assert "override_reason" not in payload

    def test_tick_date_matches_utc_date(self) -> None:
        trace_id = uuid.uuid4()
        now = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        payload = build_schedule_tick_payload("regime", "daily_close", now, trace_id)
        assert payload["tick_date"] == "2026-05-04"
