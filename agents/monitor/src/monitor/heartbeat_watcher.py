"""HeartbeatWatcher — subscribes to heartbeat channel, computes agent health.

Polls Redis heartbeat:{agent_id} keys for every known agent.  Flags any agent
whose key is absent or whose last-seen timestamp exceeds the staleness
threshold.  Publishes agent_health_report every health_report_interval_s.

State is stored in Redis (prefix ``monitor:hb_state:{agent_id}``) so restarts
do not lose detection history (§2.7).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
from typing import Any

from optionsr_agent.redis_client import RedisClient

logger = logging.getLogger(__name__)

# Maximum allowed clock skew between agents and the Monitor (seconds).
# Heartbeat timestamps beyond this window relative to Monitor clock are clamped.
MAX_CLOCK_SKEW_S: float = 60.0

# All agent IDs the Monitor watches (matches heartbeat.v1.json enum)
WATCHED_AGENTS: list[str] = [
    "orchestrator",
    "regime",
    "hypothesis",
    "signal_research",
    "risk",
    "execution",
]


class AgentHealthState:
    """Tracks per-agent heartbeat health.

    Attributes:
        agent_id: The agent slug.
        last_seen_at: UTC datetime of most recent heartbeat, or None.
        consecutive_misses: Number of consecutive staleness checks missed.
        status: Current computed status string.
    """

    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id
        self.last_seen_at: datetime.datetime | None = None
        self.consecutive_misses: int = 0
        self.status: str = "unknown"
        self.last_build_version: str | None = None
        self.last_heartbeat_status: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialise to a dict suitable for Redis storage."""
        return {
            "agent_id": self.agent_id,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "consecutive_misses": self.consecutive_misses,
            "status": self.status,
            "last_build_version": self.last_build_version,
            "last_heartbeat_status": self.last_heartbeat_status,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AgentHealthState:
        """Restore from a dict previously produced by :meth:`to_dict`."""
        state = cls(d["agent_id"])
        raw_ts = d.get("last_seen_at")
        if raw_ts:
            state.last_seen_at = datetime.datetime.fromisoformat(raw_ts)
        state.consecutive_misses = int(d.get("consecutive_misses", 0))
        state.status = str(d.get("status", "unknown"))
        state.last_build_version = d.get("last_build_version")
        state.last_heartbeat_status = d.get("last_heartbeat_status")
        return state


class HeartbeatWatcher:
    """Watches heartbeat keys for all known agents and computes health.

    Polls each agent's ``heartbeat:{agent_id}`` Redis key on every check
    cycle.  Uses Redis to persist state between restarts.

    Args:
        redis_client: The shared RedisClient.
        staleness_threshold_s: Seconds after which an absent/stale heartbeat
            is flagged (from MonitorSettings.heartbeat_staleness_s).
        pagerduty_alert: Whether to emit a CRITICAL log on staleness detection.
    """

    def __init__(
        self,
        redis_client: RedisClient,
        staleness_threshold_s: int = 60,
        pagerduty_alert: bool = False,
    ) -> None:
        self._redis = redis_client
        self._staleness_s = staleness_threshold_s
        self._pagerduty_alert = pagerduty_alert
        self._states: dict[str, AgentHealthState] = {
            agent_id: AgentHealthState(agent_id) for agent_id in WATCHED_AGENTS
        }
        self._stop_event = asyncio.Event()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def stop(self) -> None:
        """Signal the watcher loop to stop."""
        self._stop_event.set()

    async def load_state_from_redis(self) -> None:
        """Restore persisted state from Redis (call on startup)."""
        for agent_id in WATCHED_AGENTS:
            raw = await self._redis.get(f"monitor:hb_state:{agent_id}")
            if raw:
                try:
                    data: dict[str, Any] = json.loads(raw)
                    self._states[agent_id] = AgentHealthState.from_dict(data)
                except (json.JSONDecodeError, KeyError):
                    pass  # stale or corrupt — start fresh

    async def check_all(self) -> dict[str, AgentHealthState]:
        """Check heartbeats for all watched agents and update state.

        Returns:
            Mapping of agent_id → updated AgentHealthState.
        """
        now = datetime.datetime.now(tz=datetime.UTC)
        for agent_id in WATCHED_AGENTS:
            await self._check_one(agent_id, now)
        return dict(self._states)

    async def get_health_snapshot(self) -> list[dict[str, Any]]:
        """Return a list of per-agent health dicts (for agent_health_report)."""
        await self.check_all()
        return [state.to_dict() for state in self._states.values()]

    def get_stale_agents(self) -> list[str]:
        """Return list of agent_ids currently marked stale or unknown."""
        return [
            agent_id
            for agent_id, state in self._states.items()
            if state.status in ("stale", "unknown")
        ]

    def get_overall_status(self) -> str:
        """Compute overall health status from individual agent states.

        Returns:
            'ok' if all agents are healthy, 'degraded' if any are stale,
            'critical' if majority are stale.
        """
        stale = self.get_stale_agents()
        if not stale:
            return "ok"
        if len(stale) >= len(WATCHED_AGENTS) // 2:
            return "critical"
        return "degraded"

    def get_state(self, agent_id: str) -> AgentHealthState | None:
        """Return the health state for a specific agent."""
        return self._states.get(agent_id)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _check_one(self, agent_id: str, now: datetime.datetime) -> None:
        """Check a single agent's heartbeat key and update state."""
        key = f"heartbeat:{agent_id}"
        raw = await self._redis.get(key)
        state = self._states[agent_id]

        if raw is None:
            # Key absent (TTL expired or never set)
            state.consecutive_misses += 1
            if state.last_seen_at is not None:
                elapsed = (now - state.last_seen_at).total_seconds()
                if elapsed > self._staleness_s:
                    self._mark_stale(state, now)
            else:
                # Never seen — flag as unknown then stale after threshold
                state.status = "unknown"
            await self._persist_state(agent_id, state)
            return

        # Key present — parse the heartbeat payload
        try:
            payload: dict[str, Any] = json.loads(raw)
        except json.JSONDecodeError:
            state.consecutive_misses += 1
            state.status = "stale"
            await self._persist_state(agent_id, state)
            return

        emitted_at_raw = payload.get("emitted_at")
        if emitted_at_raw:
            try:
                emitted_at = datetime.datetime.fromisoformat(str(emitted_at_raw))
                if emitted_at.tzinfo is None:
                    emitted_at = emitted_at.replace(tzinfo=datetime.UTC)
                # Clock-skew clamp: if the emitted_at is more than MAX_CLOCK_SKEW_S
                # seconds *ahead* of Monitor's clock, treat it as the current wall
                # time to avoid the agent appearing perpetually fresh.
                skew_s = (emitted_at - now).total_seconds()
                if skew_s > MAX_CLOCK_SKEW_S:
                    logger.warning(
                        "heartbeat_clock_skew_detected",
                        extra={
                            "agent_id": agent_id,
                            "skew_s": round(skew_s, 1),
                            "max_skew_s": MAX_CLOCK_SKEW_S,
                            "clamped_to": "now",
                        },
                    )
                    emitted_at = now
                elif skew_s < -MAX_CLOCK_SKEW_S:
                    logger.warning(
                        "heartbeat_clock_skew_detected",
                        extra={
                            "agent_id": agent_id,
                            "skew_s": round(skew_s, 1),
                            "max_skew_s": MAX_CLOCK_SKEW_S,
                            "clamped_to": "now_minus_max_skew",
                        },
                    )
                    emitted_at = now - datetime.timedelta(seconds=MAX_CLOCK_SKEW_S)
                state.last_seen_at = emitted_at
            except (ValueError, TypeError):
                pass

        state.last_heartbeat_status = payload.get("status", "unknown")
        state.last_build_version = payload.get("build_version")
        state.consecutive_misses = 0

        # Check if the emitted_at is too old even though key exists
        if state.last_seen_at is not None:
            age = (now - state.last_seen_at).total_seconds()
            if age > self._staleness_s:
                self._mark_stale(state, now)
            else:
                status_map = {
                    "ok": "ok",
                    "degraded": "degraded",
                    "starting": "starting",
                    "stopping": "stopping",
                }
                state.status = status_map.get(state.last_heartbeat_status or "ok", "ok")
        else:
            state.status = "ok"

        await self._persist_state(agent_id, state)

    def _mark_stale(self, state: AgentHealthState, now: datetime.datetime) -> None:
        """Mark an agent as stale and optionally emit a PagerDuty-level log."""
        state.status = "stale"
        elapsed = (now - state.last_seen_at).total_seconds() if state.last_seen_at else float("inf")
        log_fn = logger.critical if self._pagerduty_alert else logger.warning
        log_fn(
            "agent_heartbeat_stale",
            extra={
                "agent_id": state.agent_id,
                "last_seen_at": (state.last_seen_at.isoformat() if state.last_seen_at else "never"),
                "elapsed_s": round(elapsed, 1),
                "consecutive_misses": state.consecutive_misses,
            },
        )

    async def _persist_state(self, agent_id: str, state: AgentHealthState) -> None:
        """Write state to Redis for restart resilience."""
        key = f"monitor:hb_state:{agent_id}"
        try:
            await self._redis.set_with_ttl(
                key,
                json.dumps(state.to_dict()),
                ttl_s=86400,  # 24h
            )
        except Exception as exc:
            logger.warning(
                "heartbeat_state_persist_failed",
                extra={"agent_id": agent_id, "error": str(exc)},
            )
