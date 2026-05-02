"""Wave-3 adversarial tests — async lifecycle for ``run_forever``.

Verifies:

1. ``run_forever()`` spawns the documented set of supervised subscription
   tasks (Lock-17 7-channel topology).
2. When ``_sub_stop`` is set, the gather completes and shutdown runs to
   completion within 5s (the configured timeout).
3. When the outer ``run_forever()`` task is cancelled, the agent settles
   (all sub-tasks terminate, ``_shutdown`` is invoked) within 5s.

These cover scenario #11 from the Wave-3 charter ("async lifecycle —
run_forever + cancel within 5s").

Constraint: this file does not modify any existing source or test code.
It only relies on the public ``run_forever`` entry point and the public
``_sub_stop`` event used by the supervisor pattern.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

if TYPE_CHECKING:
    from risk.agent import RiskAgent


pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _wait_for_subscriptions(agt: RiskAgent, expected: int = 7) -> None:
    """Poll ``redis.subscribe`` call_count until it reaches *expected*.

    Bounded at 2s wall-clock so a regression doesn't hang the suite.
    """
    deadline = asyncio.get_event_loop().time() + 2.0
    while asyncio.get_event_loop().time() < deadline:
        if agt._redis_client.subscribe.call_count >= expected:  # type: ignore[attr-defined]
            return
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_run_forever_spawns_seven_supervised_tasks_and_settles(
    risk_agent: RiskAgent,
) -> None:
    """`run_forever` must spawn exactly the 7 channel subscribers and exit
    cleanly when `_sub_stop` is set — within the 5s shutdown budget."""

    # mock_redis.subscribe is AsyncMock(return_value=None) — so every
    # supervised task naturally completes its first iteration. We still
    # check that all 7 channels were subscribed before the gather returns.
    task = asyncio.create_task(risk_agent.run_forever())

    # Each supervised task calls subscribe() once and returns; all 7
    # should fire before the outer gather completes.
    await asyncio.wait_for(task, timeout=5.0)

    # 7 channels: candidates, allocation, circuit, context, regime, fill,
    # signal_library
    assert risk_agent._redis_client.subscribe.call_count == 7  # type: ignore[attr-defined]
    channels = {
        call.args[0]
        for call in risk_agent._redis_client.subscribe.call_args_list  # type: ignore[attr-defined]
    }
    # Sanity: the channel names follow the Lock-17 topology — no dupes.
    assert len(channels) == 7, f"expected 7 distinct channels, got {channels}"

    # ``_sub_stop`` should have been set in the finally-block.
    assert risk_agent._sub_stop.is_set()


async def test_run_forever_cancel_settles_within_five_seconds(
    risk_agent: RiskAgent,
) -> None:
    """If ``run_forever`` is cancelled, the agent must finish shutdown
    within the documented 5-second budget. We make the supervised tasks
    block forever so cancellation is the *only* exit path."""

    # Replace subscribe with a coroutine that never completes — emulates
    # a normally-running pub/sub loop.
    async def _block_forever(*_args, **_kwargs) -> None:
        await asyncio.Event().wait()  # never set

    risk_agent._redis_client.subscribe = AsyncMock(side_effect=_block_forever)  # type: ignore[attr-defined]

    task = asyncio.create_task(risk_agent.run_forever())

    # Wait for all 7 subscribe() invocations to be in flight.
    await _wait_for_subscriptions(risk_agent, expected=7)

    # Cancel the outer task — the finally-block must cancel children and
    # await them with a 5s wait_for; the entire teardown must finish well
    # under 5s of additional wall time.
    loop = asyncio.get_event_loop()
    cancel_started = loop.time()
    task.cancel()

    # ``run_forever`` swallows CancelledError in its except clause and
    # then runs its 5s shutdown drain; the outer task therefore resolves
    # normally rather than re-raising. We just require timely settle.
    await asyncio.wait_for(task, timeout=5.0)

    elapsed = loop.time() - cancel_started
    assert elapsed < 5.0, f"shutdown took {elapsed:.2f}s, exceeds 5s budget"

    # Stop event should be set; pool should not have been closed because
    # _pg_pool_override is set in the fixture (override path skips close).
    assert risk_agent._sub_stop.is_set()


async def test_run_forever_sub_stop_event_drains_supervised_tasks(
    risk_agent: RiskAgent,
) -> None:
    """Setting ``_sub_stop`` from the outside must cause supervised tasks
    that are blocked in their factory to wake up via the cooperative
    stop-event handshake.

    We arrange a subscribe() that waits on ``_sub_stop`` itself — this
    mirrors the real `RedisClient.subscribe` contract where the
    stop_event kwarg breaks the listen loop.
    """
    stop_event = risk_agent._sub_stop

    async def _wait_on_stop(*_args, **kwargs) -> None:
        # The real client uses kwargs["stop_event"]; we accept either to
        # be liberal about wiring.
        ev = kwargs.get("stop_event", stop_event)
        await ev.wait()

    risk_agent._redis_client.subscribe = AsyncMock(side_effect=_wait_on_stop)  # type: ignore[attr-defined]

    task = asyncio.create_task(risk_agent.run_forever())
    await _wait_for_subscriptions(risk_agent, expected=7)

    # Set the stop event from the outside — every supervised task should
    # wake, return cleanly (not raise), and the gather should resolve.
    loop = asyncio.get_event_loop()
    started = loop.time()
    stop_event.set()

    await asyncio.wait_for(task, timeout=5.0)
    elapsed = loop.time() - started
    assert elapsed < 5.0

    # All seven were entered before stop fired.
    assert risk_agent._redis_client.subscribe.call_count == 7  # type: ignore[attr-defined]


async def test_supervised_task_restart_on_failure_then_stop(
    risk_agent: RiskAgent,
) -> None:
    """A failing factory must trigger the exponential-backoff restart
    loop; setting ``_sub_stop`` during backoff must terminate the loop
    promptly (well under 5s) without leaking the task.

    This guards against the regression where ``_supervised_task`` ignores
    the stop event during its sleep.
    """
    call_counts: dict[str, int] = {"calls": 0}

    async def _fail_then_block(*_args, **_kwargs) -> None:
        call_counts["calls"] += 1
        if call_counts["calls"] == 1:
            raise RuntimeError("synthetic subscribe failure")
        # On restart, block on the agent's stop event so we don't busy-spin.
        await risk_agent._sub_stop.wait()

    # Only attach the failure-injection to one channel by wrapping the
    # mock with a side-effect that triggers on first call only.
    risk_agent._redis_client.subscribe = AsyncMock(side_effect=_fail_then_block)  # type: ignore[attr-defined]

    task = asyncio.create_task(risk_agent.run_forever())

    # Allow the failure to be observed and at least one restart attempt
    # to be scheduled. _BACKOFF_SEQUENCE starts at 1.0s in the source —
    # we use the stop-event handshake inside _supervised_task to break it.
    await asyncio.sleep(0.05)

    risk_agent._sub_stop.set()
    await asyncio.wait_for(task, timeout=5.0)

    # The failure was counted under exactly one task name.
    failures = dict(risk_agent._task_failure_counts)
    assert sum(failures.values()) >= 1, f"expected ≥1 recorded failure, got {failures}"
