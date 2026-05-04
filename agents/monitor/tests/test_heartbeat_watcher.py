"""Tests for HeartbeatWatcher."""

from __future__ import annotations

import datetime
import json

import pytest
from monitor.heartbeat_watcher import (
    WATCHED_AGENTS,
    AgentHealthState,
    HeartbeatWatcher,
)

from agents.monitor.tests.factories import make_heartbeat_payload


class TestAgentHealthState:
    def test_default_state(self) -> None:
        state = AgentHealthState("orchestrator")
        assert state.agent_id == "orchestrator"
        assert state.last_seen_at is None
        assert state.consecutive_misses == 0
        assert state.status == "unknown"

    def test_round_trip(self) -> None:
        state = AgentHealthState("regime")
        state.last_seen_at = datetime.datetime(2026, 5, 1, 12, 0, tzinfo=datetime.UTC)
        state.consecutive_misses = 3
        state.status = "stale"
        state.last_build_version = "0.1.0"
        state.last_heartbeat_status = "ok"

        restored = AgentHealthState.from_dict(state.to_dict())
        assert restored.agent_id == "regime"
        assert restored.last_seen_at == state.last_seen_at
        assert restored.consecutive_misses == 3
        assert restored.status == "stale"
        assert restored.last_build_version == "0.1.0"

    def test_to_dict_none_last_seen(self) -> None:
        state = AgentHealthState("risk")
        d = state.to_dict()
        assert d["last_seen_at"] is None

    def test_from_dict_missing_fields(self) -> None:
        state = AgentHealthState.from_dict({"agent_id": "execution"})
        assert state.agent_id == "execution"
        assert state.consecutive_misses == 0
        assert state.status == "unknown"


class TestHeartbeatWatcher:
    @pytest.mark.asyncio
    async def test_check_all_unknown_with_no_keys(
        self, heartbeat_watcher: HeartbeatWatcher
    ) -> None:
        """All agents should be 'unknown' when no heartbeat keys are set."""
        states = await heartbeat_watcher.check_all()
        for agent_id in WATCHED_AGENTS:
            assert agent_id in states
            assert states[agent_id].status in ("unknown", "stale")

    @pytest.mark.asyncio
    async def test_check_ok_when_fresh_heartbeat(
        self,
        heartbeat_watcher: HeartbeatWatcher,
        fake_redis_instance: object,
    ) -> None:
        """Agent should be 'ok' when a fresh heartbeat exists."""

        payload = make_heartbeat_payload("orchestrator", status="ok")
        await heartbeat_watcher._redis.set_with_ttl(
            "heartbeat:orchestrator", json.dumps(payload), ttl_s=30
        )
        states = await heartbeat_watcher.check_all()
        assert states["orchestrator"].status == "ok"
        assert states["orchestrator"].consecutive_misses == 0

    @pytest.mark.asyncio
    async def test_stale_when_old_heartbeat(self, heartbeat_watcher: HeartbeatWatcher) -> None:
        """Agent should be 'stale' when heartbeat timestamp is old."""
        old_ts = (
            datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(seconds=120)
        ).isoformat()
        payload = make_heartbeat_payload("regime", status="ok", emitted_at=old_ts)
        await heartbeat_watcher._redis.set_with_ttl(
            "heartbeat:regime", json.dumps(payload), ttl_s=30
        )
        states = await heartbeat_watcher.check_all()
        assert states["regime"].status == "stale"

    @pytest.mark.asyncio
    async def test_get_stale_agents_empty_when_all_ok(
        self, heartbeat_watcher: HeartbeatWatcher
    ) -> None:
        """get_stale_agents should return empty list when all agents ok."""
        # Pre-populate all heartbeats
        for agent_id in WATCHED_AGENTS:
            payload = make_heartbeat_payload(agent_id, status="ok")
            await heartbeat_watcher._redis.set_with_ttl(
                f"heartbeat:{agent_id}", json.dumps(payload), ttl_s=30
            )
        await heartbeat_watcher.check_all()
        stale = heartbeat_watcher.get_stale_agents()
        assert stale == []

    @pytest.mark.asyncio
    async def test_overall_status_ok(self, heartbeat_watcher: HeartbeatWatcher) -> None:
        """Overall status should be ok when no stale agents."""
        for agent_id in WATCHED_AGENTS:
            payload = make_heartbeat_payload(agent_id)
            await heartbeat_watcher._redis.set_with_ttl(
                f"heartbeat:{agent_id}", json.dumps(payload), ttl_s=30
            )
        await heartbeat_watcher.check_all()
        assert heartbeat_watcher.get_overall_status() == "ok"

    @pytest.mark.asyncio
    async def test_overall_status_degraded_one_stale(
        self, heartbeat_watcher: HeartbeatWatcher
    ) -> None:
        """Overall status should be degraded when one agent is stale."""
        # Set all agents fresh except leave orchestrator absent
        for agent_id in WATCHED_AGENTS[1:]:
            payload = make_heartbeat_payload(agent_id)
            await heartbeat_watcher._redis.set_with_ttl(
                f"heartbeat:{agent_id}", json.dumps(payload), ttl_s=30
            )
        await heartbeat_watcher.check_all()
        status = heartbeat_watcher.get_overall_status()
        assert status in ("degraded", "critical")

    @pytest.mark.asyncio
    async def test_persist_and_load_state(self, heartbeat_watcher: HeartbeatWatcher) -> None:
        """State should survive a load_state_from_redis round-trip."""
        # Mark one agent as stale manually and persist
        state = heartbeat_watcher._states["risk"]
        state.status = "stale"
        state.consecutive_misses = 5
        await heartbeat_watcher._persist_state("risk", state)

        # Create a new watcher and load state
        watcher2 = HeartbeatWatcher(
            redis_client=heartbeat_watcher._redis,
            staleness_threshold_s=20,
        )
        await watcher2.load_state_from_redis()
        restored = watcher2.get_state("risk")
        assert restored is not None
        assert restored.status == "stale"
        assert restored.consecutive_misses == 5

    @pytest.mark.asyncio
    async def test_corrupt_redis_value_handled(self, heartbeat_watcher: HeartbeatWatcher) -> None:
        """Corrupt heartbeat JSON should increment consecutive_misses without crash."""
        await heartbeat_watcher._redis.set_with_ttl("heartbeat:hypothesis", "NOT_JSON{{", ttl_s=30)
        states = await heartbeat_watcher.check_all()
        assert states["hypothesis"].status == "stale"

    @pytest.mark.asyncio
    async def test_get_health_snapshot_returns_all_agents(
        self, heartbeat_watcher: HeartbeatWatcher
    ) -> None:
        """Health snapshot should contain an entry for every watched agent."""
        snapshot = await heartbeat_watcher.get_health_snapshot()
        agent_ids = {item["agent_id"] for item in snapshot}
        assert set(WATCHED_AGENTS).issubset(agent_ids)

    @pytest.mark.asyncio
    async def test_degraded_status_propagated(self, heartbeat_watcher: HeartbeatWatcher) -> None:
        """Degraded heartbeat status should map to degraded agent state."""
        payload = make_heartbeat_payload("signal_research", status="degraded")
        await heartbeat_watcher._redis.set_with_ttl(
            "heartbeat:signal_research", json.dumps(payload), ttl_s=30
        )
        states = await heartbeat_watcher.check_all()
        assert states["signal_research"].status == "degraded"
