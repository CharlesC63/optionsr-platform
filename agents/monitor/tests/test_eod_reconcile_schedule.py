"""Tests for the events.schedule subscriber that drives 17:00 ET EOD reconciliation.

Covers Phase 7 §2.7 line item: orchestrator publishes ``schedule_tick`` on
``events.schedule`` at 17:00 ET each trading day, Monitor must subscribe,
filter for ``cadence == "eod_reconcile"`` (or ``target_agent == "monitor"``),
preserve the inbound ``trace_id``, and tag the published reconciliation
payload with ``cadence: "eod_reconcile"``.
"""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from monitor.agent import MonitorAgent
from monitor.policies import MonitorSettings
from optionsr_agent.config import AgentConfig
from optionsr_agent.redis_client import RedisClient


@pytest.fixture
def agent(
    agent_config: AgentConfig,
    monitor_settings: MonitorSettings,
    redis_client: RedisClient,
) -> MonitorAgent:
    """MonitorAgent wired with fakeredis (no outbox)."""
    a = MonitorAgent(config=agent_config, monitor_settings=monitor_settings)
    a._redis_client = redis_client
    a._hb_watcher._redis = redis_client
    return a


def _build_tick(
    *,
    cadence: str = "eod_reconcile",
    target_agent: str = "monitor",
    trace_id: str | None = None,
) -> dict[str, Any]:
    now = datetime.datetime.now(tz=datetime.UTC)
    return {
        "trace_id": trace_id or str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": now.isoformat(),
        "target_agent": target_agent,
        "cadence": cadence,
        "tick_date": now.date().isoformat(),
        "tick_ts": now.isoformat(),
    }


class TestSubscriptionRegistration:
    def test_subscribe_schedule_is_coroutine(self, agent: MonitorAgent) -> None:
        """Agent must expose an async ``_subscribe_schedule`` method."""
        import inspect

        assert hasattr(agent, "_subscribe_schedule")
        assert inspect.iscoroutinefunction(agent._subscribe_schedule)

    @pytest.mark.asyncio
    async def test_subscribe_schedule_subscribes_to_correct_channel(
        self, agent: MonitorAgent
    ) -> None:
        """Calling the subscribe method must register on ``events.schedule``."""
        captured: dict[str, Any] = {}

        async def fake_subscribe(channel: str, callback: Any, **kwargs: Any) -> None:
            captured["channel"] = channel
            captured["callback"] = callback

        agent._redis_client.subscribe = fake_subscribe  # type: ignore[assignment]
        await agent._subscribe_schedule()
        assert captured["channel"] == "events.schedule"
        assert captured["callback"] == agent._handle_schedule_tick


class TestHandleScheduleTickRouting:
    @pytest.mark.asyncio
    async def test_eod_reconcile_runs_reconciliation(self, agent: MonitorAgent) -> None:
        """An ``eod_reconcile`` tick targeted at monitor must invoke reconciliation."""
        agent._run_reconciliation = AsyncMock()  # type: ignore[method-assign]
        msg = _build_tick(cadence="eod_reconcile", target_agent="monitor")
        await agent._handle_schedule_tick("events.schedule", json.dumps(msg))
        agent._run_reconciliation.assert_awaited_once()
        call_kwargs = agent._run_reconciliation.await_args.kwargs
        assert call_kwargs["cadence"] == "eod_reconcile"
        assert call_kwargs["inbound_trace_id"] == msg["trace_id"]

    @pytest.mark.asyncio
    async def test_other_target_agent_is_ignored(self, agent: MonitorAgent) -> None:
        """Tick aimed at a different agent must not invoke reconciliation."""
        agent._run_reconciliation = AsyncMock()  # type: ignore[method-assign]
        msg = _build_tick(cadence="eod_reconcile", target_agent="execution")
        await agent._handle_schedule_tick("events.schedule", json.dumps(msg))
        agent._run_reconciliation.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_cadence_is_ignored(self, agent: MonitorAgent) -> None:
        """An unknown cadence must not invoke reconciliation."""
        agent._run_reconciliation = AsyncMock()  # type: ignore[method-assign]
        msg = _build_tick(cadence="opening_bell", target_agent="monitor")
        await agent._handle_schedule_tick("events.schedule", json.dumps(msg))
        agent._run_reconciliation.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_target_agent_still_routes_on_cadence(self, agent: MonitorAgent) -> None:
        """A tick with empty target_agent and matching cadence still routes."""
        agent._run_reconciliation = AsyncMock()  # type: ignore[method-assign]
        msg = _build_tick(cadence="eod_reconcile", target_agent="")
        await agent._handle_schedule_tick("events.schedule", json.dumps(msg))
        agent._run_reconciliation.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_malformed_json_is_swallowed(self, agent: MonitorAgent) -> None:
        """Malformed JSON must not crash the subscriber callback."""
        agent._run_reconciliation = AsyncMock()  # type: ignore[method-assign]
        await agent._handle_schedule_tick("events.schedule", "{not json")
        agent._run_reconciliation.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_reconciliation_exception_is_swallowed(self, agent: MonitorAgent) -> None:
        """An exception inside reconciliation must not break the handler."""
        agent._run_reconciliation = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        msg = _build_tick(cadence="eod_reconcile")
        # Should not raise.
        await agent._handle_schedule_tick("events.schedule", json.dumps(msg))
        agent._run_reconciliation.assert_awaited_once()


class TestRunReconciliationCadenceTagging:
    @pytest.mark.asyncio
    async def test_payload_tagged_with_cadence(self, agent: MonitorAgent) -> None:
        """Published reconciliation payload must include ``cadence`` field."""
        published: list[tuple[str, dict[str, Any]]] = []

        async def fake_publish(channel: str, payload: dict[str, Any]) -> int:
            published.append((channel, payload))
            return 1

        agent._redis_client.publish = fake_publish  # type: ignore[assignment]
        await agent._run_reconciliation(cadence="eod_reconcile")
        assert published, "expected at least one publish call"
        channel, payload = published[0]
        assert channel == "events.reconciliation"
        assert payload["cadence"] == "eod_reconcile"

    @pytest.mark.asyncio
    async def test_inbound_trace_id_preserved(self, agent: MonitorAgent) -> None:
        """When given an inbound trace_id, the publish must reuse it."""
        published: list[dict[str, Any]] = []

        async def fake_publish(channel: str, payload: dict[str, Any]) -> int:
            published.append(payload)
            return 1

        agent._redis_client.publish = fake_publish  # type: ignore[assignment]
        inbound = str(uuid.uuid4())
        await agent._run_reconciliation(cadence="eod_reconcile", inbound_trace_id=inbound)
        assert published[0]["trace_id"] == inbound

    @pytest.mark.asyncio
    async def test_default_cadence_is_interval(self, agent: MonitorAgent) -> None:
        """Calling _run_reconciliation with no args defaults to ``interval`` cadence."""
        published: list[dict[str, Any]] = []

        async def fake_publish(channel: str, payload: dict[str, Any]) -> int:
            published.append(payload)
            return 1

        agent._redis_client.publish = fake_publish  # type: ignore[assignment]
        await agent._run_reconciliation()
        assert published[0]["cadence"] == "interval"
