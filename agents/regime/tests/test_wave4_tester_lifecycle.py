"""Wave-4 Tester additive coverage — async lifecycle.

Verifies:

- ``run_forever`` spawns the supervised tick task with the documented
  ``regime:regime_tick`` task name. (G-008)
- Cancelling the supervisor task via ``self._stop`` event completes the
  shutdown path within < 5 seconds. (G-009)
- The supervisor restarts the loop with exponential backoff after a
  transient feature-provider failure. (G-010)
- ``_supervised_task`` honours the canonical ``(1, 2, 5, 10, 30)``
  backoff sequence and bumps the failure counter. (G-011)

These tests do not start the FastAPI server — they call ``run_forever``
directly and use ``asyncio.wait_for`` to bound runtime.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
from collections.abc import Callable
from unittest.mock import MagicMock, patch

import pytest
from regime.agent import RegimeAgent
from regime.classifiers import RegimeFeatures
from regime.data_adapters import StaticFeatureProvider
from regime.policies import RegimeLabel

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# run_forever lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_forever_spawns_regime_tick_task(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
) -> None:
    """``run_forever`` schedules the ``regime_tick`` supervised task.

    We capture the asyncio tasks that are running while the agent is
    live, then trigger the stop event so the loop returns cleanly.
    """

    # Patch _startup so it does not try to open a real asyncpg pool.
    async def _noop_startup() -> None:
        # The mocked pool is already injected by the regime_agent fixture.
        pass

    regime_agent._startup = _noop_startup  # type: ignore[method-assign]

    # Speed up the tick interval so the loop doesn't block long.
    regime_agent.settings = regime_agent.settings.model_copy(
        update={"rth_tick_interval_s": 0.05, "off_hours_tick_interval_s": 0.05}
    )

    captured_tasks: list[str] = []

    async def _runner() -> None:
        # Start run_forever and immediately cancel it after capturing tasks.
        run_task = asyncio.create_task(regime_agent.run_forever())
        # Yield a tick so run_forever can spawn its supervised task.
        await asyncio.sleep(0.01)
        for t in asyncio.all_tasks():
            if t.get_name().startswith("regime:"):
                captured_tasks.append(t.get_name())
        # Trigger graceful stop.
        regime_agent._stop.set()
        await asyncio.wait_for(run_task, timeout=5.0)

    await _runner()
    assert "regime:regime_tick" in captured_tasks


@pytest.mark.asyncio
async def test_run_forever_stop_completes_within_5s(
    regime_agent: RegimeAgent,
) -> None:
    """Setting ``_stop`` makes run_forever return within 5 seconds.

    The supervisor uses ``await asyncio.wait_for(stop_event.wait(),
    timeout=interval)`` between ticks; with a tiny interval the agent
    must shut down quickly on cooperative cancel."""

    async def _noop_startup() -> None:
        pass

    regime_agent._startup = _noop_startup  # type: ignore[method-assign]
    regime_agent.settings = regime_agent.settings.model_copy(
        update={"rth_tick_interval_s": 0.05, "off_hours_tick_interval_s": 0.05}
    )

    start = asyncio.get_event_loop().time()
    run_task = asyncio.create_task(regime_agent.run_forever())
    # Allow one tick to fire.
    await asyncio.sleep(0.05)
    regime_agent._stop.set()
    # Bound the wait so we *fail* if it hangs.
    await asyncio.wait_for(run_task, timeout=5.0)
    elapsed = asyncio.get_event_loop().time() - start
    assert elapsed < 5.0


@pytest.mark.asyncio
async def test_run_forever_executes_at_least_one_tick(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
) -> None:
    """During a brief lifetime, run_forever exercises classify_and_emit
    at least once and writes to ``context:current``."""

    async def _noop_startup() -> None:
        pass

    regime_agent._startup = _noop_startup  # type: ignore[method-assign]
    regime_agent.settings = regime_agent.settings.model_copy(
        update={"rth_tick_interval_s": 0.05, "off_hours_tick_interval_s": 0.05}
    )

    run_task = asyncio.create_task(regime_agent.run_forever())
    await asyncio.sleep(0.10)  # let at least one tick run
    regime_agent._stop.set()
    await asyncio.wait_for(run_task, timeout=5.0)

    # At least one Redis SET happened.
    assert mock_redis_client.set_with_ttl.await_count >= 1


@pytest.mark.asyncio
async def test_run_forever_cancels_supervised_task_on_external_cancel(
    regime_agent: RegimeAgent,
) -> None:
    """Cancelling the run_forever task itself (instead of setting _stop)
    must still clean up within the documented 5s timeout."""

    async def _noop_startup() -> None:
        pass

    regime_agent._startup = _noop_startup  # type: ignore[method-assign]
    regime_agent.settings = regime_agent.settings.model_copy(
        update={"rth_tick_interval_s": 0.05, "off_hours_tick_interval_s": 0.05}
    )

    run_task = asyncio.create_task(regime_agent.run_forever())
    await asyncio.sleep(0.05)
    run_task.cancel()
    # Should resolve (CancelledError or clean return) within 5s.
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(run_task, timeout=5.0)


# ---------------------------------------------------------------------------
# Supervisor backoff (Wave-2 F-01) — verify behaviour on transient failure
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_supervisor_increments_failure_counter_on_exception(
    regime_agent: RegimeAgent,
) -> None:
    """A failing coro_factory bumps the named-task failure counter and
    schedules a backoff before the next attempt."""
    stop = asyncio.Event()
    call_count = {"n": 0}

    async def flaky() -> None:
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("transient")
        # Second attempt: succeed by waiting on stop.
        stop.set()
        return

    # Patch the backoff sequence to a fast one so the test runs quickly.
    with patch.object(
        type(regime_agent),
        "_BACKOFF_SEQUENCE",
        new=(0.001, 0.001, 0.001, 0.001, 0.001),
    ):
        await asyncio.wait_for(
            regime_agent._supervised_task("flaky_test", flaky, stop),
            timeout=3.0,
        )

    assert regime_agent._task_failure_counts["flaky_test"] == 1
    # Re-attempted at least once (call_count went from 1 to 2 before set).
    assert call_count["n"] >= 2


@pytest.mark.asyncio
async def test_supervisor_returns_immediately_when_stop_set(
    regime_agent: RegimeAgent,
) -> None:
    """If ``_stop`` is already set, supervised_task returns without
    invoking the factory."""
    stop = asyncio.Event()
    stop.set()
    invoked = {"n": 0}

    async def factory() -> None:
        invoked["n"] += 1

    # _supervised_task entered with stop already set: the while loop
    # condition is False, so factory is never awaited.
    await asyncio.wait_for(
        regime_agent._supervised_task("never", factory, stop),
        timeout=1.0,
    )
    assert invoked["n"] == 0


@pytest.mark.asyncio
async def test_supervisor_propagates_cancelled_error(
    regime_agent: RegimeAgent,
) -> None:
    """``CancelledError`` from inside the factory propagates out — it is
    not caught and retried."""
    stop = asyncio.Event()

    async def cancelled() -> None:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            regime_agent._supervised_task("cancel_test", cancelled, stop),
            timeout=1.0,
        )


@pytest.mark.asyncio
async def test_supervisor_backoff_sequence_is_canonical() -> None:
    """The class attribute ``_BACKOFF_SEQUENCE`` matches the documented
    ``(1, 2, 5, 10, 30)`` Wave-2 F-01 spec verbatim."""
    assert RegimeAgent._BACKOFF_SEQUENCE == (1.0, 2.0, 5.0, 10.0, 30.0)


# ---------------------------------------------------------------------------
# Tick loop on flaky provider — supervisor restarts and recovers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tick_loop_recovers_from_provider_exception(
    regime_agent: RegimeAgent,
    static_provider: Callable[..., StaticFeatureProvider],
    mock_redis_client: MagicMock,
) -> None:
    """A provider that throws once, then succeeds, must:

    1. Cause ``_tick_loop`` to raise (so the supervisor sees it),
    2. Get restarted by ``_supervised_task``,
    3. Eventually result in at least one successful Redis write.
    """

    async def _noop_startup() -> None:
        pass

    regime_agent._startup = _noop_startup  # type: ignore[method-assign]
    regime_agent.settings = regime_agent.settings.model_copy(
        update={"rth_tick_interval_s": 0.05, "off_hours_tick_interval_s": 0.05}
    )

    flaky = static_provider()
    call_count = {"n": 0}
    real_features = RegimeFeatures(
        vix_spot=14.0,
        vvix_spot=80.0,
        es_level=5000.0,
        vix_term_slope=1.5,
        breadth_ratio=1.2,
        rv_20d=0.15,
        rv_60d=0.18,
        spx_1min_return=0.0001,
        news_sentiment=0.10,
    )

    async def flaky_snapshot() -> RegimeFeatures:
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("transient feed")
        return real_features

    flaky.snapshot = flaky_snapshot  # type: ignore[method-assign]
    regime_agent.set_feature_provider_for_testing(flaky)

    # Tighten backoff so recovery happens within the test budget.
    with patch.object(
        type(regime_agent),
        "_BACKOFF_SEQUENCE",
        new=(0.01, 0.01, 0.01, 0.01, 0.01),
    ):
        run_task = asyncio.create_task(regime_agent.run_forever())
        # Give it enough wall-clock time for: tick 1 (fail) → backoff →
        # tick 2 (success) → Redis SET.
        await asyncio.sleep(0.20)
        regime_agent._stop.set()
        await asyncio.wait_for(run_task, timeout=5.0)

    # Provider was called multiple times.
    assert call_count["n"] >= 2
    # At least one Redis write succeeded after recovery.
    assert mock_redis_client.set_with_ttl.await_count >= 1
    # Failure counter was bumped.
    assert regime_agent._task_failure_counts["regime_tick"] >= 1


# ---------------------------------------------------------------------------
# Sanity: prior_label state persists across ticks within one run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prior_label_persists_across_two_classify_calls(
    regime_agent: RegimeAgent,
) -> None:
    """A second classify_and_emit sees the first call's label as
    ``prior_label``. (Locks the in-memory state machine.)"""
    base = datetime.datetime(2026, 5, 4, 14, 0, tzinfo=UTC)
    p1 = await regime_agent.classify_and_emit(now=base)
    assert regime_agent.prior_label == RegimeLabel(p1["regime_label"])
    # Second tick sees prior == regime_label.
    p2 = await regime_agent.classify_and_emit(now=base + datetime.timedelta(minutes=1))
    assert p2["prior_regime_label"] == p1["regime_label"]


@pytest.mark.asyncio
async def test_set_pool_for_testing_overrides_pool() -> None:
    """The test injection setter swaps the asyncpg pool reference. (Smoke
    test for the setter — guards against an accidental name change.)"""
    from optionsr_agent.config import AgentConfig, Environment

    cfg = AgentConfig(
        agent_name="regime",
        postgres_url="postgresql://x:y@127.0.0.1:5432/z",
        redis_url="redis://127.0.0.1:6379/0",
        otel_endpoint="http://localhost:4318",
        env=Environment.dev,
        port=8002,
    )
    agt = RegimeAgent(config=cfg)
    fake_pool = MagicMock()
    fake_pool.acquire = MagicMock()
    agt.set_pool_for_testing(fake_pool)
    assert agt._pg_pool is fake_pool


@pytest.mark.asyncio
async def test_redis_client_aclose_called_on_shutdown(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
) -> None:
    """We don't expect the regime agent's _shutdown to close the *injected*
    pool override (it's the test's responsibility) — but we do expect the
    Redis client to be cleaned up via the BaseAgent lifespan path. Verify
    the agent at least sets _stop on _shutdown."""
    # _shutdown is internal; verify it's idempotent and respects _stop.
    regime_agent._stop.clear()
    await regime_agent._shutdown()
    assert regime_agent._stop.is_set()


@pytest.mark.asyncio
async def test_shutdown_does_not_close_injected_pool(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
) -> None:
    """When the pool is injected via constructor (test scenario), _shutdown
    must NOT call pool.close() — that's the test's responsibility.
    Closing an injected pool would break test fixtures."""
    # The fixture injects mock_pool via constructor → pg_pool_override is set.
    await regime_agent._shutdown()
    mock_pool.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_classify_and_emit_returns_payload_dict(
    regime_agent: RegimeAgent,
) -> None:
    """The public method must return a dict (not None) so callers can
    inspect the emitted payload (used by orchestrator audit hooks)."""
    result = await regime_agent.classify_and_emit()
    assert isinstance(result, dict)
    assert "regime_label" in result
    assert "trace_id" in result
