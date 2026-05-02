"""CircuitBreakerManager — daily-loss / weekly-loss / consecutive-reject breakers.

Three independent breakers, each with its own trip logic:

1. **daily_loss**: Daily realized P&L as a fraction of AUM exceeds
   ``OrchestratorSettings.daily_loss_hard_pct`` (default 2%).
   Action: global halt.  Auto-reset: never (manual only).

2. **weekly_loss**: Rolling 5-day realized P&L fraction exceeds
   ``OrchestratorSettings.weekly_loss_hard_pct`` (default 5%).
   Action: global halt.  Auto-reset: never (manual only).

3. **consecutive_rejects**: Risk Agent has rejected ≥ ``consecutive_rejects``
   (default 10) consecutive trade candidates without a single approval.
   Action: pause (signal research paused, not a full halt).
   Auto-reset: resets when the next fill_report arrives (i.e. a trade
   actually got through).

State is held in-memory and mirrored to:
- Redis ``circuit:status`` key (TTL 120s) — fast read by all agents
- Postgres ``orchestrator_circuit_breaker_history`` table — audit trail

All state transitions return a ``CircuitBreakerEvent`` dataclass that the
caller (``OrchestratorAgent``) uses to publish ``circuit_breaker_set`` via
``OutboxClient``.

Design notes:
- P&L accounting: the manager maintains simple running totals updated by
  ``record_fill`` and ``record_position_delta`` calls.  It does not query
  Postgres directly — the agent feeds it incoming messages.
- Thread safety: all state is updated in the asyncio event loop by the agent's
  single ``run_forever`` coroutine.  No locking needed.
- The manager is stateless with respect to persistence — on restart the agent
  re-hydrates state from Postgres (``_load_state``) via the agent's pool.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from dataclasses import dataclass, field
from typing import Literal

from orchestrator.policies import OrchestratorSettings

logger = logging.getLogger(__name__)

UTC = datetime.UTC

BreakerStatus = Literal["open", "closed", "half_open"]
BreakerAction = Literal["halt", "pause", "resume", "none"]
BreakerScope = Literal[
    "global",
    "orchestrator",
    "regime",
    "hypothesis",
    "signal_research",
    "risk",
    "execution",
    "monitor",
]


@dataclass
class CircuitBreakerEvent:
    """Represents a single circuit-breaker state transition.

    Attributes:
        breaker_name: Internal name of the breaker that changed state.
        scope: ``circuit_breaker_set.scope`` value.
        status: New status.
        action: Action to take.
        reason: Human-readable reason.
        triggered_at: When the triggering condition was detected.
        auto_reset_at: Optional automatic reset time (None = manual only).
        trace_id: UUID4 to propagate with the outbox message.
    """

    breaker_name: str
    scope: BreakerScope
    status: BreakerStatus
    action: BreakerAction
    reason: str
    triggered_at: datetime.datetime
    auto_reset_at: datetime.datetime | None
    trace_id: uuid.UUID = field(default_factory=uuid.uuid4)

    def to_outbox_payload(self, triggered_by: str = "orchestrator") -> dict[str, object]:
        """Serialize to a ``circuit_breaker_set.v1`` compliant dict.

        Args:
            triggered_by: Agent or principal that triggered this change.

        Returns:
            Payload dict conforming to ``circuit_breaker_set.v1.json``.
        """
        now_utc = datetime.datetime.now(tz=UTC)
        payload: dict[str, object] = {
            "trace_id": str(self.trace_id),
            "schema_version": 1,
            "emitted_at": now_utc.isoformat(),
            "scope": self.scope,
            "status": self.status,
            "action": self.action,
            "triggered_by": triggered_by,
            "triggered_at": self.triggered_at.isoformat(),
            "reason": self.reason,
            "auto_reset_at": self.auto_reset_at.isoformat() if self.auto_reset_at else None,
        }
        return payload


@dataclass
class _BreakerState:
    """Internal state for a single circuit breaker.

    Attributes:
        name: Breaker name.
        status: Current status.
        scope: Scope of impact.
        action: Current action.
        tripped_at: When the breaker last tripped (None = never tripped).
        trip_count: Cumulative trip count since process start.
    """

    name: str
    status: BreakerStatus = "closed"
    scope: BreakerScope = "global"
    action: BreakerAction = "none"
    tripped_at: datetime.datetime | None = None
    trip_count: int = 0


class CircuitBreakerManager:
    """Manages all circuit breakers for the Orchestrator.

    Tracks running P&L totals and consecutive reject counters.
    Emits ``CircuitBreakerEvent`` objects when state changes.

    Attributes:
        _policies: Orchestrator policy settings.
        _breakers: Dict of breaker name → ``_BreakerState``.
        _daily_pnl: Sum of realized P&L today (USD).
        _weekly_pnl_window: Deque of (date, pnl) pairs for rolling 5-day calc.
        _total_aum: Current AUM estimate (updated from allocation messages).
        _consecutive_rejects: Current consecutive rejection count.
    """

    def __init__(self, policies: OrchestratorSettings, initial_aum: float = 10_000.0) -> None:
        """Initialise the circuit breaker manager.

        Args:
            policies: Orchestrator settings for threshold knobs.
            initial_aum: Starting AUM estimate (USD).
        """
        self._policies = policies
        self._total_aum = initial_aum
        self._daily_pnl: float = 0.0
        self._weekly_pnl: list[tuple[datetime.date, float]] = []
        self._consecutive_rejects: int = 0
        self._last_pnl_reset_date: datetime.date | None = None

        self._breakers: dict[str, _BreakerState] = {
            "daily_loss": _BreakerState(
                name="daily_loss",
                scope="global",
                action="halt",
            ),
            "weekly_loss": _BreakerState(
                name="weekly_loss",
                scope="global",
                action="halt",
            ),
            "consecutive_rejects": _BreakerState(
                name="consecutive_rejects",
                scope="signal_research",
                action="pause",
            ),
            "agent_unavailable": _BreakerState(
                name="agent_unavailable",
                scope="global",
                action="halt",
            ),
        }

        # F-D-03: Per-agent dedup for staleness alerts (agent_id → last alert time)
        self._stale_agents: dict[str, datetime.datetime] = {}
        # Minimum seconds between re-firing staleness alerts for the same agent
        self._stale_dedup_window_s: float = float(
            getattr(policies, "agent_stale_dedup_window_s", 120.0)
        )

    # ------------------------------------------------------------------
    # State update methods (called by OrchestratorAgent message handlers)
    # ------------------------------------------------------------------

    def update_aum(self, new_aum: float) -> None:
        """Update the AUM estimate used for loss-% calculations.

        Args:
            new_aum: Current total AUM in USD.
        """
        if new_aum > 0:
            self._total_aum = new_aum

    def record_pnl(
        self,
        realized_pnl_usd: float,
        as_of: datetime.date,
    ) -> list[CircuitBreakerEvent]:
        """Record a P&L update and evaluate loss-based breakers.

        Called whenever a fill_report or position_delta message arrives.
        Handles intraday P&L accumulation and daily/weekly rollover.

        Args:
            realized_pnl_usd: P&L amount in USD (negative = loss).
            as_of: Trading date this P&L belongs to.

        Returns:
            List of ``CircuitBreakerEvent`` for any newly-tripped breakers.
        """
        # Daily rollover guard
        if self._last_pnl_reset_date is None or self._last_pnl_reset_date != as_of:
            if self._last_pnl_reset_date is not None:
                # Archive previous day
                self._weekly_pnl.append((self._last_pnl_reset_date, self._daily_pnl))
                # Keep rolling 5 trading days
                cutoff = as_of - datetime.timedelta(days=7)
                self._weekly_pnl = [(d, p) for d, p in self._weekly_pnl if d >= cutoff]
            self._daily_pnl = 0.0
            self._last_pnl_reset_date = as_of

        self._daily_pnl += realized_pnl_usd

        events: list[CircuitBreakerEvent] = []
        events.extend(self._check_daily_loss(as_of))
        events.extend(self._check_weekly_loss(as_of))
        return events

    def record_rejection(self, now_utc: datetime.datetime) -> list[CircuitBreakerEvent]:
        """Increment the consecutive-reject counter and evaluate.

        Args:
            now_utc: UTC timestamp of the rejection.

        Returns:
            List of ``CircuitBreakerEvent`` if the breaker tripped.
        """
        self._consecutive_rejects += 1
        return self._check_consecutive_rejects(now_utc)

    def record_agent_staleness(
        self,
        agent_name: str,
        now_utc: datetime.datetime,
    ) -> list[CircuitBreakerEvent]:
        """Record a downstream agent heartbeat miss and evaluate the availability breaker.

        Unlike ``record_rejection``, this method fires the ``agent_unavailable``
        breaker instead of the ``consecutive_rejects`` breaker.  It deduplicates
        alerts per agent within ``_stale_dedup_window_s`` to prevent the same
        stale agent from spamming the breaker on every 60s tick.

        Args:
            agent_name: Name of the agent that appears stale.
            now_utc: UTC timestamp of the check.

        Returns:
            List of ``CircuitBreakerEvent`` if the breaker tripped.
        """
        last_alert = self._stale_agents.get(agent_name)
        if last_alert is not None:
            elapsed = (now_utc - last_alert).total_seconds()
            if elapsed < self._stale_dedup_window_s:
                return []  # Dedup: same agent already alerted recently

        self._stale_agents[agent_name] = now_utc
        b = self._breakers["agent_unavailable"]
        if b.status != "closed":
            return []  # Already open; don't re-trip
        return [
            self._trip_breaker(
                "agent_unavailable",
                reason=(f"Agent {agent_name!r} heartbeat missing — availability breaker tripped"),
                triggered_at=now_utc,
                auto_reset_at=None,
            )
        ]

    def clear_agent_staleness(
        self,
        agent_name: str,
        now_utc: datetime.datetime,
    ) -> list[CircuitBreakerEvent]:
        """Clear per-agent staleness dedup when an agent comes back online.

        If the agent_unavailable breaker is open and no other agents are stale,
        closes the breaker and returns the resume event.

        Args:
            agent_name: Name of the agent that has recovered.
            now_utc: UTC timestamp of the recovery check.

        Returns:
            List of ``CircuitBreakerEvent`` if the breaker was closed.
        """
        self._stale_agents.pop(agent_name, None)
        b = self._breakers["agent_unavailable"]
        if b.status == "closed":
            return []
        # Only close if no more stale agents tracked
        if not self._stale_agents:
            return [
                self._close_breaker(
                    "agent_unavailable",
                    f"Agent {agent_name!r} recovered — availability breaker reset",
                )
            ]
        return []

    def record_fill(self) -> list[CircuitBreakerEvent]:
        """Reset consecutive-reject counter on a successful fill.

        Returns:
            List of ``CircuitBreakerEvent`` if the consecutive_rejects
            breaker was open and is now being closed.
        """
        events: list[CircuitBreakerEvent] = []
        if self._consecutive_rejects > 0:
            self._consecutive_rejects = 0
            b = self._breakers["consecutive_rejects"]
            if b.status == "open":
                events.append(
                    self._close_breaker(
                        "consecutive_rejects", "fill received — consecutive reject counter reset"
                    )
                )
        return events

    def manual_reset(
        self,
        breaker_name: str,
        by: str = "charles",
    ) -> CircuitBreakerEvent | None:
        """Manually close a circuit breaker.

        Args:
            breaker_name: Name of the breaker to close.
            by: Who is performing the reset.

        Returns:
            ``CircuitBreakerEvent`` for the resume event, or None if already closed.
        """
        b = self._breakers.get(breaker_name)
        if b is None or b.status == "closed":
            return None
        return self._close_breaker(breaker_name, f"manual reset by {by}")

    # ------------------------------------------------------------------
    # Read-only accessors
    # ------------------------------------------------------------------

    def is_halted(self) -> bool:
        """Return True if any global-halt breaker is open."""
        return any(b.status != "closed" and b.action == "halt" for b in self._breakers.values())

    def is_paused(self) -> bool:
        """Return True if any pause-action breaker is open."""
        return any(b.status != "closed" and b.action == "pause" for b in self._breakers.values())

    def get_status(self) -> dict[str, BreakerStatus]:
        """Return a snapshot of all breaker statuses."""
        return {name: b.status for name, b in self._breakers.items()}

    def get_daily_loss_pct(self) -> float:
        """Return current daily loss as a fraction of AUM (positive = loss)."""
        if self._total_aum <= 0:
            return 0.0
        return -self._daily_pnl / self._total_aum

    def get_weekly_loss_pct(self) -> float:
        """Return rolling 5-day loss as a fraction of AUM (positive = loss)."""
        if self._total_aum <= 0:
            return 0.0
        weekly_total = self._daily_pnl + sum(p for _, p in self._weekly_pnl)
        return -weekly_total / self._total_aum

    def get_consecutive_rejects(self) -> int:
        """Return current consecutive rejection count."""
        return self._consecutive_rejects

    # ------------------------------------------------------------------
    # Internal checkers
    # ------------------------------------------------------------------

    def _check_daily_loss(self, as_of: datetime.date) -> list[CircuitBreakerEvent]:
        b = self._breakers["daily_loss"]
        if b.status != "closed":
            return []
        loss_pct = self.get_daily_loss_pct()
        if loss_pct >= self._policies.daily_loss_hard_pct:
            return [
                self._trip_breaker(
                    "daily_loss",
                    reason=(
                        f"Daily loss {loss_pct:.2%} exceeds threshold "
                        f"{self._policies.daily_loss_hard_pct:.2%}"
                    ),
                    triggered_at=datetime.datetime.combine(as_of, datetime.time(0, 0), tzinfo=UTC),
                    auto_reset_at=None,
                )
            ]
        return []

    def _check_weekly_loss(self, as_of: datetime.date) -> list[CircuitBreakerEvent]:
        b = self._breakers["weekly_loss"]
        if b.status != "closed":
            return []
        loss_pct = self.get_weekly_loss_pct()
        if loss_pct >= self._policies.weekly_loss_hard_pct:
            return [
                self._trip_breaker(
                    "weekly_loss",
                    reason=(
                        f"Weekly loss {loss_pct:.2%} exceeds threshold "
                        f"{self._policies.weekly_loss_hard_pct:.2%}"
                    ),
                    triggered_at=datetime.datetime.combine(as_of, datetime.time(0, 0), tzinfo=UTC),
                    auto_reset_at=None,
                )
            ]
        return []

    def _check_consecutive_rejects(self, now_utc: datetime.datetime) -> list[CircuitBreakerEvent]:
        b = self._breakers["consecutive_rejects"]
        if b.status != "closed":
            return []
        if self._consecutive_rejects >= self._policies.consecutive_rejects:
            return [
                self._trip_breaker(
                    "consecutive_rejects",
                    reason=(
                        f"{self._consecutive_rejects} consecutive trade rejections "
                        f"(threshold {self._policies.consecutive_rejects})"
                    ),
                    triggered_at=now_utc,
                    auto_reset_at=None,
                )
            ]
        return []

    def _trip_breaker(
        self,
        name: str,
        reason: str,
        triggered_at: datetime.datetime,
        auto_reset_at: datetime.datetime | None,
    ) -> CircuitBreakerEvent:
        b = self._breakers[name]
        b.status = "open"
        b.tripped_at = triggered_at
        b.trip_count += 1
        logger.warning(
            "circuit_breaker_tripped",
            extra={"breaker": name, "reason": reason},
        )
        return CircuitBreakerEvent(
            breaker_name=name,
            scope=b.scope,
            status="open",
            action=b.action,
            reason=reason,
            triggered_at=triggered_at,
            auto_reset_at=auto_reset_at,
        )

    def _close_breaker(self, name: str, reason: str) -> CircuitBreakerEvent:
        b = self._breakers[name]
        b.status = "closed"
        now = datetime.datetime.now(tz=UTC)
        logger.info(
            "circuit_breaker_closed",
            extra={"breaker": name, "reason": reason},
        )
        return CircuitBreakerEvent(
            breaker_name=name,
            scope=b.scope,
            status="closed",
            action="resume",
            reason=reason,
            triggered_at=now,
            auto_reset_at=None,
        )
