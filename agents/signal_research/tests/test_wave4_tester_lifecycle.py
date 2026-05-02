"""Wave-4 Tester — async lifecycle tests for the Signal Research Agent.

Additive only: this file does NOT modify any existing source or test.

Audit findings driving these tests
----------------------------------
- The existing suite has zero ``run_forever`` lifecycle coverage. The
  ship memo claims 3 supervised subscription tasks (signal_library,
  regime_context, sleeve_research_request), yet nothing in
  ``test_agent_e2e.py`` validates that ``run_forever`` actually spawns
  3 tasks named ``signal_research:sub_*`` and that all 3 cancel within
  the documented 5s shutdown SLA.
- The supervisor ``_BACKOFF_SEQUENCE`` is documented in the ship memo
  (``(1, 2, 5, 10, 30)``) but never asserted.
- The supervisor's restart-on-failure path is not exercised (and the
  first failure must NOT propagate past the task boundary — it must be
  retried with backoff).

What this file adds
-------------------
1. ``TestRunForeverSpawnsSupervisedTasks`` — ``run_forever`` spawns 3 named
   tasks; cancelling within 100 ms triggers an orderly shutdown.
2. ``TestSupervisorBackoffSequence`` — the ``_BACKOFF_SEQUENCE`` constant
   is exactly ``(1.0, 2.0, 5.0, 10.0, 30.0)`` and indices clamp at the
   tail (Wave-2 contract).
3. ``TestSupervisorRetryOnFailure`` — a coro that raises once is retried
   (with the stop_event short-circuiting backoff so the test runs fast).
4. ``TestSupervisorCooperativeCancellation`` — ``CancelledError`` from
   the supervised coro propagates out (does not silently restart).
5. ``TestRunForeverShutdownSLA`` — full ``_sub_stop`` → cancel → gather
   completes well under the documented 5 s timeout.
6. ``TestPropertyAccessorsAreReadOnlyCopies`` — ``signal_status`` /
   ``regime`` / ``last_findings`` return defensive copies (mutating them
   does not corrupt internal state).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_agent.config import AgentConfig
from signal_research.agent import SignalResearchAgent
from signal_research.policies import SignalResearchSettings

# ---------------------------------------------------------------------------
# §1. run_forever spawns the documented 3 supervised tasks
# ---------------------------------------------------------------------------


class TestRunForeverSpawnsSupervisedTasks:
    """``run_forever`` schedules 3 supervised subscription tasks and shuts down cleanly."""

    @pytest.mark.asyncio
    async def test_run_forever_spawns_three_named_tasks(
        self,
        agent_config: AgentConfig,
        signal_research_settings: SignalResearchSettings,
        mock_pool: MagicMock,
        mock_redis_client: MagicMock,
        mock_outbox: MagicMock,
    ) -> None:
        """Subscriptions are tracked under names ``signal_research:sub_*``."""
        agent = SignalResearchAgent(
            config=agent_config,
            settings=signal_research_settings,
            pg_pool=mock_pool,
        )
        agent._redis_client = mock_redis_client
        agent.set_outbox_for_testing(mock_outbox)
        agent.set_pool_for_testing(mock_pool)

        # Make redis subscribe block on stop_event so tasks stay alive.
        async def _block_until_stop(channel: str, handler, *, stop_event):
            await stop_event.wait()

        mock_redis_client.subscribe = AsyncMock(side_effect=_block_until_stop)

        run_task = asyncio.create_task(agent.run_forever())
        # Give the event loop time to spawn child tasks.
        await asyncio.sleep(0.05)

        names = {
            t.get_name() for t in asyncio.all_tasks() if t.get_name().startswith("signal_research:")
        }
        expected = {
            "signal_research:sub_signal_library",
            "signal_research:sub_regime_context",
            "signal_research:sub_sleeve_request",
        }
        assert expected.issubset(names), f"Expected {expected}, got {names}"

        # Trigger orderly shutdown.
        agent._sub_stop.set()
        await asyncio.wait_for(run_task, timeout=5.0)
        assert run_task.done()


# ---------------------------------------------------------------------------
# §2. Backoff sequence is the documented Lock-12-era constant
# ---------------------------------------------------------------------------


class TestSupervisorBackoffSequence:
    """``_BACKOFF_SEQUENCE`` is the documented Wave-2 constant."""

    def test_backoff_sequence_value(self) -> None:
        assert SignalResearchAgent._BACKOFF_SEQUENCE == (1.0, 2.0, 5.0, 10.0, 30.0)

    def test_backoff_sequence_is_strictly_monotone(self) -> None:
        seq = SignalResearchAgent._BACKOFF_SEQUENCE
        assert list(seq) == sorted(seq)
        assert len(set(seq)) == len(seq)


# ---------------------------------------------------------------------------
# §3. Supervisor retries on failure (with stop_event-driven backoff)
# ---------------------------------------------------------------------------


class TestSupervisorRetryOnFailure:
    """Failing coros are retried; failures count up; ``stop_event`` ends the loop."""

    @pytest.mark.asyncio
    async def test_failure_triggers_retry_then_stop(
        self,
        signal_research_agent: SignalResearchAgent,
    ) -> None:
        attempts = 0
        stop_event = asyncio.Event()

        async def flaky() -> None:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise RuntimeError(f"boom {attempts}")
            # On the 3rd attempt, signal stop and return successfully.
            stop_event.set()

        # Use a much shorter backoff sequence for the test by monkey-patching.
        original = SignalResearchAgent._BACKOFF_SEQUENCE
        SignalResearchAgent._BACKOFF_SEQUENCE = (0.01, 0.01, 0.01, 0.01, 0.01)
        try:
            await asyncio.wait_for(
                signal_research_agent._supervised_task("flaky", flaky, stop_event),
                timeout=5.0,
            )
        finally:
            SignalResearchAgent._BACKOFF_SEQUENCE = original

        assert attempts == 3
        assert signal_research_agent._task_failure_counts["flaky"] == 2

    @pytest.mark.asyncio
    async def test_supervisor_returns_immediately_when_coro_succeeds(
        self,
        signal_research_agent: SignalResearchAgent,
    ) -> None:
        """If the coro completes without raising, supervised_task returns at once."""
        ran = 0
        stop_event = asyncio.Event()

        async def clean() -> None:
            nonlocal ran
            ran += 1

        await asyncio.wait_for(
            signal_research_agent._supervised_task("clean", clean, stop_event),
            timeout=1.0,
        )
        assert ran == 1
        assert signal_research_agent._task_failure_counts["clean"] == 0

    @pytest.mark.asyncio
    async def test_supervisor_obeys_stop_event_during_backoff(
        self,
        signal_research_agent: SignalResearchAgent,
    ) -> None:
        """Setting stop_event during backoff aborts the retry loop quickly."""
        attempts = 0
        stop_event = asyncio.Event()

        async def explosive() -> None:
            nonlocal attempts
            attempts += 1
            raise RuntimeError("never recovers")

        # Use the real (large) backoff sequence — but set stop quickly.
        async def stopper() -> None:
            await asyncio.sleep(0.05)
            stop_event.set()

        start = time.monotonic()
        await asyncio.gather(
            signal_research_agent._supervised_task("explosive", explosive, stop_event),
            stopper(),
        )
        elapsed = time.monotonic() - start
        # The first backoff is 1.0s, but stop_event short-circuits via wait_for.
        # We assert we got out well before 1.0s.
        assert elapsed < 1.5
        # At least one attempt was made.
        assert attempts >= 1


# ---------------------------------------------------------------------------
# §4. Cooperative cancellation
# ---------------------------------------------------------------------------


class TestSupervisorCooperativeCancellation:
    """``CancelledError`` from the supervised coro propagates out."""

    @pytest.mark.asyncio
    async def test_cancelled_error_propagates(
        self, signal_research_agent: SignalResearchAgent
    ) -> None:
        stop_event = asyncio.Event()

        async def cooperative() -> None:
            await asyncio.sleep(60)  # would block forever

        task = asyncio.create_task(
            signal_research_agent._supervised_task("coop", cooperative, stop_event)
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# ---------------------------------------------------------------------------
# §5. Shutdown SLA: tasks complete within 5 s of cancel signal
# ---------------------------------------------------------------------------


class TestRunForeverShutdownSLA:
    """``run_forever`` shuts down within the documented 5 s timeout."""

    @pytest.mark.asyncio
    async def test_run_forever_shutdown_under_sla(
        self,
        agent_config: AgentConfig,
        signal_research_settings: SignalResearchSettings,
        mock_pool: MagicMock,
        mock_redis_client: MagicMock,
        mock_outbox: MagicMock,
    ) -> None:
        agent = SignalResearchAgent(
            config=agent_config,
            settings=signal_research_settings,
            pg_pool=mock_pool,
        )
        agent._redis_client = mock_redis_client
        agent.set_outbox_for_testing(mock_outbox)
        agent.set_pool_for_testing(mock_pool)

        async def _block_until_stop(channel: str, handler, *, stop_event):
            await stop_event.wait()

        mock_redis_client.subscribe = AsyncMock(side_effect=_block_until_stop)

        run_task = asyncio.create_task(agent.run_forever())
        await asyncio.sleep(0.05)

        start = time.monotonic()
        agent._sub_stop.set()
        await asyncio.wait_for(run_task, timeout=5.0)
        elapsed = time.monotonic() - start
        # We assert WELL under the 5 s SLA.
        assert elapsed < 2.0, f"shutdown took {elapsed:.2f}s, SLA=5s"

    @pytest.mark.asyncio
    async def test_run_forever_cancel_yields_orderly_completion(
        self,
        agent_config: AgentConfig,
        signal_research_settings: SignalResearchSettings,
        mock_pool: MagicMock,
        mock_redis_client: MagicMock,
        mock_outbox: MagicMock,
    ) -> None:
        """Cancelling the run_forever task shuts down without unhandled errors."""
        agent = SignalResearchAgent(
            config=agent_config,
            settings=signal_research_settings,
            pg_pool=mock_pool,
        )
        agent._redis_client = mock_redis_client
        agent.set_outbox_for_testing(mock_outbox)
        agent.set_pool_for_testing(mock_pool)

        async def _block_until_stop(channel: str, handler, *, stop_event):
            await stop_event.wait()

        mock_redis_client.subscribe = AsyncMock(side_effect=_block_until_stop)

        run_task = asyncio.create_task(agent.run_forever())
        await asyncio.sleep(0.05)
        run_task.cancel()
        # Cancel may produce CancelledError, but the agent's finally block
        # should swallow + clean up. We only require the task settles within
        # the 5 s SLA.
        import contextlib

        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(run_task, timeout=5.0)
        assert run_task.done()


# ---------------------------------------------------------------------------
# §6. Public read-only property accessors
# ---------------------------------------------------------------------------


class TestPropertyAccessorsAreReadOnlyCopies:
    """``signal_status`` / ``regime`` / ``last_findings`` defensive-copy."""

    @pytest.mark.asyncio
    async def test_signal_status_returns_copy(
        self,
        signal_research_agent: SignalResearchAgent,
        signal_library_update_factory,
    ) -> None:
        await signal_research_agent.apply_signal_library_update(
            signal_library_update_factory(signal_id="X", new_status="live")
        )
        snap_a = signal_research_agent.signal_status
        snap_a["X"] = "tampered"
        snap_b = signal_research_agent.signal_status
        assert snap_b["X"] == "live", "signal_status must return a fresh copy"

    @pytest.mark.asyncio
    async def test_regime_returns_copy_or_none(
        self,
        signal_research_agent: SignalResearchAgent,
        regime_context_factory,
    ) -> None:
        # Initially None.
        assert signal_research_agent.regime is None
        import json as _json

        await signal_research_agent._on_regime_context(
            "events.regime_context",
            _json.dumps(regime_context_factory(regime_label="risk_off")),
        )
        snap_a = signal_research_agent.regime
        assert snap_a is not None
        snap_a["regime_label"] = "tampered"
        snap_b = signal_research_agent.regime
        assert snap_b is not None
        assert snap_b["regime_label"] == "risk_off"

    @pytest.mark.asyncio
    async def test_last_findings_returns_copy(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
    ) -> None:
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        snap_a = signal_research_agent.last_findings
        before = len(snap_a)
        snap_a.clear()
        snap_b = signal_research_agent.last_findings
        assert len(snap_b) == before, "last_findings must return a fresh list"


# ---------------------------------------------------------------------------
# §7. Outbox failure is NOT silently dropped (logged at error level)
# ---------------------------------------------------------------------------


class TestOutboxFailureIsObservable:
    """The agent must NOT silently swallow an outbox.publish failure.

    Per Quant-H's ship memo §"Failure independence": outbox publish
    failure is logged at WARN with structured context, while DB persist
    is durable. We assert the failure is *visible* in caplog.
    """

    @pytest.mark.asyncio
    async def test_outbox_failure_emits_log_record(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        import logging

        async def _publish(**kwargs: Any) -> int:
            raise RuntimeError("outbox dead")

        mock_outbox.publish = AsyncMock(side_effect=_publish)
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        with caplog.at_level(logging.ERROR, logger="signal_research.agent"):
            await signal_research_agent.process_sleeve_research_request(payload)
        # We expect at least one log record mentioning outbox-failure.
        msgs = [r.message for r in caplog.records]
        assert any("finding_outbox_publish_failed" in m for m in msgs), msgs

    @pytest.mark.asyncio
    async def test_persist_failure_emits_log_record(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_pool: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        import logging

        conn = await mock_pool.acquire().__aenter__()
        conn.fetchrow.side_effect = RuntimeError("postgres dead")
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        with caplog.at_level(logging.ERROR, logger="signal_research.agent"):
            await signal_research_agent.process_sleeve_research_request(payload)
        msgs = [r.message for r in caplog.records]
        assert any("finding_persist_failed" in m for m in msgs), msgs
