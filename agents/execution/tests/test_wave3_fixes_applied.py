"""Tests for Wave-3 BLOCK / HIGH fixes applied to the Execution agent.

Each ``Test`` class targets one finding from the Quant-G review memo
(``optionsr_logs/reviews/2026-05-01_wave3_auditor_quant_g.md``). Run with:

    .venv/bin/python -m pytest agents/execution/tests/test_wave3_fixes_applied.py
"""

from __future__ import annotations

import datetime
import json
import uuid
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
from execution.order_book import Order, OrderStatus
from execution.policies import ExecutionSettings
from execution.reconciliation_outbound import (
    OutboundReconciler,
    _trace_or_synthetic,
)
from optionsr_agent.config import AgentConfig
from optionsr_agent.redis_client import RedisClient

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Local fakes (mirror test_agent_e2e.py to keep this file self-contained)
# ---------------------------------------------------------------------------


class _FakeOutbox:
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
    agent = ExecutionAgent(
        config=agent_config,
        exec_settings=execution_settings,
        broker=mock_broker,
        pg_pool=None,
    )
    agent._redis_client = redis_client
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


# ---------------------------------------------------------------------------
# F-G-01: Restart-after-trip — breaker hydrates and blocks fills
# ---------------------------------------------------------------------------


class TestFG01RestartAfterTrip:
    """When a circuit breaker is tripped before agent restart, the new
    process must hydrate it from Redis and refuse to publish a fill."""

    @pytest.mark.asyncio
    async def test_open_breaker_in_redis_blocks_fill_after_restart(
        self,
        execution_agent: ExecutionAgent,
        redis_client: RedisClient,
        mock_broker: MockBroker,
    ) -> None:
        # 1. Pre-populate Redis with an open breaker (simulates a tripped
        #    breaker at the moment the new pod boots).
        breaker_payload = {
            "scope": "global",
            "triggered_by": "monitor",
            "reason": "loss",
            "status": "open",
            "action": "halt",
            "set_at": datetime.datetime.now(tz=UTC).isoformat(),
        }
        await redis_client.hset_with_ttl(
            "circuit:status",
            "global|monitor|loss",
            json.dumps(breaker_payload),
            ttl_s=3600,
        )

        # 2. Agent startup hydration: invoke the same hooks startup runs.
        await execution_agent._hydrate_breakers_from_redis()
        await execution_agent._hydrate_context_from_redis()

        # 3. Agent should now consider itself halted from a *fresh boot*.
        assert execution_agent._any_blocking_breaker_active() is True

        # 4. Submit a working order via the broker so we have an order_id
        #    to fire a synthetic fill against. We bypass the trade_approval
        #    path because the breaker also blocks new submissions.
        req = OrderRequest(
            trade_id=str(uuid.uuid4()),
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.0000",
            legs=(
                LegSpec(
                    symbol="SPY",
                    sec_type="OPT",
                    expiry="20260620",
                    right="C",
                    strike="500.00",
                    action="BUY",
                    ratio=1,
                ),
            ),
            trace_id=str(uuid.uuid4()),
        )
        # Manually add to order_book in submitted state.
        order = execution_agent.order_book.add_pending(
            trade_id=req.trade_id,
            request=req,
            signal_id="sig-restart",
            sleeve_id="sleeve-A",
            trace_id=req.trace_id,
        )
        execution_agent.order_book.mark_submitted(req.trade_id, "mock-9001")

        # 5. Synthetic fill arriving from the broker.
        fill_event = BrokerEvent(
            event_type=BrokerEventType.FILL,
            order_id="mock-9001",
            trade_id=req.trade_id,
            occurred_at=datetime.datetime.now(tz=UTC),
            fill_price="1.0000",
            fill_quantity=1,
        )
        outbox = execution_agent._outbox  # type: ignore[assignment]
        await execution_agent._handle_fill_event(fill_event, partial=False)

        # 6. We must NOT have published a fill_report; instead a rejection
        #    with category override "breaker_tripped" should appear.
        published_types = [m["message_type"] for m in outbox.published]
        assert "fill_report" not in published_types, (
            f"Hydrated open breaker must veto fill emission; got published={published_types}"
        )
        rejections = [m for m in outbox.published if m["message_type"] == "order_rejected"]
        assert rejections, "Expected an order_rejected publish for the blocked fill"
        first_reject = rejections[0]["payload"]
        assert "[breaker_tripped]" in first_reject["ibkr_error_msg"], (
            f"Rejection should be tagged breaker_tripped, got {first_reject}"
        )

        # 7. Order should have transitioned to rejected.
        assert order.status is OrderStatus.REJECTED


# ---------------------------------------------------------------------------
# F-G-02: Signed slippage convention property test
# ---------------------------------------------------------------------------


class TestFG02SignedSlippage:
    """Slippage convention: BUY = fill - reference, SELL = reference - fill.
    Positive slippage is always *bad* for our P&L."""

    def _make_order(
        self,
        *,
        side: str,
        limit_price: str = "1.5000",
        expected_mid: str | None = "1.4000",
    ) -> Order:
        action = OrderAction.BUY if side == "buy" else OrderAction.SELL
        req = OrderRequest(
            trade_id=str(uuid.uuid4()),
            underlying="SPY",
            action=action,
            quantity=1,
            limit_price=limit_price,
            expected_mid=expected_mid,
            legs=(
                LegSpec(
                    symbol="SPY",
                    sec_type="OPT",
                    expiry="20260620",
                    right="C",
                    strike="500.00",
                    action="BUY" if side == "buy" else "SELL",
                    ratio=1,
                ),
            ),
            trace_id=str(uuid.uuid4()),
        )
        return Order(
            trade_id=req.trade_id,
            request=req,
            signal_id="sig-slip",
            sleeve_id="sleeve-A",
            trace_id=req.trace_id,
        )

    def test_buy_paying_above_mid_is_positive_slippage(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        """BUY at 1.45 vs expected_mid 1.40 -> +0.05 (paid more = bad)."""
        rec = execution_agent._reconciler
        assert rec is not None
        s = rec._compute_slippage_dollars(
            fill_price="1.4500",
            reference_price="1.4000",
            side="buy",
        )
        # Price-space slippage: +0.0500 (consumers apply the contract
        # multiplier when reporting absolute dollars).
        assert Decimal(s).quantize(Decimal("0.0001")) == Decimal("0.0500")

    def test_sell_receiving_below_mid_is_positive_slippage(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        """SELL at 1.35 vs expected_mid 1.40 -> +0.05 (received less = bad)."""
        rec = execution_agent._reconciler
        assert rec is not None
        s = rec._compute_slippage_dollars(
            fill_price="1.3500",
            reference_price="1.4000",
            side="sell",
        )
        assert Decimal(s).quantize(Decimal("0.0001")) == Decimal("0.0500")

    def test_buy_paying_below_mid_is_negative_slippage(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        """BUY at 1.30 vs expected_mid 1.40 -> -0.10 (paid less = good)."""
        rec = execution_agent._reconciler
        assert rec is not None
        s = rec._compute_slippage_dollars(
            fill_price="1.3000",
            reference_price="1.4000",
            side="buy",
        )
        assert Decimal(s).quantize(Decimal("0.0001")) == Decimal("-0.1000")

    @pytest.mark.parametrize("side", ["buy", "sell"])
    @pytest.mark.parametrize(
        "fill_price,reference_price",
        [
            ("1.0000", "1.0000"),  # zero slippage
            ("2.0000", "1.0000"),  # 1.00 absolute
            ("0.5000", "1.0000"),  # -0.50 absolute (or +0.50 for sell)
        ],
    )
    def test_property_sign_flips_with_side(
        self,
        execution_agent: ExecutionAgent,
        side: str,
        fill_price: str,
        reference_price: str,
    ) -> None:
        """For any (fill, reference) pair, slippage(buy) == -slippage(sell)."""
        rec = execution_agent._reconciler
        assert rec is not None
        s_this = Decimal(
            rec._compute_slippage_dollars(
                fill_price=fill_price,
                reference_price=reference_price,
                side=side,
            )
        )
        other = "sell" if side == "buy" else "buy"
        s_other = Decimal(
            rec._compute_slippage_dollars(
                fill_price=fill_price,
                reference_price=reference_price,
                side=other,
            )
        )
        assert s_this == -s_other, (
            f"BUY/SELL slippage sign symmetry broken: {side}={s_this} vs {other}={s_other}"
        )


# ---------------------------------------------------------------------------
# F-G-04: position_delta drops None optional fields
# ---------------------------------------------------------------------------


class TestFG04PositionDeltaDropsNones:
    @pytest.mark.asyncio
    async def test_publish_position_delta_omits_none_fill_fields(
        self,
        execution_agent: ExecutionAgent,
    ) -> None:
        rec = execution_agent._reconciler
        assert rec is not None

        req = OrderRequest(
            trade_id=str(uuid.uuid4()),
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.0000",
            legs=(
                LegSpec(
                    symbol="SPY",
                    sec_type="OPT",
                    expiry="20260620",
                    right="C",
                    strike="500.00",
                    action="BUY",
                    ratio=1,
                ),
            ),
            trace_id=str(uuid.uuid4()),
        )
        order = Order(
            trade_id=req.trade_id,
            order_id=None,
            request=req,
            signal_id="sig-1",
            sleeve_id="sleeve-A",
            trace_id=req.trace_id,
        )
        # Submitted phase: no fill yet, so no fill_price / fill_quantity.
        payload = await rec.publish_position_delta(
            order=order,
            delta_type="submitted",
            new_status="submitted",
            event_ts=datetime.datetime.now(tz=UTC),
        )
        assert "fill_price" not in payload
        assert "fill_quantity" not in payload


# ---------------------------------------------------------------------------
# F-G-05: synthetic trace_id fabrication is logged with WARN
# ---------------------------------------------------------------------------


class TestFG05SyntheticTraceLogged:
    def test_present_trace_returned_unchanged(self) -> None:
        original = str(uuid.uuid4())
        out = _trace_or_synthetic(original, context="unit_test")
        assert out == original

    def test_missing_trace_logs_warning(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level("WARNING"):
            out = _trace_or_synthetic(None, context="unit_test_missing")
        # Returned value is a real UUID (schema requires format=uuid).
        uuid.UUID(out)
        assert any("synthetic_trace_id_fabricated" in rec.message for rec in caplog.records), (
            f"expected fabrication WARN, saw {[r.message for r in caplog.records]}"
        )


# ---------------------------------------------------------------------------
# F-G-07: midpoint tolerance uses Decimal math (no float drift)
# ---------------------------------------------------------------------------


class TestFG07MidpointDecimal:
    def test_passes_midpoint_tolerance_decimal_boundary(
        self, execution_agent: ExecutionAgent
    ) -> None:
        # tolerance is 0.20 in tests (20%). 1.20 vs 1.00 -> 0.20 == tolerance.
        assert execution_agent._passes_midpoint_tolerance("1.2000", "1.0000") is True
        # Just over tolerance.
        assert execution_agent._passes_midpoint_tolerance("1.2001", "1.0000") is False

    def test_passes_midpoint_tolerance_with_no_mid(self, execution_agent: ExecutionAgent) -> None:
        assert execution_agent._passes_midpoint_tolerance("1.2345", None) is True

    def test_passes_midpoint_tolerance_invalid_input(self, execution_agent: ExecutionAgent) -> None:
        assert execution_agent._passes_midpoint_tolerance("not-a-decimal", "1.0000") is False


# ---------------------------------------------------------------------------
# F-G-08: con_id stamped + non_guaranteed defaults True
# ---------------------------------------------------------------------------


class TestFG08ConIdAndNonGuaranteed:
    @pytest.mark.asyncio
    async def test_qualify_contracts_stamps_con_id(self, mock_broker: MockBroker) -> None:
        legs = [
            LegSpec(
                symbol="SPY",
                sec_type="OPT",
                expiry="20260620",
                right="C",
                strike="500.00",
                action="BUY",
                ratio=1,
            ),
            LegSpec(
                symbol="SPY",
                sec_type="OPT",
                expiry="20260620",
                right="C",
                strike="510.00",
                action="SELL",
                ratio=1,
            ),
        ]
        out = await mock_broker.qualify_contracts(legs)
        assert all(leg.con_id is not None for leg in out)
        # Different strikes -> different con_ids.
        assert out[0].con_id != out[1].con_id

    def test_order_request_non_guaranteed_default_true(self) -> None:
        req = OrderRequest(
            trade_id=str(uuid.uuid4()),
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.0000",
            legs=(
                LegSpec(
                    symbol="SPY",
                    sec_type="OPT",
                    expiry="20260620",
                    right="C",
                    strike="500.00",
                    action="BUY",
                    ratio=1,
                ),
            ),
        )
        assert req.non_guaranteed is True
