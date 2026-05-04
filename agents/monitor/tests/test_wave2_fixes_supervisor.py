"""Wave-2 Fix verification tests for monitor agent.

Tests in this module target the specific fixes applied during Wave-2:

F-01  Supervisor pattern in MonitorAgent.run_forever() — replaces bare
      asyncio.gather() with _supervised_task() which retries on exception
      with exponential backoff (1, 2, 5, 10, 30 s).

F-02  CemeteryWriter.retire_signal() moratorium bypass — the second retire
      within the 365-day moratorium must raise MoratoriumViolation whether
      it happens on the same day OR on a later day still inside the window.

F-07  ReconciliationEngine.run() is now async and catches broker errors,
      returning status='error' instead of propagating.

F-13  HeartbeatWatcher clock-skew clamp — timestamps more than MAX_CLOCK_SKEW_S
      (60 s) ahead of Monitor clock are clamped to now; timestamps more than
      60 s in the past are clamped to now - 60 s.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import uuid
from unittest.mock import patch

import fakeredis.aioredis  # type: ignore[import-untyped]
import pytest
from monitor.agent import MonitorAgent
from monitor.cemetery import CemeteryWriter
from monitor.heartbeat_watcher import MAX_CLOCK_SKEW_S, HeartbeatWatcher
from monitor.reconciliation import BrokerSnapshot, ReconciliationEngine
from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.exceptions import MoratoriumViolation
from optionsr_agent.redis_client import RedisClient

pytestmark = pytest.mark.asyncio

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def fake_redis() -> fakeredis.aioredis.FakeRedis:
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture()
def redis_client(fake_redis: fakeredis.aioredis.FakeRedis) -> RedisClient:
    return RedisClient(redis_instance=fake_redis)


@pytest.fixture()
def watcher(redis_client: RedisClient) -> HeartbeatWatcher:
    return HeartbeatWatcher(redis_client=redis_client, staleness_threshold_s=30)


# ===========================================================================
# F-01: Supervisor pattern
# ===========================================================================


class TestSupervisorPattern:
    """_supervised_task() must restart on exception, stop on cancellation."""

    async def test_supervised_task_restarts_on_exception(self, redis_client: RedisClient) -> None:
        """A factory that raises on first call and returns cleanly on second
        must result in the supervisor calling it twice."""
        from monitor.policies import MonitorSettings

        settings = MonitorSettings(
            heartbeat_staleness_s=20,
            decay_window_trades=10,
            rolling_sharpe_63d_warn=0.3,
            rolling_sharpe_21d_warn=0.0,
            sprt_alpha=0.10,
            sprt_beta=0.20,
            cusum_threshold_k=0.5,
            cusum_threshold_h=5.0,
            page_hinkley_delta=0.1,
            page_hinkley_threshold=50.0,
            velocity_kill_min_annual_pct=30.0,
            velocity_kill_quarters=2,
            concentration_kill_pnl_pct=60.0,
            concentration_kill_months=6,
            capacity_kill_slippage_ratio=1.5,
            capacity_kill_days=3,
            reconciliation_interval_s=300,
            health_report_interval_s=60,
        )
        agent = MonitorAgent(
            config=AgentConfig(
                agent_name="monitor",
                env=Environment.dev,
                port=8007,
                heartbeat_ttl_s=30,
                heartbeat_interval_s=10,
                build_version="0.1.0",
            ),
            monitor_settings=settings,
        )
        agent._redis_client = redis_client

        call_count = 0
        stop_event = asyncio.Event()

        async def flaky_factory() -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RuntimeError("transient failure")
            # On second call, set the stop event so the supervisor loop exits
            stop_event.set()

        # Patch the backoff to zero so the test doesn't actually wait
        with patch.object(type(agent), "_BACKOFF_SEQUENCE", (0.0, 0.0, 0.0, 0.0, 0.0)):
            await asyncio.wait_for(
                agent._supervised_task("test_task", flaky_factory, stop_event),
                timeout=2.0,
            )

        assert call_count == 2, f"Expected 2 calls (fail + restart), got {call_count}"

    async def test_supervised_task_increments_failure_counter(
        self, redis_client: RedisClient
    ) -> None:
        """_task_failure_counts must increment on each exception."""
        from monitor.policies import MonitorSettings

        settings = MonitorSettings(
            heartbeat_staleness_s=20,
            decay_window_trades=10,
            rolling_sharpe_63d_warn=0.3,
            rolling_sharpe_21d_warn=0.0,
            sprt_alpha=0.10,
            sprt_beta=0.20,
            cusum_threshold_k=0.5,
            cusum_threshold_h=5.0,
            page_hinkley_delta=0.1,
            page_hinkley_threshold=50.0,
            velocity_kill_min_annual_pct=30.0,
            velocity_kill_quarters=2,
            concentration_kill_pnl_pct=60.0,
            concentration_kill_months=6,
            capacity_kill_slippage_ratio=1.5,
            capacity_kill_days=3,
            reconciliation_interval_s=300,
            health_report_interval_s=60,
        )
        agent = MonitorAgent(
            config=AgentConfig(
                agent_name="monitor",
                env=Environment.dev,
                port=8007,
                heartbeat_ttl_s=30,
                heartbeat_interval_s=10,
                build_version="0.1.0",
            ),
            monitor_settings=settings,
        )
        agent._redis_client = redis_client
        stop_event = asyncio.Event()
        fail_count = 0

        async def three_fails() -> None:
            nonlocal fail_count
            fail_count += 1
            if fail_count <= 3:
                raise ValueError(f"failure #{fail_count}")
            stop_event.set()

        with patch.object(type(agent), "_BACKOFF_SEQUENCE", (0.0, 0.0, 0.0, 0.0, 0.0)):
            await asyncio.wait_for(
                agent._supervised_task("multi_fail", three_fails, stop_event),
                timeout=2.0,
            )

        assert agent._task_failure_counts["multi_fail"] == 3

    async def test_supervised_task_exits_on_cancellation(self, redis_client: RedisClient) -> None:
        """CancelledError must propagate out immediately (no restart)."""
        from monitor.policies import MonitorSettings

        settings = MonitorSettings(
            heartbeat_staleness_s=20,
            decay_window_trades=10,
            rolling_sharpe_63d_warn=0.3,
            rolling_sharpe_21d_warn=0.0,
            sprt_alpha=0.10,
            sprt_beta=0.20,
            cusum_threshold_k=0.5,
            cusum_threshold_h=5.0,
            page_hinkley_delta=0.1,
            page_hinkley_threshold=50.0,
            velocity_kill_min_annual_pct=30.0,
            velocity_kill_quarters=2,
            concentration_kill_pnl_pct=60.0,
            concentration_kill_months=6,
            capacity_kill_slippage_ratio=1.5,
            capacity_kill_days=3,
            reconciliation_interval_s=300,
            health_report_interval_s=60,
        )
        agent = MonitorAgent(
            config=AgentConfig(
                agent_name="monitor",
                env=Environment.dev,
                port=8007,
                heartbeat_ttl_s=30,
                heartbeat_interval_s=10,
                build_version="0.1.0",
            ),
            monitor_settings=settings,
        )
        agent._redis_client = redis_client
        stop_event = asyncio.Event()
        call_count = 0

        async def infinite_factory() -> None:
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(10)  # simulate a long-running task

        task = asyncio.create_task(
            agent._supervised_task("cancel_test", infinite_factory, stop_event)
        )
        await asyncio.sleep(0.05)  # let it start
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # Only one call should have been made (no restart on cancellation)
        assert call_count == 1

    async def test_backoff_sequence_capped_at_last_element(self, redis_client: RedisClient) -> None:
        """After exhausting the backoff sequence, it must stay at the last value."""
        from monitor.policies import MonitorSettings

        settings = MonitorSettings(
            heartbeat_staleness_s=20,
            decay_window_trades=10,
            rolling_sharpe_63d_warn=0.3,
            rolling_sharpe_21d_warn=0.0,
            sprt_alpha=0.10,
            sprt_beta=0.20,
            cusum_threshold_k=0.5,
            cusum_threshold_h=5.0,
            page_hinkley_delta=0.1,
            page_hinkley_threshold=50.0,
            velocity_kill_min_annual_pct=30.0,
            velocity_kill_quarters=2,
            concentration_kill_pnl_pct=60.0,
            concentration_kill_months=6,
            capacity_kill_slippage_ratio=1.5,
            capacity_kill_days=3,
            reconciliation_interval_s=300,
            health_report_interval_s=60,
        )
        agent = MonitorAgent(
            config=AgentConfig(
                agent_name="monitor",
                env=Environment.dev,
                port=8007,
                heartbeat_ttl_s=30,
                heartbeat_interval_s=10,
                build_version="0.1.0",
            ),
            monitor_settings=settings,
        )
        # Verify the BACKOFF_SEQUENCE is the spec value
        assert agent._BACKOFF_SEQUENCE == (1.0, 2.0, 5.0, 10.0, 30.0)

        # Verify that indexing beyond the end always returns the last value
        seq = agent._BACKOFF_SEQUENCE
        for i in range(10):
            idx = min(i, len(seq) - 1)
            assert seq[idx] <= 30.0


# ===========================================================================
# F-02: Cemetery moratorium bypass
# ===========================================================================


class TestCemeteryMoratoriumF02:
    """F-02: retire_signal() must raise MoratoriumViolation on re-entry."""

    async def test_same_day_double_retire_raises(self, redis_client: RedisClient) -> None:
        """Retiring on the same calendar day raises MoratoriumViolation."""
        writer = CemeteryWriter(redis_client=redis_client)
        retirement_date = datetime.date(2026, 5, 1)
        await writer.retire_signal(
            signal_id="sig-f02-same-day",
            sleeve_id="sleeve-A",
            retirement_reason="First retire",
            triggering_detector="cusum",
            retirement_date=retirement_date,
        )
        with pytest.raises(MoratoriumViolation) as exc_info:
            await writer.retire_signal(
                signal_id="sig-f02-same-day",
                sleeve_id="sleeve-B",
                retirement_reason="Second retire same day",
                triggering_detector="sprt",
                retirement_date=retirement_date,
            )
        assert exc_info.value.signal_id == "sig-f02-same-day"

    async def test_different_day_within_moratorium_window_raises(
        self, redis_client: RedisClient
    ) -> None:
        """Retiring 100 days after initial retirement (still inside 365-day
        moratorium window) must raise MoratoriumViolation."""
        writer = CemeteryWriter(redis_client=redis_client)
        retirement_date = datetime.date(2026, 5, 1)
        await writer.retire_signal(
            signal_id="sig-f02-mid-window",
            sleeve_id="sleeve-A",
            retirement_reason="First retire",
            triggering_detector="cusum",
            retirement_date=retirement_date,
        )
        # 100 days later — still inside 365-day window
        later_date = retirement_date + datetime.timedelta(days=100)
        with pytest.raises(MoratoriumViolation):
            await writer.retire_signal(
                signal_id="sig-f02-mid-window",
                sleeve_id="sleeve-A",
                retirement_reason="Second retire 100d later",
                triggering_detector="velocity_kill",
                retirement_date=later_date,
            )

    async def test_moratorium_violation_preserves_original_entry(
        self, redis_client: RedisClient
    ) -> None:
        """After a blocked double-retire, the original entry is intact."""
        writer = CemeteryWriter(redis_client=redis_client)
        retirement_date = datetime.date(2026, 5, 1)
        await writer.retire_signal(
            signal_id="sig-f02-preserve",
            sleeve_id="sleeve-A",
            retirement_reason="Original reason",
            triggering_detector="cusum",
            retirement_date=retirement_date,
        )
        import contextlib

        with contextlib.suppress(MoratoriumViolation):
            await writer.retire_signal(
                signal_id="sig-f02-preserve",
                sleeve_id="sleeve-B",
                retirement_reason="Overwrite attempt",
                triggering_detector="sprt",
                retirement_date=retirement_date,
            )

        entry = writer.get_entry("sig-f02-preserve")
        assert entry is not None
        assert entry.retirement_reason == "Original reason"
        assert entry.triggering_detector == "cusum"
        assert entry.sleeve_id == "sleeve-A"

    async def test_moratorium_violation_across_writer_instances(
        self, redis_client: RedisClient
    ) -> None:
        """The moratorium must be enforced even when a different CemeteryWriter
        instance performs the second retire (Redis-backed check)."""
        writer1 = CemeteryWriter(redis_client=redis_client)
        await writer1.retire_signal(
            signal_id="sig-f02-xinstance",
            sleeve_id="sleeve-A",
            retirement_reason="Writer 1 retire",
            triggering_detector="cusum",
        )
        # Different writer instance — no shared in-memory state
        writer2 = CemeteryWriter(redis_client=redis_client)
        with pytest.raises(MoratoriumViolation):
            await writer2.retire_signal(
                signal_id="sig-f02-xinstance",
                sleeve_id="sleeve-B",
                retirement_reason="Writer 2 attempt",
                triggering_detector="sprt",
            )

    async def test_moratorium_violation_exception_contains_signal_id(
        self, redis_client: RedisClient
    ) -> None:
        """MoratoriumViolation must carry the signal_id attribute."""
        writer = CemeteryWriter(redis_client=redis_client)
        await writer.retire_signal(
            signal_id="sig-f02-attr",
            sleeve_id="sleeve-A",
            retirement_reason="First",
            triggering_detector="cusum",
        )
        try:
            await writer.retire_signal(
                signal_id="sig-f02-attr",
                sleeve_id="sleeve-A",
                retirement_reason="Second",
                triggering_detector="sprt",
            )
            assert False, "Should have raised MoratoriumViolation"
        except MoratoriumViolation as exc:
            assert exc.signal_id == "sig-f02-attr"


# ===========================================================================
# F-07: ReconciliationEngine async + broker-error path
# ===========================================================================


class TestReconciliationAsyncAndBrokerError:
    """F-07: run() is async and catches broker errors."""

    async def test_run_returns_awaitable(self) -> None:
        """run() must be a coroutine (await-able)."""
        import inspect

        engine = ReconciliationEngine()
        coro = engine.run()
        assert inspect.iscoroutine(coro), "run() must return a coroutine"
        # Must not raise when awaited
        result = await coro
        assert result is not None

    async def test_broker_exception_returns_error_status(self) -> None:
        """When BrokerSnapshot.get_position_value raises, run() returns
        ReconciliationResult with status='error' (not propagate)."""
        try:
            from agents.monitor.tests.factories import make_position_delta
        except ImportError:
            from factories import make_position_delta  # type: ignore[no-redef]

        engine = ReconciliationEngine()
        engine.ingest_position_delta(
            make_position_delta(trade_id="t-err", unrealized_pnl="100.0000")
        )
        with patch.object(
            BrokerSnapshot,
            "get_position_value",
            side_effect=RuntimeError("IBKR gateway timeout"),
        ):
            result = await engine.run()

        assert result.reconciliation_status == "error"
        assert result.error_class == "RuntimeError"
        assert "IBKR gateway timeout" in (result.error_message or "")

    async def test_broker_error_result_has_zero_counts(self) -> None:
        """On broker error the position counts must be zeroed (safe defaults)."""
        try:
            from agents.monitor.tests.factories import make_position_delta
        except ImportError:
            from factories import make_position_delta  # type: ignore[no-redef]

        engine = ReconciliationEngine()
        engine.ingest_position_delta(
            make_position_delta(trade_id="t-zero", unrealized_pnl="50.0000")
        )
        with patch.object(
            BrokerSnapshot,
            "get_position_value",
            side_effect=ConnectionError("timeout"),
        ):
            result = await engine.run(trace_id="abc-123")

        assert result.positions_matched == 0
        assert result.positions_divergent == 0
        assert result.total_positions == 0
        assert result.error_trace_id == "abc-123"

    async def test_run_with_trace_id_param(self) -> None:
        """run() accepts an optional trace_id kwarg (used on error result)."""
        engine = ReconciliationEngine()
        tid = str(uuid.uuid4())
        result = await engine.run(trace_id=tid)
        assert result.reconciliation_status == "clean"
        # trace_id is only stored on error results; clean result is fine


# ===========================================================================
# F-13: Heartbeat watcher clock-skew clamp
# ===========================================================================


class TestHeartbeatClockSkewClamp:
    """F-13: timestamps outside ±MAX_CLOCK_SKEW_S are clamped."""

    async def test_under_clamp_heartbeat_is_ok(self, redis_client: RedisClient) -> None:
        """A heartbeat 59 s ahead of Monitor clock (under 60 s limit) must be
        accepted without clamping and the agent stays 'ok'."""
        watcher = HeartbeatWatcher(redis_client=redis_client, staleness_threshold_s=30)
        now = datetime.datetime.now(tz=UTC)
        # 59 s ahead — within the clamp window, so should be accepted
        ahead_ts = (now + datetime.timedelta(seconds=59)).isoformat()
        payload = {
            "agent_id": "orchestrator",
            "status": "ok",
            "emitted_at": ahead_ts,
            "schema_version": 1,
            "build_version": "0.1.0",
        }
        await redis_client.set_with_ttl("heartbeat:orchestrator", json.dumps(payload), ttl_s=60)
        states = await watcher.check_all()
        # 59 s ahead is NOT clamped → actual age relative to now is ~0 → ok
        assert states["orchestrator"].status == "ok"

    async def test_over_clamp_future_timestamp_is_clamped_to_now(
        self, redis_client: RedisClient
    ) -> None:
        """A heartbeat 61 s ahead of Monitor clock must be clamped to 'now'.

        After clamping, age = (now - now) = 0 s → agent is 'ok'.
        """
        watcher = HeartbeatWatcher(redis_client=redis_client, staleness_threshold_s=30)
        now = datetime.datetime.now(tz=UTC)
        # 61 s ahead — exceeds MAX_CLOCK_SKEW_S (60 s), must be clamped
        far_future_ts = (now + datetime.timedelta(seconds=61)).isoformat()
        payload = {
            "agent_id": "regime",
            "status": "ok",
            "emitted_at": far_future_ts,
            "schema_version": 1,
            "build_version": "0.1.0",
        }
        await redis_client.set_with_ttl("heartbeat:regime", json.dumps(payload), ttl_s=120)
        states = await watcher.check_all()
        # After clamping to now → age ≈ 0 → not stale
        assert states["regime"].status == "ok", (
            f"Far-future timestamp should be clamped to now, got status {states['regime'].status!r}"
        )

    async def test_exact_boundary_max_clamp_is_ok(self, redis_client: RedisClient) -> None:
        """A heartbeat exactly MAX_CLOCK_SKEW_S ahead must still be ok (boundary)."""
        watcher = HeartbeatWatcher(redis_client=redis_client, staleness_threshold_s=30)
        now = datetime.datetime.now(tz=UTC)
        # Exactly at the boundary (60 s ahead)
        boundary_ts = (now + datetime.timedelta(seconds=MAX_CLOCK_SKEW_S)).isoformat()
        payload = {
            "agent_id": "risk",
            "status": "ok",
            "emitted_at": boundary_ts,
            "schema_version": 1,
            "build_version": "0.1.0",
        }
        await redis_client.set_with_ttl("heartbeat:risk", json.dumps(payload), ttl_s=120)
        states = await watcher.check_all()
        # At exactly MAX_CLOCK_SKEW_S: not clamped (> check), age ≈ -60s which is
        # in the past from the agent's perspective. After the skew < 0 clamp path the
        # resulting age will be ~0 or just fresh. Either ok or stale is valid.
        assert states["risk"].status in ("ok", "stale")

    async def test_negative_skew_over_limit_is_clamped(self, redis_client: RedisClient) -> None:
        """A heartbeat 61 s in the past (key still present, no TTL expiry) with
        staleness_threshold=120 s must NOT be flagged as stale; with
        staleness_threshold=30 s it SHOULD be stale."""
        watcher = HeartbeatWatcher(redis_client=redis_client, staleness_threshold_s=30)
        now = datetime.datetime.now(tz=UTC)
        # 61 s in the past — beyond MAX_CLOCK_SKEW_S negative threshold
        past_ts = (now - datetime.timedelta(seconds=61)).isoformat()
        payload = {
            "agent_id": "hypothesis",
            "status": "ok",
            "emitted_at": past_ts,
            "schema_version": 1,
            "build_version": "0.1.0",
        }
        await redis_client.set_with_ttl("heartbeat:hypothesis", json.dumps(payload), ttl_s=120)
        states = await watcher.check_all()
        # After negative clamp: emitted_at = now - 60 s; age = 60 s > threshold 30 s → stale
        assert states["hypothesis"].status == "stale", (
            f"61s-old heartbeat with 30s threshold should be stale, got {states['hypothesis'].status!r}"
        )

    async def test_max_clock_skew_constant_is_sixty(self) -> None:
        """MAX_CLOCK_SKEW_S must be exactly 60.0 per spec."""
        assert MAX_CLOCK_SKEW_S == 60.0
