"""End-to-end tests for ExecutionAgent.

Constructs an :class:`ExecutionAgent` with a fakeredis-backed RedisClient,
a :class:`MockBroker`, and ``pg_pool=None`` (so persistence calls are
no-ops). Exercises the inbound message handlers and the broker event pump
without running ``run_forever``.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from typing import Any

import pytest
from execution.agent import ExecutionAgent
from execution.broker import (
    BrokerEvent,
    BrokerEventType,
    MockBroker,
)
from execution.order_book import OrderStatus
from execution.policies import ExecutionSettings
from execution.reconciliation_outbound import OutboundReconciler
from optionsr_agent.config import AgentConfig
from optionsr_agent.redis_client import RedisClient

try:
    from agents.execution.tests.factories import (
        make_circuit_breaker_set,
        make_execution_context_update,
        make_trade_approval,
    )
except ImportError:
    from factories import (  # type: ignore[no-redef]
        make_circuit_breaker_set,
        make_execution_context_update,
        make_trade_approval,
    )

UTC = datetime.UTC


class _FakeOutbox:
    """In-memory outbox stub recording every publish call."""

    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []

    async def publish(
        self,
        agent_to: str,
        message_type: str,
        payload: dict[str, Any],
        trace_id: uuid.UUID,
        schema_version: int = 1,
        dedup_key: str | None = None,
    ) -> int | None:
        self.published.append(
            {
                "agent_to": agent_to,
                "message_type": message_type,
                "payload": payload,
                "dedup_key": dedup_key,
            }
        )
        return len(self.published)


@pytest.fixture
def execution_agent(
    agent_config: AgentConfig,
    execution_settings: ExecutionSettings,
    redis_client: RedisClient,
    mock_broker: MockBroker,
) -> ExecutionAgent:
    """Build an :class:`ExecutionAgent` with all externals stubbed."""
    agent = ExecutionAgent(
        config=agent_config,
        exec_settings=execution_settings,
        broker=mock_broker,
        pg_pool=None,
    )
    # Replace redis with fakeredis-backed client
    agent._redis_client = redis_client
    # Wire the reconciler with our fake outbox
    fake_outbox = _FakeOutbox()
    agent._outbox = fake_outbox  # type: ignore[assignment]
    agent._reconciler = OutboundReconciler(
        outbox=fake_outbox,  # type: ignore[arg-type]
        redis_client=redis_client,
        agent_targets_for_fill=execution_settings.agent_targets_for_fill,
        agent_targets_for_slippage=execution_settings.agent_targets_for_slippage,
        agent_targets_for_rejection=execution_settings.agent_targets_for_rejection,
        agent_targets_for_position_delta=execution_settings.agent_targets_for_position_delta,
        pg_pool=None,
    )
    return agent


def _outbox(agent: ExecutionAgent) -> _FakeOutbox:
    return agent._outbox  # type: ignore[return-value]


class TestAgentInit:
    def test_agent_name_is_execution(self, execution_agent: ExecutionAgent) -> None:
        assert execution_agent.config.agent_name == "execution"

    def test_components_initialised(self, execution_agent: ExecutionAgent) -> None:
        assert execution_agent.order_book is not None
        assert execution_agent.slippage_tracker is not None
        assert execution_agent._broker is not None

    def test_app_has_health_endpoint(self, execution_agent: ExecutionAgent) -> None:
        from fastapi.testclient import TestClient

        with TestClient(execution_agent.app) as client:
            resp = client.get("/health")
        assert resp.status_code == 200


class TestTradeApprovalSubmission:
    @pytest.mark.asyncio
    async def test_submit_path_full_fill(
        self,
        execution_agent: ExecutionAgent,
        mock_broker: MockBroker,
    ) -> None:
        ta = make_trade_approval(quantity=1, limit_price="1.0000", expected_mid="1.0000")
        await execution_agent._on_trade_approval(ta)

        # Order is in book and submitted
        order = execution_agent.order_book.get(ta["trade_id"])
        assert order is not None
        assert order.status is OrderStatus.SUBMITTED
        # Mock emitted SUBMITTED + FILL events; pump them
        for _ in range(2):
            evt = await mock_broker.poll_event()
            if evt is None:
                break
            await execution_agent._dispatch_broker_event(evt)
        # Order should now be filled
        order = execution_agent.order_book.get(ta["trade_id"])
        assert order is not None
        assert order.status is OrderStatus.FILLED

        # Outbox: position_delta(submitted) + fill_report*N + slippage_report*N + position_delta(filled)
        published = _outbox(execution_agent).published
        types = [p["message_type"] for p in published]
        assert "fill_report" in types
        assert "slippage_report" in types
        assert types.count("position_delta") >= 2

    @pytest.mark.asyncio
    async def test_duplicate_trade_id_ignored(self, execution_agent: ExecutionAgent) -> None:
        ta = make_trade_approval()
        await execution_agent._on_trade_approval(ta)
        n_first = len(_outbox(execution_agent).published)
        await execution_agent._on_trade_approval(ta)  # duplicate
        n_second = len(_outbox(execution_agent).published)
        assert n_first == n_second

    @pytest.mark.asyncio
    async def test_invalid_payload_logged_not_raised(self, execution_agent: ExecutionAgent) -> None:
        ta = make_trade_approval(quantity=0)  # invalid
        # Should not raise, just log
        await execution_agent._on_trade_approval(ta)
        # No order created
        assert ta["trade_id"] not in execution_agent.order_book

    @pytest.mark.asyncio
    async def test_midpoint_tolerance_breached(
        self,
        execution_agent: ExecutionAgent,
        execution_settings: ExecutionSettings,
    ) -> None:
        # tolerance is 0.20; fill 1.50 vs mid 1.00 = 0.50 > 0.20 → reject
        ta = make_trade_approval(limit_price="1.5000", expected_mid="1.0000")
        await execution_agent._on_trade_approval(ta)
        order = execution_agent.order_book.get(ta["trade_id"])
        assert order is not None
        assert order.status is OrderStatus.REJECTED
        # An order_rejected published
        published = _outbox(execution_agent).published
        assert any(p["message_type"] == "order_rejected" for p in published)


class TestBrokerRejection:
    @pytest.mark.asyncio
    async def test_reject_path(
        self,
        execution_agent: ExecutionAgent,
        mock_broker: MockBroker,
    ) -> None:
        mock_broker.queue_reject(error_code=201, error_msg="insufficient")
        ta = make_trade_approval()
        await execution_agent._on_trade_approval(ta)
        # Drain SUBMITTED + REJECT
        for _ in range(2):
            evt = await mock_broker.poll_event()
            if evt is None:
                break
            await execution_agent._dispatch_broker_event(evt)
        order = execution_agent.order_book.get(ta["trade_id"])
        assert order is not None
        assert order.status is OrderStatus.REJECTED
        assert order.rejection_code == 201
        types = [p["message_type"] for p in _outbox(execution_agent).published]
        assert "order_rejected" in types


class TestPartialFillGrace:
    @pytest.mark.asyncio
    async def test_partial_fill_schedules_cancel(
        self,
        execution_agent: ExecutionAgent,
        mock_broker: MockBroker,
    ) -> None:
        mock_broker.queue_partial_fill(price="1.00", quantity=1)
        ta = make_trade_approval(quantity=2, limit_price="1.0000", expected_mid="1.0000")
        await execution_agent._on_trade_approval(ta)
        # Drain SUBMITTED + PARTIAL_FILL
        for _ in range(2):
            evt = await mock_broker.poll_event()
            if evt is None:
                break
            await execution_agent._dispatch_broker_event(evt)
        order = execution_agent.order_book.get(ta["trade_id"])
        assert order is not None
        assert order.status is OrderStatus.PARTIAL
        # A grace task was scheduled
        assert ta["trade_id"] in execution_agent._partial_grace_tasks

        # Wait for grace to fire (test sets this to 1s)
        await asyncio.sleep(1.2)
        # Drain CANCELLED event
        evt = await mock_broker.poll_event()
        if evt is not None:
            await execution_agent._dispatch_broker_event(evt)
        order = execution_agent.order_book.get(ta["trade_id"])
        assert order is not None
        # Must have transitioned to CANCELLED
        assert order.status is OrderStatus.CANCELLED


class TestCircuitBreaker:
    @pytest.mark.asyncio
    async def test_open_breaker_halts_trading(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        cb = make_circuit_breaker_set(scope="global", status="open", action="halt")
        await execution_agent._on_circuit_breaker(cb)
        assert execution_agent._is_halted is True
        # Subsequent trade_approval is dropped
        ta = make_trade_approval()
        await execution_agent._on_trade_approval(ta)
        assert ta["trade_id"] not in execution_agent.order_book

    @pytest.mark.asyncio
    async def test_closed_breaker_clears_halt(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        # Open then close
        await execution_agent._on_circuit_breaker(
            make_circuit_breaker_set(scope="global", status="open", action="halt")
        )
        assert execution_agent._is_halted is True
        await execution_agent._on_circuit_breaker(
            make_circuit_breaker_set(scope="global", status="closed", action="resume")
        )
        assert execution_agent._is_halted is False

    @pytest.mark.asyncio
    async def test_breaker_cancels_working_orders(
        self,
        execution_agent: ExecutionAgent,
        mock_broker: MockBroker,
    ) -> None:
        # Submit a partial-fill order so it stays working
        mock_broker.queue_partial_fill(price="1.00", quantity=1)
        ta = make_trade_approval(quantity=2, limit_price="1.00", expected_mid="1.00")
        await execution_agent._on_trade_approval(ta)
        for _ in range(2):
            evt = await mock_broker.poll_event()
            if evt is None:
                break
            await execution_agent._dispatch_broker_event(evt)
        # Now trip the breaker
        await execution_agent._on_circuit_breaker(
            make_circuit_breaker_set(scope="global", status="open", action="halt")
        )
        # Working orders should be empty
        assert mock_broker.working_order_ids == []

    @pytest.mark.asyncio
    async def test_multi_breaker_tracking(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        # Two scopes, only one open → halt
        await execution_agent._on_circuit_breaker(
            make_circuit_breaker_set(scope="risk", status="open", action="pause")
        )
        await execution_agent._on_circuit_breaker(
            make_circuit_breaker_set(scope="execution", status="closed", action="none")
        )
        assert execution_agent._is_halted is True
        # Closing the open one releases halt
        await execution_agent._on_circuit_breaker(
            make_circuit_breaker_set(scope="risk", status="closed", action="resume")
        )
        assert execution_agent._is_halted is False


class TestExecutionContext:
    @pytest.mark.asyncio
    async def test_news_halt_engages(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        ctx = make_execution_context_update(regime_override="news_halt")
        await execution_agent._on_execution_context(ctx)
        assert execution_agent._is_halted is True

    @pytest.mark.asyncio
    async def test_stressed_intraday_engages(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        ctx = make_execution_context_update(is_stressed_intraday=True)
        await execution_agent._on_execution_context(ctx)
        assert execution_agent._is_halted is True

    @pytest.mark.asyncio
    async def test_normal_context_no_halt(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        ctx = make_execution_context_update(regime_override="none")
        await execution_agent._on_execution_context(ctx)
        assert execution_agent._is_halted is False


class TestMessageRouting:
    @pytest.mark.asyncio
    async def test_unknown_message_type_logged(self, execution_agent: ExecutionAgent) -> None:
        await execution_agent._handle_message({"message_type": "totally_unknown", "payload": {}})

    @pytest.mark.asyncio
    async def test_trade_rejection_is_advisory(self, execution_agent: ExecutionAgent) -> None:
        await execution_agent._handle_message(
            {
                "message_type": "trade_rejection",
                "payload": {"signal_id": "sig-x", "reason": "test"},
            }
        )

    @pytest.mark.asyncio
    async def test_payload_string_is_decoded(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        # Outbox payload field can come back as a JSON string
        import json as _json

        ta = make_trade_approval()
        await execution_agent._handle_message(
            {
                "message_type": "trade_approval",
                "payload": _json.dumps(ta),
            }
        )
        assert ta["trade_id"] in execution_agent.order_book


class TestTimeoutHandling:
    @pytest.mark.asyncio
    async def test_broker_timeout_treated_as_reject(
        self,
        execution_agent: ExecutionAgent,
        mock_broker: MockBroker,
    ) -> None:
        mock_broker.queue_timeout()
        ta = make_trade_approval()
        await execution_agent._on_trade_approval(ta)
        # Drain SUBMITTED + TIMEOUT
        for _ in range(2):
            evt = await mock_broker.poll_event()
            if evt is None:
                break
            await execution_agent._dispatch_broker_event(evt)
        order = execution_agent.order_book.get(ta["trade_id"])
        assert order is not None
        assert order.status is OrderStatus.REJECTED


class TestSubmittedEventNoOp:
    @pytest.mark.asyncio
    async def test_submitted_event_skipped(self, execution_agent: ExecutionAgent) -> None:
        # If we get a SUBMITTED for an order we already marked submitted,
        # the dispatcher should silently no-op.
        ta = make_trade_approval()
        await execution_agent._on_trade_approval(ta)
        order = execution_agent.order_book.get(ta["trade_id"])
        assert order is not None
        evt = BrokerEvent(
            event_type=BrokerEventType.SUBMITTED,
            order_id=order.order_id or "x",
            trade_id=order.trade_id,
            occurred_at=datetime.datetime.now(tz=UTC),
        )
        await execution_agent._dispatch_broker_event(evt)
