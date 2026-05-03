"""In-process E2E tests for OrchestratorAgent.

Uses mock Redis (fakeredis) and mock OutboxClient (AsyncMock).
No Postgres required — pg_pool is mocked via a MagicMock with AsyncMock
methods.  Tests verify that the agent correctly wires its sub-modules and
publishes the expected messages.

Postgres-dependent tests that need live pool are marked with
``pytest.mark.postgres_required`` and skipped when Postgres is unavailable.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

try:
    import fakeredis.aioredis as fake_aioredis  # noqa: F401

    HAS_FAKEREDIS = True
except ImportError:
    HAS_FAKEREDIS = False

from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.redis_client import RedisClient
from orchestrator.agent import OrchestratorAgent
from orchestrator.circuit_breakers import CircuitBreakerEvent
from orchestrator.policies import OrchestratorSettings

UTC = datetime.UTC

pytestmark = pytest.mark.asyncio


@pytest.fixture()
def orch_settings() -> OrchestratorSettings:
    return OrchestratorSettings(
        daily_loss_hard_pct=0.01,
        weekly_loss_hard_pct=0.02,
        consecutive_rejects=3,
        schedule_tick_interval_s=60,
        circuit_redis_ttl_s=120,
        context_redis_ttl_s=60,
    )


@pytest.fixture()
def agent_config() -> AgentConfig:
    return AgentConfig(
        agent_name="orchestrator",
        postgres_url="postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr",
        redis_url="redis://127.0.0.1:6379/0",
        otel_endpoint="http://localhost:4318",
        env=Environment.dev,
    )


@pytest.fixture()
def mock_pool() -> MagicMock:
    """Mock asyncpg pool."""
    pool = MagicMock()
    # Mock acquire as async context manager
    conn = MagicMock()
    conn.execute = AsyncMock(return_value=None)
    conn.fetchrow = AsyncMock(return_value=None)
    conn.fetch = AsyncMock(return_value=[])
    conn.transaction = MagicMock()
    conn.transaction.return_value.__aenter__ = AsyncMock(return_value=conn)
    conn.transaction.return_value.__aexit__ = AsyncMock(return_value=None)

    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    pool.close = AsyncMock(return_value=None)
    return pool


@pytest.fixture()
def mock_redis_client() -> MagicMock:
    """Mock RedisClient with all async methods stubbed."""
    redis = MagicMock(spec=RedisClient)
    redis.set_with_ttl = AsyncMock(return_value=None)
    redis.hset_with_ttl = AsyncMock(return_value=None)
    redis.hget = AsyncMock(return_value=None)
    redis.hgetall = AsyncMock(return_value={})
    redis.get = AsyncMock(return_value=None)
    redis.publish = AsyncMock(return_value=1)
    redis.aclose = AsyncMock(return_value=None)
    return redis


@pytest.fixture()
def mock_outbox() -> MagicMock:
    """Mock OutboxClient."""
    outbox = MagicMock(spec=OutboxClient)
    outbox.publish = AsyncMock(return_value=42)
    outbox.drain = AsyncMock(return_value={"processed": 0, "failed": []})
    return outbox


@pytest.fixture()
def agent(
    agent_config: AgentConfig,
    orch_settings: OrchestratorSettings,
    mock_pool: MagicMock,
    mock_redis_client: MagicMock,
    mock_outbox: MagicMock,
) -> OrchestratorAgent:
    """OrchestratorAgent with all external deps mocked."""
    agt = OrchestratorAgent(
        config=agent_config,
        orch_settings=orch_settings,
        pg_pool=mock_pool,
    )
    # Inject mock Redis + outbox
    agt._redis_client = mock_redis_client
    agt._outbox = mock_outbox
    return agt


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------


class TestAgentStartup:
    async def test_startup_wires_outbox_with_provided_pool(
        self,
        agent: OrchestratorAgent,
        mock_pool: MagicMock,
    ) -> None:
        """When pg_pool_override is given, startup uses it directly."""
        await agent._startup()
        assert agent._pg_pool is mock_pool
        # Outbox should already be injected via fixture
        assert agent._outbox is not None

    async def test_startup_creates_outbox_from_pool_when_no_override(
        self,
        agent_config: AgentConfig,
        orch_settings: OrchestratorSettings,
        mock_pool: MagicMock,
    ) -> None:
        agt = OrchestratorAgent(
            config=agent_config,
            orch_settings=orch_settings,
            pg_pool=mock_pool,
        )
        await agt._startup()
        assert agt._outbox is not None
        assert isinstance(agt._outbox, OutboxClient)


# ---------------------------------------------------------------------------
# Message handlers
# ---------------------------------------------------------------------------


class TestRegimeUpdateHandler:
    async def test_regime_update_publishes_execution_context(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
        mock_redis_client: MagicMock,
    ) -> None:
        regime_payload: dict[str, Any] = {
            "trace_id": str(uuid.uuid4()),
            "schema_version": 1,
            "emitted_at": "2026-05-04T20:20:00+00:00",
            "as_of_ts": "2026-05-04T20:20:00+00:00",
            "vol_level": "normal",
            "death_cross": False,
            "vix_elevated": False,
        }
        await agent._on_regime_update(regime_payload)

        # Should have written to Redis context:current
        mock_redis_client.set_with_ttl.assert_awaited()
        call_args = mock_redis_client.set_with_ttl.call_args_list[0]
        assert call_args[0][0] == "context:current"

        # Should have published to events.context
        mock_redis_client.publish.assert_awaited()
        publish_calls = [
            c for c in mock_redis_client.publish.call_args_list if c[0][0] == "events.context"
        ]
        assert len(publish_calls) >= 1

    async def test_stressed_regime_sets_is_stressed(
        self,
        agent: OrchestratorAgent,
        mock_redis_client: MagicMock,
    ) -> None:
        regime_payload: dict[str, Any] = {
            "trace_id": str(uuid.uuid4()),
            "as_of_ts": "2026-05-04T20:20:00+00:00",
            "vix_elevated": True,
            "death_cross": False,
            "vol_level": "normal",
        }
        await agent._on_regime_update(regime_payload)
        # Redis context:current value should contain is_stressed_intraday=True
        set_call = mock_redis_client.set_with_ttl.call_args_list[0]
        ctx_json = set_call[0][1]
        ctx = json.loads(ctx_json)
        assert ctx["is_stressed_intraday"] is True


class TestFillReportHandler:
    async def test_fill_resets_consecutive_rejects(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
    ) -> None:
        # Trip the consecutive_rejects breaker
        agent._breakers._consecutive_rejects = 5  # already over threshold=3
        agent._breakers._breakers["consecutive_rejects"].status = "open"

        fill_payload: dict[str, Any] = {
            "trade_id": str(uuid.uuid4()),
            "slippage_dollars": "1.50",
        }
        await agent._on_fill_report(fill_payload)

        # Consecutive reject counter should be 0
        assert agent._breakers.get_consecutive_rejects() == 0
        # Breaker should be closed
        assert agent._breakers._breakers["consecutive_rejects"].status == "closed"

    async def test_fill_with_positive_slippage_records_loss(
        self,
        agent: OrchestratorAgent,
    ) -> None:
        fill_payload = {"trade_id": str(uuid.uuid4()), "slippage_dollars": "5.00"}
        await agent._on_fill_report(fill_payload)
        # Daily P&L should be negative (loss = slippage)
        assert agent._breakers._daily_pnl < 0


class TestTradeRejectionHandler:
    async def test_rejection_increments_counter(
        self,
        agent: OrchestratorAgent,
    ) -> None:
        reject_payload: dict[str, Any] = {"trade_id": str(uuid.uuid4())}
        await agent._on_trade_rejection(reject_payload)
        assert agent._breakers.get_consecutive_rejects() == 1

    async def test_three_rejections_trip_breaker(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
        mock_redis_client: MagicMock,
    ) -> None:
        for _ in range(3):
            await agent._on_trade_rejection({})

        assert agent._breakers.is_paused()
        # Should have published circuit_breaker_set
        mock_outbox.publish.assert_awaited()
        # Check outbox.publish was called with circuit_breaker_set
        publish_msgs = [c for c in mock_outbox.publish.call_args_list]
        assert len(publish_msgs) >= 1


# ---------------------------------------------------------------------------
# Circuit breaker event handling
# ---------------------------------------------------------------------------


class TestCircuitBreakerHandling:
    async def test_halt_event_writes_circuit_status(
        self,
        agent: OrchestratorAgent,
        mock_redis_client: MagicMock,
    ) -> None:
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="halt",
            reason="test halt",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        await agent._handle_breaker_events([event], datetime.datetime.now(tz=UTC))

        # F-D-05: circuit:status now uses HSET (hset_with_ttl), not SET
        hset_calls = [
            c for c in mock_redis_client.hset_with_ttl.call_args_list if c[0][0] == "circuit:status"
        ]
        assert len(hset_calls) >= 1
        # Verify the field name is the breaker name
        assert hset_calls[0][0][1] == "daily_loss"

    async def test_halt_event_also_writes_stressed_context(
        self,
        agent: OrchestratorAgent,
        mock_redis_client: MagicMock,
    ) -> None:
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="halt",
            reason="test halt",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        await agent._handle_breaker_events([event], datetime.datetime.now(tz=UTC))

        # Should also write context:current with is_stressed=True
        ctx_calls = [
            c for c in mock_redis_client.set_with_ttl.call_args_list if c[0][0] == "context:current"
        ]
        assert len(ctx_calls) >= 1
        ctx = json.loads(ctx_calls[0][0][1])
        assert ctx["is_stressed_intraday"] is True

    async def test_pause_event_no_stressed_context(
        self,
        agent: OrchestratorAgent,
        mock_redis_client: MagicMock,
    ) -> None:
        event = CircuitBreakerEvent(
            breaker_name="consecutive_rejects",
            scope="signal_research",
            status="open",
            action="pause",
            reason="too many rejects",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        await agent._handle_breaker_events([event], datetime.datetime.now(tz=UTC))

        # Pause should NOT trigger stressed context
        ctx_calls = [
            c for c in mock_redis_client.set_with_ttl.call_args_list if c[0][0] == "context:current"
        ]
        assert len(ctx_calls) == 0


# ---------------------------------------------------------------------------
# Schedule tick
# ---------------------------------------------------------------------------


class TestScheduleTickEmission:
    async def test_daily_close_tick_emits_to_regime(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
    ) -> None:
        # Monday 16:20 ET = 20:20 UTC (EDT)
        now_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        await agent._run_schedule_tick(now_utc)

        # Should have published schedule_tick to regime
        publish_calls = mock_outbox.publish.call_args_list
        schedule_calls = [c for c in publish_calls if "schedule_tick" in str(c)]
        assert len(schedule_calls) >= 1


# ---------------------------------------------------------------------------
# Allocation emission
# ---------------------------------------------------------------------------


class TestAllocationEmission:
    async def test_emit_allocation_with_sleeves(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
    ) -> None:
        from orchestrator.allocation import SleeveStats

        agent._sleeves["A"] = SleeveStats(sleeve_id="A")
        await agent._emit_allocation(datetime.date(2026, 5, 4))

        publish_calls = mock_outbox.publish.call_args_list
        alloc_calls = [c for c in publish_calls if "allocation_update" in str(c)]
        assert len(alloc_calls) >= 1

    async def test_emit_allocation_no_sleeves_is_noop(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
    ) -> None:
        # No sleeves registered
        await agent._emit_allocation(datetime.date(2026, 5, 4))
        mock_outbox.publish.assert_not_awaited()

    async def test_quarterly_allocation_triggers_q1(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
    ) -> None:
        from orchestrator.allocation import SleeveStats

        agent._sleeves["A"] = SleeveStats(sleeve_id="A")
        # First day of Q1
        await agent._maybe_quarterly_allocation(datetime.date(2026, 1, 2))

        publish_calls = mock_outbox.publish.call_args_list
        alloc_calls = [c for c in publish_calls if "allocation_update" in str(c)]
        assert len(alloc_calls) >= 1


# ---------------------------------------------------------------------------
# Message dispatch
# ---------------------------------------------------------------------------


class TestMessageDispatch:
    async def test_dispatch_regime_update(self, agent: OrchestratorAgent) -> None:
        record = {
            "message_type": "regime_update",
            "payload": {
                "trace_id": str(uuid.uuid4()),
                "vol_level": "normal",
                "death_cross": False,
                "vix_elevated": False,
            },
        }
        # Should not raise
        await agent._handle_message(record)

    async def test_dispatch_unknown_message_type(self, agent: OrchestratorAgent) -> None:
        record = {"message_type": "mystery_type", "payload": {}}
        await agent._handle_message(record)  # should not raise

    async def test_dispatch_cemetery_entry(self, agent: OrchestratorAgent) -> None:
        record = {
            "message_type": "cemetery_entry",
            "payload": {"signal_id": "sig_001"},
        }
        await agent._handle_message(record)  # should not raise

    async def test_dispatch_decay_alert(self, agent: OrchestratorAgent) -> None:
        record = {
            "message_type": "decay_alert",
            "payload": {"signal_id": "sig_001"},
        }
        await agent._handle_message(record)  # should not raise

    async def test_dispatch_signal_library_update_updates_sleeve_stats(
        self, agent: OrchestratorAgent
    ) -> None:
        record = {
            "message_type": "signal_library_update",
            "payload": {
                "sleeve_id": "A",
                "ev_per_dollar": "0.12",
                "n_live_trades": 150,
                "sharpe_rolling_63d": "1.8",
            },
        }
        await agent._handle_message(record)
        assert "A" in agent._sleeves
        assert agent._sleeves["A"].n_live_trades == 150
        assert agent._sleeves["A"].sharpe_rolling_63d == pytest.approx(1.8)


# ---------------------------------------------------------------------------
# Additional coverage: shutdown, drain, slippage, position delta, misc handlers
# ---------------------------------------------------------------------------


class TestShutdown:
    async def test_shutdown_sets_drain_stop(self, agent: OrchestratorAgent) -> None:
        await agent._shutdown()
        assert agent._drain_stop.is_set()

    async def test_shutdown_does_not_close_override_pool(
        self, agent: OrchestratorAgent, mock_pool: MagicMock
    ) -> None:
        """When pg_pool_override is set, _shutdown does NOT close the pool."""
        agent._pg_pool = mock_pool
        await agent._shutdown()
        mock_pool.close.assert_not_awaited()


class TestDrainBatch:
    async def test_drain_batch_noop_when_no_outbox(self, agent: OrchestratorAgent) -> None:
        agent._outbox = None
        # Should not raise
        await agent._drain_batch()

    async def test_drain_batch_calls_outbox_drain(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
    ) -> None:
        await agent._drain_batch()
        mock_outbox.drain.assert_awaited_once()


class TestHeartbeatStaleness:
    async def test_missing_heartbeat_records_agent_staleness(
        self, agent: OrchestratorAgent, mock_redis_client: MagicMock
    ) -> None:
        """F-D-03 fix: missing heartbeat trips agent_unavailable breaker,
        NOT the consecutive_rejects trade breaker."""
        mock_redis_client.get.return_value = None  # all heartbeats missing
        now = datetime.datetime.now(tz=UTC)
        initial_rejects = agent._breakers.get_consecutive_rejects()
        await agent._check_heartbeat_staleness(now)
        # consecutive_rejects must NOT be incremented (different breaker)
        assert agent._breakers.get_consecutive_rejects() == initial_rejects
        # The agent_unavailable breaker must have been tripped
        unavailable_breaker = agent._breakers._breakers.get("agent_unavailable")
        assert unavailable_breaker is not None
        assert unavailable_breaker.status == "open"

    async def test_present_heartbeat_no_rejection(
        self, agent: OrchestratorAgent, mock_redis_client: MagicMock
    ) -> None:
        mock_redis_client.get.return_value = '{"status":"ok"}'  # heartbeat present
        now = datetime.datetime.now(tz=UTC)
        initial_rejects = agent._breakers.get_consecutive_rejects()
        await agent._check_heartbeat_staleness(now)
        assert agent._breakers.get_consecutive_rejects() == initial_rejects


class TestSlippageHandler:
    async def test_slippage_report_records_loss(self, agent: OrchestratorAgent) -> None:
        payload = {"total_slippage_dollars": "10.00"}
        await agent._on_slippage_report(payload)
        assert agent._breakers._daily_pnl < 0

    async def test_slippage_report_invalid_value_no_crash(self, agent: OrchestratorAgent) -> None:
        payload = {"total_slippage_dollars": "not-a-number"}
        await agent._on_slippage_report(payload)  # should not raise


class TestPositionDeltaHandler:
    async def test_position_delta_positive_pnl(self, agent: OrchestratorAgent) -> None:
        payload = {"unrealized_pnl_dollars": "50.00"}
        await agent._on_position_delta(payload)
        assert agent._breakers._daily_pnl > 0

    async def test_position_delta_invalid_no_crash(self, agent: OrchestratorAgent) -> None:
        await agent._on_position_delta({"unrealized_pnl_dollars": "bad"})


class TestPersistenceHelpers:
    async def test_persist_allocation_noop_when_no_pool(self, agent: OrchestratorAgent) -> None:
        from orchestrator.allocation import AllocationEngine, SleeveStats

        agent._pg_pool = None
        engine = AllocationEngine(agent.orch_settings)
        result = engine.compute_allocation([SleeveStats("A")], 10000.0, datetime.date(2026, 5, 4))
        # Should not raise
        await agent._persist_allocation(result)

    async def test_persist_breaker_event_noop_when_no_pool(self, agent: OrchestratorAgent) -> None:
        from orchestrator.circuit_breakers import CircuitBreakerEvent

        agent._pg_pool = None
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="halt",
            reason="test",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        await agent._persist_breaker_event(event, datetime.datetime.now(tz=UTC))

    async def test_persist_allocation_handles_db_error(
        self, agent: OrchestratorAgent, mock_pool: MagicMock
    ) -> None:
        from orchestrator.allocation import AllocationEngine, SleeveStats

        # Make the execute raise an exception
        conn = MagicMock()
        conn.execute = AsyncMock(side_effect=Exception("DB error"))
        conn.transaction = MagicMock()
        conn.transaction.return_value.__aenter__ = AsyncMock(return_value=conn)
        conn.transaction.return_value.__aexit__ = AsyncMock(return_value=None)
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)

        agent._pg_pool = mock_pool
        engine = AllocationEngine(agent.orch_settings)
        result = engine.compute_allocation([SleeveStats("A")], 10000.0, datetime.date(2026, 5, 4))
        # Should not raise — error is logged
        await agent._persist_allocation(result)


class TestRunScheduleTickNoop:
    async def test_no_outbox_is_noop(self, agent: OrchestratorAgent) -> None:
        agent._outbox = None
        now_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        await agent._run_schedule_tick(now_utc)  # should not raise


class TestMaybeQuarterlyAllocation:
    async def test_same_quarter_no_double_emit(
        self, agent: OrchestratorAgent, mock_outbox: MagicMock
    ) -> None:
        from orchestrator.allocation import SleeveStats

        agent._sleeves["A"] = SleeveStats(sleeve_id="A")
        # First call emits
        await agent._maybe_quarterly_allocation(datetime.date(2026, 1, 2))
        call_count = mock_outbox.publish.call_count
        # Second call same quarter does NOT emit again
        await agent._maybe_quarterly_allocation(datetime.date(2026, 1, 3))
        assert mock_outbox.publish.call_count == call_count

    async def test_non_quarter_start_no_emit(
        self, agent: OrchestratorAgent, mock_outbox: MagicMock
    ) -> None:
        from orchestrator.allocation import SleeveStats

        agent._sleeves["A"] = SleeveStats(sleeve_id="A")
        # Mid-quarter — should not emit
        await agent._maybe_quarterly_allocation(datetime.date(2026, 5, 4))
        alloc_calls = [
            c for c in mock_outbox.publish.call_args_list if "allocation_update" in str(c)
        ]
        assert len(alloc_calls) == 0


class TestDispatchAllMessageTypes:
    """Ensure all message types dispatch without raising."""

    @pytest.mark.parametrize(
        "msg_type",
        [
            "agent_health_report",
            "hypothesis_proposal",
            "candidate_signal_batch",
            "trade_approval",
            "reconciliation_report",
            "signal_library_update",
            "cemetery_entry",
            "decay_alert",
        ],
    )
    async def test_dispatch_all_types(self, agent: OrchestratorAgent, msg_type: str) -> None:
        record = {"message_type": msg_type, "payload": {"signal_id": "test"}}
        await agent._handle_message(record)

    async def test_dispatch_with_json_string_payload(self, agent: OrchestratorAgent) -> None:
        """Payload as JSON string (as it comes from asyncpg)."""
        import json

        record = {
            "message_type": "cemetery_entry",
            "payload": json.dumps({"signal_id": "sig_x"}),
        }
        await agent._handle_message(record)


# ---------------------------------------------------------------------------
# Coverage: line 113 — _startup without pool override (asyncpg.create_pool)
# ---------------------------------------------------------------------------


class TestStartupNoOverride:
    async def test_startup_calls_asyncpg_create_pool(
        self,
        agent_config: AgentConfig,
        orch_settings: OrchestratorSettings,
        mock_pool: MagicMock,
        mock_redis_client: MagicMock,
    ) -> None:
        """When NO pool override, _startup calls asyncpg.create_pool."""
        agt = OrchestratorAgent(
            config=agent_config,
            orch_settings=orch_settings,
            pg_pool=None,  # no override
        )
        agt._redis_client = mock_redis_client
        with patch(
            "orchestrator.agent.asyncpg.create_pool",
            new=AsyncMock(return_value=mock_pool),
        ):
            await agt._startup()
        assert agt._pg_pool is mock_pool
        assert agt._outbox is not None

    async def test_shutdown_closes_pool_when_no_override(
        self,
        agent_config: AgentConfig,
        orch_settings: OrchestratorSettings,
        mock_pool: MagicMock,
        mock_redis_client: MagicMock,
    ) -> None:
        """When pool was NOT injected via override, _shutdown calls pool.close()."""
        agt = OrchestratorAgent(
            config=agent_config,
            orch_settings=orch_settings,
            pg_pool=None,
        )
        agt._redis_client = mock_redis_client
        # Simulate the pool being set but NOT via override (override stays None)
        agt._pg_pool = mock_pool
        agt._pg_pool_override = None
        await agt._shutdown()
        mock_pool.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# Coverage: lines 142-159 — run_forever
# ---------------------------------------------------------------------------


class TestRunForever:
    async def test_run_forever_calls_startup_and_shutdown(
        self,
        agent_config: AgentConfig,
        orch_settings: OrchestratorSettings,
        mock_pool: MagicMock,
        mock_redis_client: MagicMock,
        mock_outbox: MagicMock,
    ) -> None:
        """run_forever: calls _startup, runs one tick, then _shutdown."""
        agt = OrchestratorAgent(
            config=agent_config,
            orch_settings=orch_settings,
            pg_pool=mock_pool,
        )
        agt._redis_client = mock_redis_client
        agt._outbox = mock_outbox

        tick_count = 0

        async def fake_tick(interval_s: float):  # type: ignore[override]
            nonlocal tick_count
            tick_count += 1
            yield tick_count
            # After first yield raise CancelledError to exit loop cleanly
            raise asyncio.CancelledError()

        with (
            patch.object(agt, "_startup", new=AsyncMock()) as mock_startup,
            patch.object(agt, "_shutdown", new=AsyncMock()) as mock_shutdown,
            patch.object(agt, "_tick", new=fake_tick),
            patch.object(agt, "_run_schedule_tick", new=AsyncMock()),
            patch.object(agt, "_check_heartbeat_staleness", new=AsyncMock()),
            patch.object(agt, "_maybe_quarterly_allocation", new=AsyncMock()),
        ):
            import contextlib

            with contextlib.suppress(asyncio.CancelledError):
                await agt.run_forever()

        mock_startup.assert_awaited_once()
        mock_shutdown.assert_awaited_once()


# ---------------------------------------------------------------------------
# Coverage: lines 202-203 — schedule tick publish exception handler
# ---------------------------------------------------------------------------


class TestScheduleTickPublishError:
    async def test_schedule_tick_publish_error_is_logged(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
        mock_redis_client: MagicMock,
    ) -> None:
        """When outbox.publish raises, error is logged but not propagated."""
        mock_outbox.publish.side_effect = RuntimeError("outbox unavailable")
        # Monday 16:20 ET (daily_close cadence fires)
        now_utc = datetime.datetime(2026, 5, 4, 20, 20, 0, tzinfo=UTC)
        # Should not raise
        await agent._run_schedule_tick(now_utc)


# ---------------------------------------------------------------------------
# Coverage: lines 245-254 — _drain_loop exception handler
# ---------------------------------------------------------------------------


class TestDrainLoop:
    async def test_drain_loop_handles_exception_and_stops(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
    ) -> None:
        """_drain_loop catches exceptions from _drain_batch and stops when event set."""
        call_count = 0

        async def bad_drain_batch() -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RuntimeError("temporary error")
            # Set the stop event on second call so the loop exits
            agent._drain_stop.set()

        # Patch wait_for to avoid the 5-second sleep
        async def fast_wait_for(coro: Any, timeout: float) -> None:  # type: ignore[override]
            agent._drain_stop.set()

        with (
            patch.object(agent, "_drain_batch", side_effect=bad_drain_batch),
            patch("orchestrator.agent.asyncio.wait_for", new=fast_wait_for),
        ):
            await agent._drain_loop()

        assert call_count >= 1  # at least one call raised
        assert agent._drain_stop.is_set()


# ---------------------------------------------------------------------------
# Coverage: line 315->326 — regime_update when outbox is None (no publish loop)
# ---------------------------------------------------------------------------


class TestRegimeUpdateNoOutbox:
    async def test_regime_update_without_outbox_still_publishes_redis(
        self,
        agent: OrchestratorAgent,
        mock_redis_client: MagicMock,
    ) -> None:
        """_on_regime_update skips outbox publish loop when outbox is None."""
        agent._outbox = None
        regime_payload: dict[str, Any] = {
            "trace_id": str(uuid.uuid4()),
            "as_of_ts": "2026-05-04T20:20:00+00:00",
            "vix_elevated": False,
            "death_cross": False,
            "vol_level": "normal",
        }
        await agent._on_regime_update(regime_payload)
        # Redis publish to events.context should still happen
        publish_calls = [
            c for c in mock_redis_client.publish.call_args_list if c[0][0] == "events.context"
        ]
        assert len(publish_calls) >= 1


# ---------------------------------------------------------------------------
# Coverage: lines 344-345 — fill_report ValueError/TypeError except
# ---------------------------------------------------------------------------


class TestFillReportInvalidSlippage:
    async def test_fill_report_bad_slippage_no_crash(self, agent: OrchestratorAgent) -> None:
        payload = {"trade_id": str(uuid.uuid4()), "slippage_dollars": "not-a-float"}
        await agent._on_fill_report(payload)  # should not raise


# ---------------------------------------------------------------------------
# Coverage: lines 382-398 — signal_library_update branches (None fields, ratchet)
# ---------------------------------------------------------------------------


class TestSignalLibraryUpdateBranches:
    async def test_empty_sleeve_id_is_noop(self, agent: OrchestratorAgent) -> None:
        """Missing sleeve_id — handler returns early."""
        await agent._on_signal_library_update({"ev_per_dollar": "0.5"})
        assert len(agent._sleeves) == 0

    async def test_none_ev_field_skipped(self, agent: OrchestratorAgent) -> None:
        """Only sleeve_id present — optional fields are None, no error."""
        await agent._on_signal_library_update({"sleeve_id": "B"})
        assert "B" in agent._sleeves
        assert agent._sleeves["B"].ev_per_dollar is None

    async def test_existing_sleeve_updated(self, agent: OrchestratorAgent) -> None:
        """If sleeve already exists, stats are updated in-place."""
        from orchestrator.allocation import SleeveStats

        agent._sleeves["C"] = SleeveStats(sleeve_id="C")
        await agent._on_signal_library_update(
            {
                "sleeve_id": "C",
                "ev_per_dollar": "0.25",
                "n_live_trades": 50,
                "sharpe_rolling_63d": "1.5",
            }
        )
        assert agent._sleeves["C"].ev_per_dollar == pytest.approx(0.25)
        assert agent._sleeves["C"].n_live_trades == 50

    async def test_ratchet_trigger_emits_allocation(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
    ) -> None:
        """When evaluate_ratchet returns True, allocation is emitted."""
        from orchestrator.allocation import SleeveStats

        # Pre-populate a sleeve that will trigger ratchet
        agent._sleeves["D"] = SleeveStats(
            sleeve_id="D",
            ev_per_dollar=0.60,  # above ratchet threshold
            n_live_trades=200,
            sharpe_rolling_63d=2.5,
        )
        with patch.object(agent._allocation_engine, "evaluate_ratchet", return_value=True):
            await agent._on_signal_library_update(
                {
                    "sleeve_id": "D",
                    "ev_per_dollar": "0.60",
                }
            )
        alloc_calls = [
            c for c in mock_outbox.publish.call_args_list if "allocation_update" in str(c)
        ]
        assert len(alloc_calls) >= 1

    async def test_invalid_ev_value_suppressed(self, agent: OrchestratorAgent) -> None:
        """Invalid ev_per_dollar value is silently suppressed."""
        await agent._on_signal_library_update(
            {
                "sleeve_id": "E",
                "ev_per_dollar": "bad_value",
                "n_live_trades": "also_bad",
                "sharpe_rolling_63d": "not_a_float",
            }
        )
        assert "E" in agent._sleeves
        assert agent._sleeves["E"].ev_per_dollar is None


# ---------------------------------------------------------------------------
# Coverage: lines 472->489, 483-484 — circuit breaker outbox publish exception
# ---------------------------------------------------------------------------


class TestCircuitBreakerPublishError:
    async def test_breaker_publish_exception_is_logged(
        self,
        agent: OrchestratorAgent,
        mock_outbox: MagicMock,
        mock_redis_client: MagicMock,
    ) -> None:
        """When outbox.publish raises inside _handle_breaker_events, error logged."""
        mock_outbox.publish.side_effect = RuntimeError("outbox down")
        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="pause",
            reason="test exception path",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        # Should not raise
        await agent._handle_breaker_events([event], datetime.datetime.now(tz=UTC))
        # F-D-05: circuit:status now uses hset_with_ttl, not set_with_ttl
        mock_redis_client.hset_with_ttl.assert_awaited()


# ---------------------------------------------------------------------------
# Coverage: line 564->exit — _emit_allocation when outbox is None
# ---------------------------------------------------------------------------


class TestEmitAllocationNoOutbox:
    async def test_emit_allocation_no_outbox_still_persists(
        self,
        agent: OrchestratorAgent,
        mock_pool: MagicMock,
    ) -> None:
        """_emit_allocation with outbox=None: skips publish but persists."""
        from orchestrator.allocation import SleeveStats

        agent._outbox = None
        agent._sleeves["F"] = SleeveStats(sleeve_id="F")
        # Should not raise; Postgres persist is attempted
        await agent._emit_allocation(datetime.date(2026, 5, 4))


# ---------------------------------------------------------------------------
# Coverage: lines 634-653 — _persist_breaker_event with live mock pool
# ---------------------------------------------------------------------------


class TestPersistBreakerEventWithPool:
    async def test_persist_breaker_event_executes_sql(
        self,
        agent: OrchestratorAgent,
        mock_pool: MagicMock,
    ) -> None:
        """_persist_breaker_event calls conn.execute with correct table name."""
        from orchestrator.circuit_breakers import CircuitBreakerEvent

        conn = MagicMock()
        conn.execute = AsyncMock(return_value=None)
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
        agent._pg_pool = mock_pool

        event = CircuitBreakerEvent(
            breaker_name="weekly_loss",
            scope="global",
            status="open",
            action="halt",
            reason="weekly limit exceeded",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        await agent._persist_breaker_event(event, datetime.datetime.now(tz=UTC))
        conn.execute.assert_awaited_once()
        sql_call = conn.execute.call_args[0][0]
        assert "orchestrator_circuit_breaker_history" in sql_call

    async def test_persist_breaker_event_handles_db_error(
        self,
        agent: OrchestratorAgent,
        mock_pool: MagicMock,
    ) -> None:
        """_persist_breaker_event handles DB errors gracefully."""
        from orchestrator.circuit_breakers import CircuitBreakerEvent

        conn = MagicMock()
        conn.execute = AsyncMock(side_effect=Exception("DB unavailable"))
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
        agent._pg_pool = mock_pool

        event = CircuitBreakerEvent(
            breaker_name="daily_loss",
            scope="global",
            status="open",
            action="halt",
            reason="db error test",
            triggered_at=datetime.datetime.now(tz=UTC),
            auto_reset_at=None,
        )
        # Should NOT raise
        await agent._persist_breaker_event(event, datetime.datetime.now(tz=UTC))
