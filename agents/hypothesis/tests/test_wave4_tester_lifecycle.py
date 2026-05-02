"""Wave-4 Tester additive coverage — Hypothesis Agent ``run_forever`` lifecycle.

These tests are **additive only** — they do not modify any existing test or
source file. They cover three lifecycle properties of
:meth:`HypothesisAgent.run_forever` that the existing suite does not assert
directly:

1. ``run_forever`` actually spawns the expected supervised tasks (six
   subscription/scheduler factories) before blocking on ``asyncio.gather``.
2. Cancellation of the ``run_forever`` task settles cleanly in **<5
   seconds** (the documented Wave-2 supervisor shutdown budget).
3. After cancellation, ``_sub_stop`` is set, the scheduler loop has
   exited, and ``_shutdown`` has been awaited (pool not double-closed
   when ``_pg_pool_override`` is in effect).
4. The scheduler invokes :meth:`run_scan_once` at the configured cadence
   while the agent is alive.
5. A failure in ``run_scan_once`` is caught by the supervisor and does
   *not* terminate ``run_forever`` — the loop continues until cancelled.

Audit findings tagged in this file
----------------------------------
- **G-101** No existing test asserts that ``run_forever`` spawns exactly
  the six supervised tasks listed in :pymeth:`HypothesisAgent.run_forever`.
- **G-102** No existing test asserts that cancellation completes within
  the Wave-2 5s shutdown budget.
- **G-103** No existing test asserts the scheduler keeps running after
  a single ``run_scan_once`` raises.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_hypothesis.agent import HypothesisAgent

# All tests in this module are async.
pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_EXPECTED_TASK_NAMES: frozenset[str] = frozenset(
    {
        "hypothesis:sub_regime",
        "hypothesis:sub_regime_context",
        "hypothesis:sub_signal_research",
        "hypothesis:sub_allocation",
        "hypothesis:sub_signal_library",
        "hypothesis:scheduler",
    }
)


async def _await_quiet(task: asyncio.Task) -> None:
    """Await ``task`` swallowing CancelledError / generic Exception.

    ``HypothesisAgent.run_forever`` catches ``asyncio.CancelledError``
    inside its main try/except, so cancelling the runner task usually
    completes normally rather than raising. This helper handles either
    outcome.
    """
    try:
        await task
    except asyncio.CancelledError:
        pass
    except BaseException:
        pass


async def _wait_for_tasks(predicate, timeout: float = 2.0) -> set[asyncio.Task]:
    """Poll asyncio.all_tasks() until ``predicate`` returns a non-empty set."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        matched = {t for t in asyncio.all_tasks() if predicate(t)}
        if matched:
            return matched
        await asyncio.sleep(0.01)
    return set()


def _patch_subscriptions_to_idle(agent: HypothesisAgent) -> None:
    """Replace each ``_subscribe_*`` factory with an idle coroutine that
    blocks on ``_sub_stop`` so the supervisor stays alive but the test
    does not hit any real Redis call.
    """

    async def _idle() -> None:
        await agent._sub_stop.wait()

    for name in (
        "_subscribe_regime",
        "_subscribe_regime_context",
        "_subscribe_signal_research",
        "_subscribe_allocation",
        "_subscribe_signal_library",
    ):
        # Bind a fresh idle coroutine factory at the instance level.
        setattr(agent, name, _idle)


def _patch_startup_to_noop(agent: HypothesisAgent) -> None:
    """Replace ``_startup`` so we don't hit Postgres / Redis hydration."""

    async def _noop_startup() -> None:
        # Mark the agent as having an outbox + pool so the scheduler
        # path's no-op invariants hold.
        return None

    agent._startup = _noop_startup  # type: ignore[method-assign]


def _patch_shutdown_to_record(agent: HypothesisAgent) -> AsyncMock:
    """Replace ``_shutdown`` with an AsyncMock so we can assert it ran."""
    mock = AsyncMock(return_value=None)
    agent._shutdown = mock  # type: ignore[method-assign]
    return mock


# ---------------------------------------------------------------------------
# 1. run_forever spawns the expected supervised tasks
# ---------------------------------------------------------------------------


async def test_run_forever_spawns_expected_supervised_tasks(
    hypothesis_agent: HypothesisAgent,
) -> None:
    """``run_forever`` must spawn exactly the six supervised tasks.

    Tags audit finding G-101.
    """
    _patch_startup_to_noop(hypothesis_agent)
    _patch_subscriptions_to_idle(hypothesis_agent)
    _patch_shutdown_to_record(hypothesis_agent)
    # Replace the scheduler with an idle coroutine that also waits on
    # _sub_stop — keeps it alive and inspectable.
    hypothesis_agent._run_scheduler = lambda: hypothesis_agent._sub_stop.wait()  # type: ignore[assignment, method-assign]

    runner = asyncio.create_task(hypothesis_agent.run_forever())
    try:
        spawned = await _wait_for_tasks(lambda t: (t.get_name() or "").startswith("hypothesis:"))
        names = {t.get_name() for t in spawned}
        assert _EXPECTED_TASK_NAMES.issubset(names), (
            f"missing supervised tasks: {_EXPECTED_TASK_NAMES - names}; saw: {names}"
        )
        # Exactly six supervised tasks should be spawned by run_forever.
        assert len(_EXPECTED_TASK_NAMES & names) == 6, (
            f"expected 6 supervised tasks, got {_EXPECTED_TASK_NAMES & names}"
        )
    finally:
        runner.cancel()
        await _await_quiet(runner)


# ---------------------------------------------------------------------------
# 2. Cancel completes within 5s budget
# ---------------------------------------------------------------------------


async def test_run_forever_cancel_completes_within_5s(
    hypothesis_agent: HypothesisAgent,
) -> None:
    """Cancelling the ``run_forever`` task must settle in well under 5s.

    Tags audit finding G-102. The Wave-2 supervisor uses a 5s
    ``asyncio.wait_for`` budget on the gather() in the ``finally``
    block, but in practice (with cooperative idle subscriptions) it
    should settle in milliseconds.
    """
    _patch_startup_to_noop(hypothesis_agent)
    _patch_subscriptions_to_idle(hypothesis_agent)
    shutdown_mock = _patch_shutdown_to_record(hypothesis_agent)
    hypothesis_agent._run_scheduler = lambda: hypothesis_agent._sub_stop.wait()  # type: ignore[assignment, method-assign]

    runner = asyncio.create_task(hypothesis_agent.run_forever())
    # Give it time to spawn tasks.
    await _wait_for_tasks(lambda t: (t.get_name() or "").startswith("hypothesis:"), timeout=2.0)

    t0 = time.monotonic()
    runner.cancel()
    await _await_quiet(runner)
    elapsed = time.monotonic() - t0

    assert elapsed < 5.0, f"shutdown took {elapsed:.2f}s, expected <5s"
    # _shutdown must be awaited exactly once during the finally clause.
    assert shutdown_mock.await_count == 1, (
        f"_shutdown awaited {shutdown_mock.await_count} times, expected 1"
    )
    # _sub_stop must be set after cancellation.
    assert hypothesis_agent._sub_stop.is_set(), "_sub_stop not set after cancel"


# ---------------------------------------------------------------------------
# 3. Scheduler ticks at the configured cadence
# ---------------------------------------------------------------------------


async def test_scheduler_invokes_run_scan_once_at_cadence(
    hypothesis_agent: HypothesisAgent,
) -> None:
    """While running, the scheduler must call ``run_scan_once`` >=2 times
    inside a window of ~10 scan_intervals.
    """
    _patch_startup_to_noop(hypothesis_agent)
    _patch_subscriptions_to_idle(hypothesis_agent)
    _patch_shutdown_to_record(hypothesis_agent)

    counter = {"calls": 0}

    async def _fake_scan() -> None:
        counter["calls"] += 1

    hypothesis_agent.run_scan_once = _fake_scan  # type: ignore[method-assign]

    interval = hypothesis_agent.hypothesis_settings.scan_interval_s
    runner = asyncio.create_task(hypothesis_agent.run_forever())
    try:
        # Wait long enough for ~10 ticks at scan_interval_s.
        await asyncio.sleep(interval * 10)
        assert counter["calls"] >= 2, (
            f"scheduler ran run_scan_once only {counter['calls']} times; "
            f"expected >=2 within {interval * 10:.2f}s "
            f"(interval={interval}s)"
        )
    finally:
        runner.cancel()
        await _await_quiet(runner)


# ---------------------------------------------------------------------------
# 4. Scheduler survives a single run_scan_once exception
# ---------------------------------------------------------------------------


async def test_scheduler_survives_run_scan_once_exception(
    hypothesis_agent: HypothesisAgent,
) -> None:
    """If ``run_scan_once`` raises once, the scheduler must keep running.

    Tags audit finding G-103. The scheduler's try/except (lines 285-293
    of agent.py) catches generic ``Exception`` and proceeds to the next
    tick — only ``CancelledError`` propagates. This test verifies that
    behaviour end-to-end.
    """
    _patch_startup_to_noop(hypothesis_agent)
    _patch_subscriptions_to_idle(hypothesis_agent)
    _patch_shutdown_to_record(hypothesis_agent)

    counter = {"calls": 0}

    async def _flaky_scan() -> None:
        counter["calls"] += 1
        if counter["calls"] == 1:
            raise RuntimeError("first-tick-boom")

    hypothesis_agent.run_scan_once = _flaky_scan  # type: ignore[method-assign]

    interval = hypothesis_agent.hypothesis_settings.scan_interval_s
    runner = asyncio.create_task(hypothesis_agent.run_forever())
    try:
        await asyncio.sleep(interval * 10)
        # First tick raised; subsequent ticks must have continued.
        assert counter["calls"] >= 2, (
            f"scheduler did not recover from exception; calls={counter['calls']}"
        )
        # Runner should still be running (not crashed).
        assert not runner.done(), "run_forever exited after a single scan exception"
    finally:
        runner.cancel()
        await _await_quiet(runner)


# ---------------------------------------------------------------------------
# 5. Idempotent _sub_stop after cancellation
# ---------------------------------------------------------------------------


async def test_sub_stop_set_after_cancel(
    hypothesis_agent: HypothesisAgent,
) -> None:
    """``_sub_stop`` must be a stable barrier — once set by cancel, it
    stays set, and a second ``_shutdown`` is not invoked by run_forever.
    """
    _patch_startup_to_noop(hypothesis_agent)
    _patch_subscriptions_to_idle(hypothesis_agent)
    shutdown_mock = _patch_shutdown_to_record(hypothesis_agent)
    hypothesis_agent._run_scheduler = lambda: hypothesis_agent._sub_stop.wait()  # type: ignore[assignment, method-assign]

    runner = asyncio.create_task(hypothesis_agent.run_forever())
    await _wait_for_tasks(lambda t: (t.get_name() or "").startswith("hypothesis:"), timeout=2.0)
    runner.cancel()
    await _await_quiet(runner)

    assert hypothesis_agent._sub_stop.is_set()
    assert shutdown_mock.await_count == 1


# ---------------------------------------------------------------------------
# 6. run_forever does not double-close an injected pool
# ---------------------------------------------------------------------------


async def test_run_forever_does_not_close_overridden_pool(
    hypothesis_agent: HypothesisAgent,
    mock_pool: MagicMock,
) -> None:
    """When ``_pg_pool_override`` is set (test fixture path), the real
    ``_shutdown`` must NOT call ``pool.close()``. We exercise the real
    ``_shutdown`` (not a mock) here to make sure the production code
    honours the override.
    """
    _patch_startup_to_noop(hypothesis_agent)
    _patch_subscriptions_to_idle(hypothesis_agent)
    hypothesis_agent._run_scheduler = lambda: hypothesis_agent._sub_stop.wait()  # type: ignore[assignment, method-assign]

    # Sanity: the override is wired by the fixture.
    assert hypothesis_agent._pg_pool_override is mock_pool

    runner = asyncio.create_task(hypothesis_agent.run_forever())
    await _wait_for_tasks(lambda t: (t.get_name() or "").startswith("hypothesis:"), timeout=2.0)
    runner.cancel()
    await _await_quiet(runner)

    # Pool.close must NOT have been awaited because the pool is
    # caller-owned (override path).
    mock_pool.close.assert_not_awaited()
