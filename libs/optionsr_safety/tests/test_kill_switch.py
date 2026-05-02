"""Tests for the kill switch."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from optionsr_safety import KillSwitch


class FakeRiskClient:
    def __init__(self, ack: bool = True) -> None:
        self.ack = ack
        self.calls: list[str] = []

    async def disable_all_sleeves(self, reason: str) -> bool:
        self.calls.append(reason)
        return self.ack


class FakeExecutionClient:
    def __init__(self, flattened: int = 3) -> None:
        self.flattened = flattened
        self.calls: list[str] = []

    async def flatten_all_positions(self, reason: str) -> int:
        self.calls.append(reason)
        return self.flattened


class FakeStore:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def record_kill_event(
        self,
        reason: str,
        ts: datetime,
        sleeves_disabled: bool,
        positions_flattened: int,
    ) -> None:
        self.events.append(
            {
                "reason": reason,
                "ts": ts,
                "sleeves_disabled": sleeves_disabled,
                "positions_flattened": positions_flattened,
            }
        )


@pytest.mark.asyncio
async def test_kill_switch_calls_both_agents_and_records_event() -> None:
    risk = FakeRiskClient(ack=True)
    execution = FakeExecutionClient(flattened=4)
    store = FakeStore()

    ks = KillSwitch(risk, execution, store)
    result = await ks.trigger(reason="manual stop")

    assert risk.calls == ["manual stop"]
    assert execution.calls == ["manual stop"]
    assert len(store.events) == 1
    assert store.events[0]["positions_flattened"] == 4
    assert store.events[0]["sleeves_disabled"] is True
    assert result.reason == "manual stop"
    assert result.positions_flattened == 4


@pytest.mark.asyncio
async def test_kill_switch_records_failed_sleeve_disable() -> None:
    risk = FakeRiskClient(ack=False)
    execution = FakeExecutionClient(flattened=0)
    store = FakeStore()

    ks = KillSwitch(risk, execution, store)
    result = await ks.trigger(reason="halt breach")

    assert result.sleeves_disabled is False
    assert result.positions_flattened == 0
    assert store.events[0]["sleeves_disabled"] is False
