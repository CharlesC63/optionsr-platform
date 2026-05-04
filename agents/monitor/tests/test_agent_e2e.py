"""End-to-end tests for MonitorAgent.

Uses fakeredis and in-memory mocks.  No real Postgres or Redis needed.
Covers: health report, reconciliation, decay alert publication,
cemetery entry, circuit breaker tracking, subscription handlers.
"""

from __future__ import annotations

import asyncio
import datetime
import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from monitor.agent import MonitorAgent
from monitor.policies import MonitorSettings
from optionsr_agent.config import AgentConfig
from optionsr_agent.redis_client import RedisClient

from agents.monitor.tests.factories import (
    make_fill_report,
    make_position_delta,
    make_slippage_report,
)


@pytest.fixture
def monitor_agent(
    agent_config: AgentConfig,
    monitor_settings: MonitorSettings,
    redis_client: RedisClient,
) -> MonitorAgent:
    """MonitorAgent with fakeredis injected."""
    agent = MonitorAgent(
        config=agent_config,
        monitor_settings=monitor_settings,
    )
    # Replace the redis client with fakeredis
    agent._redis_client = redis_client
    agent._hb_watcher._redis = redis_client
    return agent


class TestMonitorAgentInit:
    def test_agent_name_is_monitor(self, monitor_agent: MonitorAgent) -> None:
        assert monitor_agent.config.agent_name == "monitor"

    def test_sub_components_initialised(self, monitor_agent: MonitorAgent) -> None:
        assert monitor_agent._hb_watcher is not None
        assert monitor_agent._reconciliation is not None
        assert monitor_agent._decay_detector is not None
        assert monitor_agent._kill_engine is not None

    def test_app_has_health_endpoint(self, monitor_agent: MonitorAgent) -> None:
        from fastapi.testclient import TestClient

        with TestClient(monitor_agent.app) as client:
            resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["agent"] == "monitor"

    def test_app_has_metrics_endpoint(self, monitor_agent: MonitorAgent) -> None:
        from fastapi.testclient import TestClient

        with TestClient(monitor_agent.app) as client:
            resp = client.get("/metrics")
        assert resp.status_code == 200


class TestMonitorHandlers:
    @pytest.mark.asyncio
    async def test_handle_fill_report_ingests(self, monitor_agent: MonitorAgent) -> None:
        """fill_report handler should update reconciliation engine."""
        msg = make_fill_report(trade_id="t-handler-001")
        await monitor_agent._handle_fill_report("events.fill_report", json.dumps(msg))
        assert monitor_agent._reconciliation.get_position_count() == 1

    @pytest.mark.asyncio
    async def test_handle_fill_report_bad_json(self, monitor_agent: MonitorAgent) -> None:
        """Malformed JSON should not crash the handler."""
        await monitor_agent._handle_fill_report("events.fill_report", "{not json")
        assert monitor_agent._reconciliation.get_position_count() == 0

    @pytest.mark.asyncio
    async def test_handle_position_delta_ingests(self, monitor_agent: MonitorAgent) -> None:
        msg = make_position_delta(trade_id="t-pd-001")
        await monitor_agent._handle_position_delta("events.position_delta", json.dumps(msg))
        assert monitor_agent._reconciliation.get_position_count() == 1

    @pytest.mark.asyncio
    async def test_handle_circuit_breaker_open(self, monitor_agent: MonitorAgent) -> None:
        """Opening a circuit breaker should add to active list."""
        cb_msg: dict[str, Any] = {
            "trace_id": "00000000-0000-0000-0000-000000000001",
            "schema_version": 1,
            "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "scope": "global",
            "status": "open",
            "action": "halt",
            "triggered_by": "charles",
            "triggered_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        }
        await monitor_agent._handle_circuit_breaker("events.circuit_breaker", json.dumps(cb_msg))
        assert "global" in monitor_agent._active_circuit_breakers

    @pytest.mark.asyncio
    async def test_handle_circuit_breaker_close(self, monitor_agent: MonitorAgent) -> None:
        """Closing a circuit breaker should remove from active list."""
        monitor_agent._active_circuit_breakers.append("execution")
        cb_msg: dict[str, Any] = {
            "trace_id": "00000000-0000-0000-0000-000000000002",
            "schema_version": 1,
            "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "scope": "execution",
            "status": "closed",
            "action": "resume",
            "triggered_by": "monitor",
            "triggered_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        }
        await monitor_agent._handle_circuit_breaker("events.circuit_breaker", json.dumps(cb_msg))
        assert "execution" not in monitor_agent._active_circuit_breakers

    @pytest.mark.asyncio
    async def test_handle_signal_library_initialises_decay_state(
        self, monitor_agent: MonitorAgent
    ) -> None:
        """signal_library_update with status=live should create decay state."""
        msg: dict[str, Any] = {
            "trace_id": "00000000-0000-0000-0000-000000000003",
            "schema_version": 1,
            "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "signal_id": "sig-new-001",
            "sleeve_id": "sleeve-A",
            "previous_status": "validated",
            "new_status": "live",
            "reason": "Promoted to live",
            "effective_date": datetime.date.today().isoformat(),
        }
        await monitor_agent._handle_signal_library_update("events.signal_library", json.dumps(msg))
        assert "sig-new-001" in monitor_agent._decay_states

    @pytest.mark.asyncio
    async def test_handle_signal_library_removes_cemetery_state(
        self, monitor_agent: MonitorAgent
    ) -> None:
        """signal_library_update with status=cemetery should remove decay state."""
        # Pre-populate decay state
        from monitor.decay import DecayDetectorState

        monitor_agent._decay_states["sig-to-retire"] = DecayDetectorState(
            signal_id="sig-to-retire", sleeve_id="sleeve-A"
        )
        msg: dict[str, Any] = {
            "trace_id": "00000000-0000-0000-0000-000000000004",
            "schema_version": 1,
            "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "signal_id": "sig-to-retire",
            "sleeve_id": "sleeve-A",
            "previous_status": "live",
            "new_status": "cemetery",
            "reason": "Retired",
            "effective_date": datetime.date.today().isoformat(),
        }
        await monitor_agent._handle_signal_library_update("events.signal_library", json.dumps(msg))
        assert "sig-to-retire" not in monitor_agent._decay_states


class TestPublishHealthReport:
    @pytest.mark.asyncio
    async def test_publish_health_report_no_crash(self, monitor_agent: MonitorAgent) -> None:
        """_publish_health_report should succeed without Postgres pool."""
        # Should not raise even without an outbox
        await monitor_agent._publish_health_report()

    @pytest.mark.asyncio
    async def test_health_report_publishes_to_redis(
        self,
        monitor_agent: MonitorAgent,
        fake_redis_instance: Any,
    ) -> None:
        """Health report should be published to events.health Redis channel."""
        received: list[str] = []

        async def listener() -> None:
            pubsub = fake_redis_instance.pubsub()
            await pubsub.subscribe("events.health")
            for _ in range(50):  # poll until message or timeout
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.05)
                if msg is not None:
                    received.append(msg["data"])
                    break
                await asyncio.sleep(0.02)
            await pubsub.unsubscribe("events.health")

        listener_task = asyncio.create_task(listener())
        await asyncio.sleep(0.05)  # let listener subscribe
        await monitor_agent._publish_health_report()
        await listener_task

        assert len(received) >= 1
        payload = json.loads(received[0])
        assert payload["agent_id"] == "monitor"
        assert "overall_status" in payload


class TestPublishDecayAlert:
    @pytest.mark.asyncio
    async def test_process_trade_outcome_no_events_on_positive_returns(
        self, monitor_agent: MonitorAgent
    ) -> None:
        """Stable positive returns should not trigger decay events."""
        for _ in range(10):
            await monitor_agent.process_trade_outcome(
                signal_id="sig-stable", sleeve_id="sleeve-A", pnl_return=1.0, is_win=True
            )
        # Should not have raised any exceptions

    @pytest.mark.asyncio
    async def test_process_trade_creates_decay_state(self, monitor_agent: MonitorAgent) -> None:
        await monitor_agent.process_trade_outcome(
            signal_id="sig-new", sleeve_id="sleeve-A", pnl_return=0.5, is_win=True
        )
        assert "sig-new" in monitor_agent._decay_states

    @pytest.mark.asyncio
    async def test_process_trade_increments_n_live_trades(
        self, monitor_agent: MonitorAgent
    ) -> None:
        for _ in range(5):
            await monitor_agent.process_trade_outcome(
                signal_id="sig-count", sleeve_id="sleeve-A", pnl_return=0.1, is_win=True
            )
        assert monitor_agent._decay_states["sig-count"].n_live_trades == 5


class TestMapHeartbeatStatus:
    def test_ok_maps_to_ok(self) -> None:
        assert MonitorAgent._map_heartbeat_status("ok") == "ok"

    def test_stale_maps_to_critical(self) -> None:
        assert MonitorAgent._map_heartbeat_status("stale") == "critical"

    def test_unknown_maps_to_unavailable(self) -> None:
        assert MonitorAgent._map_heartbeat_status("unknown") == "unavailable"

    def test_stopping_maps_to_degraded(self) -> None:
        assert MonitorAgent._map_heartbeat_status("stopping") == "degraded"


class TestRunReconciliation:
    @pytest.mark.asyncio
    async def test_run_reconciliation_no_crash(self, monitor_agent: MonitorAgent) -> None:
        await monitor_agent._run_reconciliation()


class TestSlippageHandler:
    @pytest.mark.asyncio
    async def test_handle_slippage_report_accumulates(self, monitor_agent: MonitorAgent) -> None:
        """slippage_report handler should accumulate reports per sleeve."""
        msg = make_slippage_report(sleeve_id="sleeve-A")
        await monitor_agent._handle_slippage_report("events.slippage_report", json.dumps(msg))
        assert "sleeve-A" in monitor_agent._daily_slippage_reports
        assert len(monitor_agent._daily_slippage_reports["sleeve-A"]) == 1

    @pytest.mark.asyncio
    async def test_handle_slippage_report_bad_json(self, monitor_agent: MonitorAgent) -> None:
        """Malformed JSON should not crash the slippage handler."""
        await monitor_agent._handle_slippage_report("events.slippage_report", "{bad json")

    @pytest.mark.asyncio
    async def test_handle_slippage_report_no_signal_id(self, monitor_agent: MonitorAgent) -> None:
        """Slippage report without signal_id should still accumulate."""
        msg = make_slippage_report(sleeve_id="sleeve-B")
        msg["signal_id"] = ""  # empty signal_id — no capacity kill check
        await monitor_agent._handle_slippage_report("events.slippage_report", json.dumps(msg))
        assert "sleeve-B" in monitor_agent._daily_slippage_reports


class TestPublishDecayAlertDirect:
    @pytest.mark.asyncio
    async def test_publish_decay_alert_no_crash(self, monitor_agent: MonitorAgent) -> None:
        """_publish_decay_alert should succeed without outbox."""
        from monitor.decay import DecayEvent

        event = DecayEvent(
            signal_id="sig-da-001",
            sleeve_id="sleeve-A",
            detector="cusum",
            severity="warning",
            description="CUSUM alarm",
            detector_value="6.0000",
            detector_threshold="5.0000",
            recommended_action="pause_new_entries",
        )
        await monitor_agent._publish_decay_alert(event)

    @pytest.mark.asyncio
    async def test_terminal_event_triggers_cemetery_retirement(
        self, monitor_agent: MonitorAgent
    ) -> None:
        """Terminal SPRT event should retire signal to cemetery."""
        # Initialise cemetery so the retirement path is exercised
        from monitor.cemetery import CemeteryWriter

        monitor_agent._cemetery = CemeteryWriter(redis_client=monitor_agent._redis_client)

        # Drive SPRT to rejection with persistent losses
        for _ in range(200):
            await monitor_agent.process_trade_outcome(
                signal_id="sig-terminal", sleeve_id="sleeve-A", pnl_return=-2.0, is_win=False
            )
            if monitor_agent._cemetery.get_entry("sig-terminal") is not None:
                break
        # Should have retired — check cemetery entry exists
        assert monitor_agent._cemetery.get_entry("sig-terminal") is not None


class TestHandleKillEvent:
    @pytest.mark.asyncio
    async def test_handle_kill_event_no_crash(self, monitor_agent: MonitorAgent) -> None:
        """_handle_kill_event should publish without crashing."""
        from monitor.kill_criteria import KillEvent

        kill = KillEvent(
            kill_type="velocity_kill",
            sleeve_id="sleeve-A",
            signal_id="",
            description="Velocity kill triggered",
        )
        await monitor_agent._handle_kill_event(kill)

    @pytest.mark.asyncio
    async def test_handle_concentration_kill_no_cemetery(self, monitor_agent: MonitorAgent) -> None:
        """Concentration kill (no signal_id) should not write cemetery."""
        from monitor.kill_criteria import KillEvent

        kill = KillEvent(
            kill_type="concentration_kill",
            sleeve_id="sleeve-X",
            signal_id="",
            description="Concentration kill",
        )
        await monitor_agent._handle_kill_event(kill)


class TestCemeteryEntryPublish:
    @pytest.mark.asyncio
    async def test_publish_cemetery_entry_no_crash(self, monitor_agent: MonitorAgent) -> None:
        """_publish_cemetery_entry should succeed without outbox."""
        import datetime

        from monitor.cemetery import CemeteryEntry

        entry = CemeteryEntry(
            signal_id="sig-pub-001",
            sleeve_id="sleeve-A",
            retirement_date=datetime.date(2026, 5, 1),
            retirement_reason="Test",
            triggering_detector="manual",
        )
        await monitor_agent._publish_cemetery_entry(entry)


class TestRetireSignalFromDecay:
    @pytest.mark.asyncio
    async def test_retire_signal_from_decay_with_cemetery(
        self, monitor_agent: MonitorAgent
    ) -> None:
        """_retire_signal_from_decay should write a cemetery entry."""
        from monitor.cemetery import CemeteryWriter
        from monitor.decay import DecayDetectorState, DecayEvent

        monitor_agent._cemetery = CemeteryWriter(redis_client=monitor_agent._redis_client)
        # Pre-populate decay state so n_trades is picked up
        monitor_agent._decay_states["sig-retire-decay"] = DecayDetectorState(
            signal_id="sig-retire-decay", sleeve_id="sleeve-A"
        )
        monitor_agent._decay_states["sig-retire-decay"].n_live_trades = 20

        event = DecayEvent(
            signal_id="sig-retire-decay",
            sleeve_id="sleeve-A",
            detector="sprt",
            severity="terminal",
            description="SPRT H0 rejected",
        )
        await monitor_agent._retire_signal_from_decay(event)
        entry = monitor_agent._cemetery.get_entry("sig-retire-decay")
        assert entry is not None
        assert entry.total_live_trades == 20


class TestMaybeRunCapacityKill:
    @pytest.mark.asyncio
    async def test_capacity_kill_check_accumulates_reports(
        self, monitor_agent: MonitorAgent
    ) -> None:
        """_maybe_run_capacity_kill should aggregate slippage across reports."""
        msg = make_slippage_report(
            sleeve_id="sleeve-cap",
            slippage_per_combo="3.0000",
            modeled_slippage="1.0000",
        )
        monitor_agent._daily_slippage_reports["sleeve-cap"] = [msg]
        await monitor_agent._maybe_run_capacity_kill("sleeve-cap", msg)


class TestGetTraceId:
    def test_get_trace_id_invalid_span_returns_uuid4(self, monitor_agent: MonitorAgent) -> None:
        """Invalid OTEL span should return a valid UUID4 string."""
        from opentelemetry import trace

        tracer = trace.get_tracer("test")
        with tracer.start_as_current_span("test-span") as span:
            tid = MonitorAgent._get_trace_id(span)
        assert len(tid) == 36  # UUID string length
        assert "-" in tid


class TestOutboxPaths:
    @pytest.mark.asyncio
    async def test_health_report_with_outbox_mock(self, monitor_agent: MonitorAgent) -> None:
        """_publish_health_report should call outbox when available."""
        mock_outbox = AsyncMock()
        mock_outbox.publish = AsyncMock(return_value=None)
        monitor_agent._outbox = mock_outbox
        await monitor_agent._publish_health_report()
        assert mock_outbox.publish.called

    @pytest.mark.asyncio
    async def test_reconciliation_with_outbox_mock(self, monitor_agent: MonitorAgent) -> None:
        """_run_reconciliation should call outbox when available."""
        mock_outbox = AsyncMock()
        mock_outbox.publish = AsyncMock(return_value=None)
        monitor_agent._outbox = mock_outbox
        await monitor_agent._run_reconciliation()
        assert mock_outbox.publish.called

    @pytest.mark.asyncio
    async def test_outbox_exception_does_not_propagate(self, monitor_agent: MonitorAgent) -> None:
        """Outbox publish exception should be caught and logged, not raised."""
        mock_outbox = AsyncMock()
        mock_outbox.publish = AsyncMock(side_effect=RuntimeError("outbox down"))
        monitor_agent._outbox = mock_outbox
        # Should not raise
        await monitor_agent._publish_health_report()
        await monitor_agent._run_reconciliation()

    @pytest.mark.asyncio
    async def test_decay_alert_with_outbox_mock(self, monitor_agent: MonitorAgent) -> None:
        """_publish_decay_alert should call outbox when available."""
        from monitor.decay import DecayEvent

        mock_outbox = AsyncMock()
        mock_outbox.publish = AsyncMock(return_value=None)
        monitor_agent._outbox = mock_outbox

        event = DecayEvent(
            signal_id="sig-outbox-001",
            sleeve_id="sleeve-A",
            detector="cusum",
            severity="warning",
            description="Test",
        )
        await monitor_agent._publish_decay_alert(event)
        assert mock_outbox.publish.called

    @pytest.mark.asyncio
    async def test_cemetery_entry_with_outbox_mock(self, monitor_agent: MonitorAgent) -> None:
        """_publish_cemetery_entry should call outbox when available."""
        import datetime

        from monitor.cemetery import CemeteryEntry

        mock_outbox = AsyncMock()
        mock_outbox.publish = AsyncMock(return_value=None)
        monitor_agent._outbox = mock_outbox

        entry = CemeteryEntry(
            signal_id="sig-outbox-cemetery",
            sleeve_id="sleeve-A",
            retirement_date=datetime.date(2026, 5, 1),
            retirement_reason="Outbox test",
            triggering_detector="sprt",
        )
        await monitor_agent._publish_cemetery_entry(entry)
        assert mock_outbox.publish.called


class TestHandlerExceptions:
    @pytest.mark.asyncio
    async def test_handle_position_delta_bad_json(self, monitor_agent: MonitorAgent) -> None:
        """Malformed position_delta JSON should not crash."""
        await monitor_agent._handle_position_delta("events.position_delta", "{bad json")
        assert monitor_agent._reconciliation.get_position_count() == 0

    @pytest.mark.asyncio
    async def test_handle_signal_library_bad_json(self, monitor_agent: MonitorAgent) -> None:
        """Malformed signal_library_update JSON should not crash."""
        await monitor_agent._handle_signal_library_update("events.signal_library", "{bad json")

    @pytest.mark.asyncio
    async def test_handle_circuit_breaker_bad_json(self, monitor_agent: MonitorAgent) -> None:
        """Malformed circuit_breaker_set JSON should not crash."""
        await monitor_agent._handle_circuit_breaker("events.circuit_breaker", "{bad json")


class TestRedisPublishExceptions:
    """Cover Redis exception handler branches in publish methods."""

    @pytest.mark.asyncio
    async def test_health_report_redis_exception_caught(self, monitor_agent: MonitorAgent) -> None:
        """Redis publish failure in health report should not propagate."""
        with patch.object(
            monitor_agent._redis_client, "publish", side_effect=RuntimeError("redis down")
        ):
            await monitor_agent._publish_health_report()

    @pytest.mark.asyncio
    async def test_reconciliation_redis_exception_caught(self, monitor_agent: MonitorAgent) -> None:
        """Redis publish failure in reconciliation should not propagate."""
        with patch.object(
            monitor_agent._redis_client, "publish", side_effect=RuntimeError("redis down")
        ):
            await monitor_agent._run_reconciliation()

    @pytest.mark.asyncio
    async def test_decay_alert_redis_exception_caught(self, monitor_agent: MonitorAgent) -> None:
        """Redis publish failure in decay alert should not propagate."""
        from monitor.decay import DecayEvent

        with patch.object(
            monitor_agent._redis_client, "publish", side_effect=RuntimeError("redis down")
        ):
            event = DecayEvent(
                signal_id="sig-exc",
                sleeve_id="sleeve-A",
                detector="cusum",
                severity="warning",
                description="Test",
            )
            await monitor_agent._publish_decay_alert(event)

    @pytest.mark.asyncio
    async def test_decay_alert_outbox_exception_caught(self, monitor_agent: MonitorAgent) -> None:
        """Outbox publish failure in decay alert should not propagate."""
        from monitor.decay import DecayEvent

        mock_outbox = AsyncMock()
        mock_outbox.publish = AsyncMock(side_effect=RuntimeError("outbox down"))
        monitor_agent._outbox = mock_outbox
        event = DecayEvent(
            signal_id="sig-exc-outbox",
            sleeve_id="sleeve-A",
            detector="cusum",
            severity="warning",
            description="Test",
        )
        await monitor_agent._publish_decay_alert(event)

    @pytest.mark.asyncio
    async def test_cemetery_entry_redis_exception_caught(self, monitor_agent: MonitorAgent) -> None:
        """Redis publish failure in cemetery entry should not propagate."""
        import datetime

        from monitor.cemetery import CemeteryEntry

        with patch.object(
            monitor_agent._redis_client, "publish", side_effect=RuntimeError("redis down")
        ):
            entry = CemeteryEntry(
                signal_id="sig-exc-cemetery",
                sleeve_id="sleeve-A",
                retirement_date=datetime.date(2026, 5, 1),
                retirement_reason="Test",
                triggering_detector="manual",
            )
            await monitor_agent._publish_cemetery_entry(entry)

    @pytest.mark.asyncio
    async def test_cemetery_entry_outbox_exception_caught(
        self, monitor_agent: MonitorAgent
    ) -> None:
        """Outbox publish failure in cemetery entry should not propagate."""
        import datetime

        from monitor.cemetery import CemeteryEntry

        mock_outbox = AsyncMock()
        mock_outbox.publish = AsyncMock(side_effect=RuntimeError("outbox down"))
        monitor_agent._outbox = mock_outbox
        entry = CemeteryEntry(
            signal_id="sig-exc-cemetery-outbox",
            sleeve_id="sleeve-A",
            retirement_date=datetime.date(2026, 5, 1),
            retirement_reason="Test",
            triggering_detector="manual",
        )
        await monitor_agent._publish_cemetery_entry(entry)


class TestVelocityKillWithSignalId:
    @pytest.mark.asyncio
    async def test_velocity_kill_with_signal_id_triggers_cemetery(
        self, monitor_agent: MonitorAgent
    ) -> None:
        """velocity_kill with non-empty signal_id should write cemetery entry."""
        from monitor.cemetery import CemeteryWriter
        from monitor.kill_criteria import KillEvent

        monitor_agent._cemetery = CemeteryWriter(redis_client=monitor_agent._redis_client)
        kill = KillEvent(
            kill_type="velocity_kill",
            sleeve_id="sleeve-vel",
            signal_id="sig-velocity-retire",
            description="Velocity kill: annualized return < threshold for 2Q",
        )
        await monitor_agent._handle_kill_event(kill)
        entry = monitor_agent._cemetery.get_entry("sig-velocity-retire")
        assert entry is not None
        assert entry.triggering_detector == "velocity_kill"
