"""Kill switch — non-negotiable.

Single Python entry point AND CLI. Flat-closes all positions, disables all
sleeves, writes a kill-event row, returns only after both agents ack.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import structlog

logger = structlog.get_logger(__name__)


class _RiskAgentClient(Protocol):
    async def disable_all_sleeves(self, reason: str) -> bool: ...


class _ExecutionAgentClient(Protocol):
    async def flatten_all_positions(self, reason: str) -> int: ...


class _KillEventStore(Protocol):
    async def record_kill_event(
        self, reason: str, ts: datetime, sleeves_disabled: bool, positions_flattened: int
    ) -> None: ...


@dataclass(frozen=True)
class KillSwitchResult:
    """Outcome of a kill-switch trigger."""

    triggered_at: datetime
    reason: str
    sleeves_disabled: bool
    positions_flattened: int


class KillSwitch:
    """Kill switch coordinator.

    Calls Risk Agent and Execution Agent in parallel, records the event,
    returns once both agents have acknowledged.
    """

    def __init__(
        self,
        risk_client: _RiskAgentClient,
        execution_client: _ExecutionAgentClient,
        event_store: _KillEventStore,
    ) -> None:
        self._risk = risk_client
        self._execution = execution_client
        self._store = event_store

    async def trigger(self, reason: str) -> KillSwitchResult:
        """Trigger the kill switch.

        Args:
            reason: Free-text reason logged to the kill-events table.

        Returns:
            KillSwitchResult with the timestamp and outcomes.
        """
        ts = datetime.now(UTC)
        logger.warning("kill_switch.triggered", reason=reason, ts=ts.isoformat())

        sleeves_task = asyncio.create_task(self._risk.disable_all_sleeves(reason))
        flatten_task = asyncio.create_task(self._execution.flatten_all_positions(reason))

        sleeves_disabled, positions_flattened = await asyncio.gather(sleeves_task, flatten_task)

        await self._store.record_kill_event(
            reason=reason,
            ts=ts,
            sleeves_disabled=sleeves_disabled,
            positions_flattened=positions_flattened,
        )

        logger.warning(
            "kill_switch.completed",
            reason=reason,
            sleeves_disabled=sleeves_disabled,
            positions_flattened=positions_flattened,
        )

        return KillSwitchResult(
            triggered_at=ts,
            reason=reason,
            sleeves_disabled=sleeves_disabled,
            positions_flattened=positions_flattened,
        )
