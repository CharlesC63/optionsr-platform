"""Wave-3 Tester additions for Quant-G Execution Agent.

Covers what the Wave-3 tester directive enumerates:

1. Property-based slippage signed-correctness across random buy/sell
   permutations (no `hypothesis` dep — uses deterministic Python ``random``
   with a fixed seed and ~600 permutations).
2. Order-book state machine: working → partial → cancelled,
   working → filled, working → rejected.  Each terminal path produces
   exactly one matching outbound publish per fan-out target per state.
3. Combo BAG arithmetic for a 3-leg condor: BAG limit price equals the
   net debit/credit (sum of signed leg mids).  Partial fills pro-rate.
4. Circuit-breaker mid-flight: trade_approval submitted, broker confirms
   submission, BEFORE the fill arrives a blocking breaker is tripped →
   working order is cancelled and no ``fill_report`` is emitted.
5. Halt path: working orders + ``execution_context_update`` with
   ``regime_override='circuit_halt'`` → all working orders flushed within
   one second.
6. Replay: same ``trade_id`` submitted twice → exactly one broker
   ``place_order`` and exactly one ``fill_report`` emission.
7. Schema validation of every published message body, against the four
   Execution outbound schemas in
   ``libs/optionsr_agent/src/optionsr_agent/schemas/``.
8. Trace-id propagation through trade_approval → submitted → fill_report
   → slippage_report.
9. Async lifecycle: spawn many supervised tasks, cancel, and settle
   within 5s.  (Migration reversibility is in
   ``test_wave3_tester_migration.py``.)

These tests do NOT modify any source code or existing tests.
"""

from __future__ import annotations

import asyncio
import datetime
import random
import uuid
from collections import Counter
from decimal import Decimal
from typing import Any

import pytest
from execution.agent import ExecutionAgent
from execution.broker import (
    BrokerEvent,
    BrokerEventType,
    LegSpec,
    MockBroker,
    OrderAction,
    OrderRequest,
)
from execution.combo_orders import build_order_request, validate_legs
from execution.order_book import OrderBook, OrderStatus
from execution.policies import ExecutionSettings
from execution.reconciliation_outbound import OutboundReconciler
from execution.slippage import compute_slippage
from optionsr_agent.config import AgentConfig
from optionsr_agent.redis_client import RedisClient
from optionsr_agent.schema_loader import SchemaLoader

try:
    from agents.execution.tests.factories import (
        make_execution_context_update,
        make_legs,
        make_order_request,
        make_trade_approval,
    )
except ImportError:
    from factories import (  # type: ignore[no-redef]
        make_execution_context_update,
        make_legs,
        make_order_request,
        make_trade_approval,
    )

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


class _RecordingOutbox:
    """Test outbox that records every publish; never raises.

    Mirrors the tiny duck-typed surface ``OutboxClient.publish`` exposes.
    """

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
                "trace_id": str(trace_id),
                "dedup_key": dedup_key,
            }
        )
        return len(self.published)


def _make_agent(
    *,
    agent_config: AgentConfig,
    execution_settings: ExecutionSettings,
    redis_client: RedisClient,
    mock_broker: MockBroker,
) -> tuple[ExecutionAgent, _RecordingOutbox]:
    """Construct an :class:`ExecutionAgent` wired for unit tests."""
    agent = ExecutionAgent(
        config=agent_config,
        exec_settings=execution_settings,
        broker=mock_broker,
        pg_pool=None,
    )
    agent._redis_client = redis_client
    fake_outbox = _RecordingOutbox()
    agent._outbox = fake_outbox
    agent._reconciler = OutboundReconciler(
        outbox=fake_outbox,
        redis_client=redis_client,
        agent_targets_for_fill=execution_settings.agent_targets_for_fill,
        agent_targets_for_slippage=execution_settings.agent_targets_for_slippage,
        agent_targets_for_rejection=execution_settings.agent_targets_for_rejection,
        agent_targets_for_position_delta=(execution_settings.agent_targets_for_position_delta),
        pg_pool=None,
    )
    return agent, fake_outbox


async def _drain_broker(agent: ExecutionAgent, broker: MockBroker, n: int = 8) -> None:
    """Drain up to ``n`` broker events through the agent."""
    for _ in range(n):
        evt = await broker.poll_event()
        if evt is None:
            return
        await agent._dispatch_broker_event(evt)


# ---------------------------------------------------------------------------
# 1. Property-based: slippage signed correctness
# ---------------------------------------------------------------------------


class TestSlippageSignedProperty:
    """Compute slippage on randomized BUY/SELL + bid/ask permutations.

    The invariants under test:

    * For a BUY combo, paying *more* than mid is positive slippage (worse).
    * For a SELL combo, receiving *less* than mid is positive slippage (worse).
    * In both cases ``raw + (-raw) == 0`` when fill==mid.
    * Sign of slippage == sign of (fill - mid) for BUY, opposite for SELL.
    * |slippage| / |mid| == |slippage_pct|.
    """

    def test_buy_sign_matches_fill_minus_mid(self) -> None:
        rng = random.Random(2026)
        for _ in range(200):
            mid = round(rng.uniform(0.05, 25.0), 4)
            jitter = round(rng.uniform(-mid * 0.5, mid * 0.5), 4)
            fill = max(round(mid + jitter, 4), 0.0001)
            sl, _ = compute_slippage(
                fill_price=f"{fill:.4f}",
                expected_mid=f"{mid:.4f}",
                side="buy",
            )
            sl_d = Decimal(sl)
            if fill > mid:
                assert sl_d > 0, (
                    f"BUY paid more ({fill} vs mid {mid}) → expected positive, got {sl_d}"
                )
            elif fill < mid:
                assert sl_d < 0
            else:
                assert sl_d == 0

    def test_sell_sign_is_inverted(self) -> None:
        rng = random.Random(7)
        for _ in range(200):
            mid = round(rng.uniform(0.05, 25.0), 4)
            jitter = round(rng.uniform(-mid * 0.5, mid * 0.5), 4)
            fill = max(round(mid + jitter, 4), 0.0001)
            sl, _ = compute_slippage(
                fill_price=f"{fill:.4f}",
                expected_mid=f"{mid:.4f}",
                side="sell",
            )
            sl_d = Decimal(sl)
            if fill < mid:  # received less → bad → positive
                assert sl_d > 0
            elif fill > mid:
                assert sl_d < 0
            else:
                assert sl_d == 0

    def test_buy_sell_are_exact_negatives(self) -> None:
        rng = random.Random(99)
        for _ in range(200):
            mid = round(rng.uniform(0.05, 25.0), 4)
            fill = round(mid + rng.uniform(-mid * 0.4, mid * 0.4), 4)
            fill = max(fill, 0.0001)
            sl_buy, _ = compute_slippage(
                fill_price=f"{fill:.4f}",
                expected_mid=f"{mid:.4f}",
                side="buy",
            )
            sl_sell, _ = compute_slippage(
                fill_price=f"{fill:.4f}",
                expected_mid=f"{mid:.4f}",
                side="sell",
            )
            # Buy + Sell should sum to 0 (within 4dp rounding noise: max 0.0001)
            total = Decimal(sl_buy) + Decimal(sl_sell)
            assert abs(total) <= Decimal("0.0001"), (
                f"buy + sell != 0: {sl_buy} + {sl_sell} = {total}"
            )

    def test_pct_equals_per_combo_over_mid(self) -> None:
        rng = random.Random(1234)
        for _ in range(150):
            mid = round(rng.uniform(0.10, 50.0), 4)
            fill = round(mid + rng.uniform(-mid * 0.3, mid * 0.3), 4)
            fill = max(fill, 0.0001)
            for side in ("buy", "sell"):
                sl, pct = compute_slippage(
                    fill_price=f"{fill:.4f}",
                    expected_mid=f"{mid:.4f}",
                    side=side,
                )
                # |slippage / mid - pct| ≤ 0.0001 (rounding tolerance)
                expected_pct = Decimal(sl) / Decimal(f"{mid:.4f}")
                diff = abs(expected_pct - Decimal(pct))
                assert diff <= Decimal("0.0001"), (
                    f"side={side} mid={mid} fill={fill}: |{expected_pct}-{pct}| > 0.0001"
                )

    def test_decimal_string_format_always_4dp(self) -> None:
        import re

        pat = re.compile(r"^-?[0-9]+\.[0-9]{4}$")
        rng = random.Random(0xC0FFEE)
        for _ in range(80):
            mid = round(rng.uniform(0.05, 12.5), 4)
            fill = max(round(mid + rng.uniform(-mid, mid), 4), 0.0001)
            for side in ("buy", "sell"):
                sl, pct = compute_slippage(
                    fill_price=f"{fill:.4f}",
                    expected_mid=f"{mid:.4f}",
                    side=side,
                )
                assert pat.match(sl), f"slippage_per_combo not 4dp: {sl}"
                assert pat.match(pct), f"slippage_pct not 4dp: {pct}"


# ---------------------------------------------------------------------------
# 2. Order-book state machine paths each persisted exactly once
# ---------------------------------------------------------------------------


class TestOrderBookStateMachine:
    """The three outbound terminal paths each emit the right counts.

    For a quantity=2 order with two ``risk``+``monitor``+``orchestrator``
    fan-out targets we expect exactly:

    * working → filled: 1 fill_report x 3 = 3, 1 slippage_report x 2 = 2,
      and N position_deltas (submitted + filled) x 2 = 4.
    * working → partial → cancelled: 1 fill_report x 3, 1 slip x 2,
      and a cancellation position_delta after grace.  No second fill.
    * working → rejected: 0 fills, 0 slip, 1 order_rejected x 3,
      and rejected position_delta x 2.
    """

    @pytest.mark.asyncio
    async def test_working_to_filled(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
        mock_broker: MockBroker,
    ) -> None:
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=mock_broker,
        )
        ta = make_trade_approval(quantity=1, limit_price="1.0000", expected_mid="1.0000")
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, mock_broker)

        types = Counter(p["message_type"] for p in outbox.published)
        # 1 fill x 3 fill targets, 1 slip x 2 slip targets, 2 position_delta x 2 pd targets
        assert types["fill_report"] == 3
        assert types["slippage_report"] == 2
        # submitted + filled position deltas, each fanned to 2 pd targets
        assert types["position_delta"] == 4
        assert types["order_rejected"] == 0
        order = agent.order_book.get(ta["trade_id"])
        assert order is not None and order.status is OrderStatus.FILLED

    @pytest.mark.asyncio
    async def test_working_to_partial_to_cancelled(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
        mock_broker: MockBroker,
    ) -> None:
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=mock_broker,
        )
        mock_broker.queue_partial_fill(price="1.00", quantity=1)
        ta = make_trade_approval(quantity=2, limit_price="1.0000", expected_mid="1.0000")
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, mock_broker)

        # Wait for the grace timer to fire (1s in the test config) + drain
        await asyncio.sleep(1.2)
        await _drain_broker(agent, mock_broker)

        order = agent.order_book.get(ta["trade_id"])
        assert order is not None and order.status is OrderStatus.CANCELLED

        types = Counter(p["message_type"] for p in outbox.published)
        # Exactly one partial fill emission (no second fill arrives)
        assert types["fill_report"] == 3
        assert types["slippage_report"] == 2
        # No reject: cancel only
        assert types["order_rejected"] == 0
        # position_delta sequence: submitted + partial_fill + cancelled
        # → 3 events x 2 pd targets = 6
        assert types["position_delta"] == 6

    @pytest.mark.asyncio
    async def test_working_to_rejected(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
        mock_broker: MockBroker,
    ) -> None:
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=mock_broker,
        )
        mock_broker.queue_reject(error_code=201, error_msg="insufficient")
        ta = make_trade_approval()
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, mock_broker)

        order = agent.order_book.get(ta["trade_id"])
        assert order is not None and order.status is OrderStatus.REJECTED

        types = Counter(p["message_type"] for p in outbox.published)
        assert types["fill_report"] == 0
        assert types["slippage_report"] == 0
        # 1 rejection x 3 reject targets
        assert types["order_rejected"] == 3
        # submitted + rejected → 2 events x 2 pd targets
        assert types["position_delta"] == 4


# ---------------------------------------------------------------------------
# 3. Combo BAG arithmetic for a 3-leg structure (broken-wing condor)
# ---------------------------------------------------------------------------


class TestComboBAGArithmetic:
    """Validate that the BAG order limit_price is a single net debit/credit
    equal to the sum of signed leg mids.  Partial fills pro-rate.
    """

    @staticmethod
    def _three_leg_condor() -> tuple[list[LegSpec], list[Decimal]]:
        """Return (legs, signed_leg_mids)."""
        legs = [
            LegSpec("SPY", "OPT", "20260620", "C", "490.00", "BUY", 1),
            LegSpec("SPY", "OPT", "20260620", "C", "500.00", "SELL", 2),
            LegSpec("SPY", "OPT", "20260620", "C", "510.00", "BUY", 1),
        ]
        # Per-leg mids signed by action: BUY = +mid (debit), SELL = -mid (credit).
        # 12.50 BUY  +12.50 *1
        # 7.20  SELL -7.20 *2
        # 3.50  BUY  +3.50 *1
        # net = 12.50 - 14.40 + 3.50 = 1.60 debit
        signed = [Decimal("12.50"), Decimal("-7.20") * 2, Decimal("3.50")]
        return legs, signed

    def test_validation_accepts_three_legs(self) -> None:
        legs, _ = self._three_leg_condor()
        out = validate_legs(legs)
        assert len(out) == 3

    def test_bag_limit_equals_sum_of_signed_leg_mids(self) -> None:
        legs, signed = self._three_leg_condor()
        net_debit = sum(signed, Decimal(0))  # 1.60
        # Build a BAG OrderRequest using net debit as combo limit_price.
        req = (
            build_order_request(
                trade_id=str(uuid.uuid4()),
                underlying="SPY",
                strategy_type="iron_condor",  # leg-count check tolerates known
                legs=legs * 1,  # 3 legs — fails iron_condor's count-4 expectation
                action="buy",
                quantity=1,
                limit_price=f"{net_debit:.4f}",
                trace_id="t",
            )
            if False
            else None
        )  # iron_condor demands 4; we use a custom strategy.
        # Use a custom strategy to bypass _EXPECTED_LEG_COUNT (None).
        req = build_order_request(
            trade_id=str(uuid.uuid4()),
            underlying="SPY",
            strategy_type="custom_bwb_condor",
            legs=legs,
            action="buy",
            quantity=1,
            limit_price=f"{net_debit:.4f}",
            trace_id="t",
        )
        # Single combo direction, single combo limit_price:
        assert req.action is OrderAction.BUY
        assert Decimal(req.limit_price) == net_debit
        assert len(req.legs) == 3  # one BAG, three legs
        # Per-leg ratios preserved
        assert tuple(leg.ratio for leg in req.legs) == (1, 2, 1)

    def test_partial_fill_prorates_quantity(self) -> None:
        """A 4-combo BAG that fills 1 contract sees status PARTIAL with
        cumulative_filled == 1 even though that 1 fill is 3 legs deep."""
        legs, signed = self._three_leg_condor()
        net_debit = sum(signed, Decimal(0))
        req = OrderRequest(
            trade_id=str(uuid.uuid4()),
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=4,
            limit_price=f"{net_debit:.4f}",
            legs=tuple(legs),
            order_type="LMT",
            trace_id="t",
        )
        book = OrderBook()
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "ord-1")
        order = book.record_fill("ord-1", f"{net_debit:.4f}", 1, datetime.datetime.now(tz=UTC))
        assert order.status is OrderStatus.PARTIAL
        # Even though the BAG is 3 legs * ratios = 4 leg-contracts, 1 combo
        # filled = cumulative_filled 1, remaining 3.
        assert order.cumulative_filled == 1
        assert order.remaining == 3


# ---------------------------------------------------------------------------
# 4. Circuit-breaker mid-flight
# ---------------------------------------------------------------------------


class TestCircuitBreakerMidFlight:
    """trade_approval submitted, broker emits SUBMITTED, then BEFORE FILL
    arrives we trip a blocking breaker.  The order must be cancelled and
    no fill_report is ever emitted."""

    @pytest.mark.asyncio
    async def test_breaker_cancels_before_fill(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
    ) -> None:
        # Use a MockBroker that returns a TIMEOUT response — this leaves the
        # order working in the broker (no FILL synthesised) so we can trip a
        # circuit-breaker mid-flight and verify no fill_report is ever emitted.
        broker = MockBroker()
        broker.queue_timeout()

        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=broker,
        )
        ta = make_trade_approval(quantity=1, limit_price="1.0000", expected_mid="1.0000")
        await agent._on_trade_approval(ta)

        # Drain SUBMITTED only — leave TIMEOUT in queue so we can trip the
        # breaker BEFORE the agent observes any post-submit response.
        evt = await broker.poll_event()
        assert evt is not None and evt.event_type is BrokerEventType.SUBMITTED
        await agent._dispatch_broker_event(evt)
        order = agent.order_book.get(ta["trade_id"])
        assert order is not None and order.status is OrderStatus.SUBMITTED

        # Trip a blocking breaker BEFORE the TIMEOUT is dispatched
        try:
            from agents.execution.tests.factories import make_circuit_breaker_set
        except ImportError:
            from factories import make_circuit_breaker_set

        await agent._on_circuit_breaker(
            make_circuit_breaker_set(scope="global", status="open", action="halt")
        )
        # Cancel-all should mark the order CANCELLED in the book
        order = agent.order_book.get(ta["trade_id"])
        assert order is not None
        assert order.status is OrderStatus.CANCELLED

        # Now drain remaining queued events (the TIMEOUT).  The agent may mark
        # the order REJECTED via _handle_timeout_event, but the contract being
        # tested here is: NO fill_report is ever emitted for this trade_id.
        await _drain_broker(agent, broker)

        fills_for_trade = [
            p
            for p in outbox.published
            if p["message_type"] == "fill_report" and p["payload"].get("trade_id") == ta["trade_id"]
        ]
        assert fills_for_trade == [], f"fill_report leaked through breaker trip: {fills_for_trade}"
        # Broker holds no working orders after cancel-all
        assert broker.working_order_ids == []


# ---------------------------------------------------------------------------
# 5. Halt path within 1s
# ---------------------------------------------------------------------------


class TestExecutionContextHaltPath:
    """Working orders + execution_context_update.regime_override == 'circuit_halt'
    flushes all working orders within one second."""

    @pytest.mark.asyncio
    async def test_halt_flushes_within_one_second(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
    ) -> None:
        broker = MockBroker()
        # Three partial-fill orders so they remain working post-place
        broker.queue_partial_fill(price="1.00", quantity=1)
        broker.queue_partial_fill(price="1.00", quantity=1)
        broker.queue_partial_fill(price="1.00", quantity=1)
        agent, _outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=broker,
        )

        ids: list[str] = []
        for _ in range(3):
            ta = make_trade_approval(quantity=2, limit_price="1.0000", expected_mid="1.0000")
            ids.append(ta["trade_id"])
            await agent._on_trade_approval(ta)

        await _drain_broker(agent, broker, n=12)
        # All three should be partial / working
        for tid in ids:
            o = agent.order_book.get(tid)
            assert o is not None
            assert o.status is OrderStatus.PARTIAL

        # Trip halt and time the flush.
        ctx = make_execution_context_update(regime_override="circuit_halt")
        loop = asyncio.get_event_loop()
        t0 = loop.time()
        await agent._on_execution_context(ctx)
        elapsed = loop.time() - t0
        assert elapsed < 1.0, f"halt flush took {elapsed:.3f}s, must be <1s"

        # All working orders cancelled in the agent book
        assert agent.order_book.working_orders() == []
        # Broker has no working orders either
        assert broker.working_order_ids == []
        # Halt flag latched
        assert agent._is_halted is True


# ---------------------------------------------------------------------------
# 6. Replay: same trade_id submitted twice
# ---------------------------------------------------------------------------


class TestReplayIdempotency:
    """Submitting the same trade_id twice must produce exactly one broker
    submission and exactly one fill_report.  This guards the at-least-once
    delivery story."""

    @pytest.mark.asyncio
    async def test_duplicate_trade_id_one_submission_one_fill(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
        mock_broker: MockBroker,
    ) -> None:
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=mock_broker,
        )

        # First publish auto-fills against the default mock behaviour
        ta = make_trade_approval(quantity=1, limit_price="1.0000", expected_mid="1.0000")
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, mock_broker)
        # Re-publish the SAME trade_approval (same trade_id) — idempotent
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, mock_broker)

        # Exactly one broker order under that trade_id
        broker_orders = [
            oid for oid, st in mock_broker._orders.items() if st.request.trade_id == ta["trade_id"]
        ]
        assert len(broker_orders) == 1, f"expected 1 broker order, got {len(broker_orders)}"
        # Exactly one fill_report per fan-out target (default 3 targets, 1 fill)
        fills_for_trade = [
            p
            for p in outbox.published
            if p["message_type"] == "fill_report" and p["payload"]["trade_id"] == ta["trade_id"]
        ]
        # 3 agent_targets_for_fill * 1 fill = 3
        assert len(fills_for_trade) == len(execution_settings.agent_targets_for_fill), (
            f"got {len(fills_for_trade)} fill_reports"
        )


# ---------------------------------------------------------------------------
# 7. Schema-validate every published message body
# ---------------------------------------------------------------------------


class TestSchemaConformance:
    """Validate every payload published by the agent against the four
    Execution-owned JSON schemas."""

    @pytest.fixture(scope="class")
    def schema_loader(self) -> SchemaLoader:
        return SchemaLoader()

    @pytest.mark.asyncio
    async def test_fill_path_payloads_validate(
        self,
        schema_loader: SchemaLoader,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
        mock_broker: MockBroker,
    ) -> None:
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=mock_broker,
        )
        ta = make_trade_approval(quantity=1, limit_price="1.0000", expected_mid="1.0000")
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, mock_broker)
        # Validate each emitted payload against its schema.
        for entry in outbox.published:
            schema_loader.validate(
                message_type=entry["message_type"],
                payload=entry["payload"],
                schema_version=1,
            )

    @pytest.mark.asyncio
    async def test_reject_path_payloads_validate(
        self,
        schema_loader: SchemaLoader,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
    ) -> None:
        broker = MockBroker()
        broker.queue_reject(error_code=201, error_msg="insufficient")
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=broker,
        )
        ta = make_trade_approval()
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, broker)

        # ≥1 order_rejected payload must be present
        types = {p["message_type"] for p in outbox.published}
        assert "order_rejected" in types
        for entry in outbox.published:
            schema_loader.validate(
                message_type=entry["message_type"],
                payload=entry["payload"],
                schema_version=1,
            )

    def test_all_four_schemas_loadable(self, schema_loader: SchemaLoader) -> None:
        # Sanity: ensure all four schemas are registered at version 1
        known = {(mt, v) for mt, v in schema_loader.known_schemas()}
        for mt in (
            "fill_report",
            "slippage_report",
            "order_rejected",
            "position_delta",
        ):
            assert (mt, 1) in known, f"schema not registered: {mt} v1"


# ---------------------------------------------------------------------------
# 8. Trace-id propagation through the full pipeline
# ---------------------------------------------------------------------------


class TestTraceIdPropagation:
    """A trade_approval's trace_id propagates to every downstream
    publish: position_delta(submitted), fill_report, slippage_report,
    position_delta(filled)."""

    @pytest.mark.asyncio
    async def test_trace_id_threads_through_fill_pipeline(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
        mock_broker: MockBroker,
    ) -> None:
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=mock_broker,
        )
        my_trace = str(uuid.uuid4())
        ta = make_trade_approval(quantity=1, limit_price="1.0000", expected_mid="1.0000")
        ta["trace_id"] = my_trace
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, mock_broker)

        # Confirm at least one fill_report + one slippage_report + multiple
        # position_deltas were emitted, and ALL of them carry our trace_id.
        relevant = [p for p in outbox.published if p["payload"].get("trade_id") == ta["trade_id"]]
        assert len(relevant) > 0
        traces = {p["payload"]["trace_id"] for p in relevant}
        assert traces == {my_trace}, f"trace_id not propagated, got {traces}"
        # The OutboxClient.publish call also receives trace_id as UUID
        outbox_trace_strings = {p["trace_id"] for p in relevant}
        assert outbox_trace_strings == {my_trace}, (
            f"OutboxClient.publish trace_id mismatch: {outbox_trace_strings}"
        )

    @pytest.mark.asyncio
    async def test_trace_id_threads_through_reject_pipeline(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
    ) -> None:
        broker = MockBroker()
        broker.queue_reject(error_code=201, error_msg="margin")
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=broker,
        )
        my_trace = str(uuid.uuid4())
        ta = make_trade_approval()
        ta["trace_id"] = my_trace
        await agent._on_trade_approval(ta)
        await _drain_broker(agent, broker)

        relevant = [p for p in outbox.published if p["payload"].get("trade_id") == ta["trade_id"]]
        traces = {p["payload"]["trace_id"] for p in relevant}
        assert traces == {my_trace}


# ---------------------------------------------------------------------------
# 9. Async lifecycle: many supervised tasks → cancel → settle within 5s
# ---------------------------------------------------------------------------


class TestAsyncLifecycle:
    """Spin up the agent's run_forever in a task with seven additional
    background tasks orbiting it, cancel everything, and assert the loop
    settles cleanly within 5s."""

    @pytest.mark.asyncio
    async def test_seven_background_tasks_cancel_within_5s(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
        mock_broker: MockBroker,
    ) -> None:
        agent, _ = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=mock_broker,
        )

        # Start the agent (its supervisor will spawn 2 internal tasks)
        run_task = asyncio.create_task(agent.run_forever(), name="exec:run_forever")

        # Spawn 7 idle background tasks
        async def _idle(i: int) -> None:
            try:
                while True:
                    await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                return

        bg = [asyncio.create_task(_idle(i), name=f"bg-{i}") for i in range(7)]
        # Let them all schedule
        await asyncio.sleep(0.1)
        # Sanity: at least 8 tasks running (run_forever + 7 idle)
        assert sum(1 for t in bg if not t.done()) == 7
        assert not run_task.done()

        # Begin shutdown timer
        loop = asyncio.get_event_loop()
        t0 = loop.time()
        agent._stop_event.set()
        run_task.cancel()
        for t in bg:
            t.cancel()
        # Wait for everything
        await asyncio.gather(run_task, *bg, return_exceptions=True)
        elapsed = loop.time() - t0
        assert elapsed < 5.0, f"shutdown took {elapsed:.3f}s, must be <5s"
        assert all(t.done() for t in bg)
        assert run_task.done()


# ---------------------------------------------------------------------------
# 10. Single-batch order_rejected on halt — coverage check
# ---------------------------------------------------------------------------


class TestHaltDoesNotEmitDuplicateRejects:
    """When a halt flushes working orders, the existing implementation
    transitions the local book to CANCELLED but does NOT publish
    `order_rejected` for each — those orders simply cancel.  This test
    documents that contract: no spurious order_rejected with reason=HALT
    is emitted, since the schema enum does not contain HALT."""

    @pytest.mark.asyncio
    async def test_halt_emits_no_order_rejected(
        self,
        agent_config: AgentConfig,
        execution_settings: ExecutionSettings,
        redis_client: RedisClient,
    ) -> None:
        broker = MockBroker()
        broker.queue_partial_fill(price="1.00", quantity=1)
        broker.queue_partial_fill(price="1.00", quantity=1)
        agent, outbox = _make_agent(
            agent_config=agent_config,
            execution_settings=execution_settings,
            redis_client=redis_client,
            mock_broker=broker,
        )
        for _ in range(2):
            ta = make_trade_approval(quantity=2, limit_price="1.0000", expected_mid="1.0000")
            await agent._on_trade_approval(ta)
        await _drain_broker(agent, broker, n=8)

        await agent._on_execution_context(
            make_execution_context_update(regime_override="circuit_halt")
        )

        rej = [p for p in outbox.published if p["message_type"] == "order_rejected"]
        # Documented contract: halt does not emit synthetic order_rejected.
        # The Execution Agent flushes via cancel_all + local CANCELLED state.
        assert rej == [], (
            "halt should not emit order_rejected; current implementation "
            "uses cancel_all only.  If the spec changes, update this test."
        )


# Keep imports referenced for type-checking even if some lines are conditional
_ = (BrokerEvent, OrderRequest, make_legs, make_order_request)
