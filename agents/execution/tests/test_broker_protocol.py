"""Unit tests for broker.py — MockBroker + categorise_error + LegSpec.

Covers:
  - SUBMITTED + FILL events emitted on placeOrder
  - Test injection: queue_fill / queue_partial_fill / queue_reject / queue_timeout
  - cancel_order / cancel_all idempotency
  - working_order_ids invariants
  - IBKR error code → category mapping
  - LegSpec.from_payload round-trip
"""

from __future__ import annotations

from typing import cast

import pytest
from execution.broker import (
    IBKR_ERROR_CATEGORY,
    BrokerEventType,
    LegSpec,
    MockBroker,
    OrderAction,
    OrderRequest,
    categorise_error,
    new_trace_id,
)

try:
    from agents.execution.tests.factories import make_legs, make_order_request
except ImportError:
    from factories import make_legs, make_order_request  # type: ignore[no-redef]


class TestCategoriseError:
    def test_known_code_insufficient_margin(self) -> None:
        assert categorise_error(201) == "insufficient_margin"

    def test_known_code_connection_lost(self) -> None:
        assert categorise_error(1100) == "connection_lost"

    def test_known_code_market_closed(self) -> None:
        assert categorise_error(383) == "market_closed"

    def test_known_code_contract_not_found(self) -> None:
        assert categorise_error(200) == "contract_not_found"

    def test_known_code_price_out_of_range(self) -> None:
        assert categorise_error(110) == "price_out_of_range"

    def test_known_code_duplicate_order(self) -> None:
        assert categorise_error(103) == "duplicate_order"

    def test_unknown_code_returns_other(self) -> None:
        assert categorise_error(99999) == "other"

    def test_table_only_contains_schema_categories(self) -> None:
        valid = {
            "insufficient_margin",
            "market_closed",
            "contract_not_found",
            "price_out_of_range",
            "duplicate_order",
            "connection_lost",
            "other",
        }
        for cat in IBKR_ERROR_CATEGORY.values():
            assert cat in valid, f"unexpected category {cat!r} in IBKR_ERROR_CATEGORY"


class TestLegSpec:
    def test_from_payload_roundtrip(self) -> None:
        payload = {
            "symbol": "SPY",
            "sec_type": "OPT",
            "expiry": "20260620",
            "right": "C",
            "strike": "500.00",
            "action": "BUY",
            "ratio": 1,
            "exchange": "CBOE",
            "currency": "USD",
        }
        leg = LegSpec.from_payload(payload)
        assert leg.symbol == "SPY"
        assert leg.exchange == "CBOE"
        assert leg.ratio == 1

    def test_from_payload_defaults(self) -> None:
        payload = {
            "symbol": "SPY",
            "sec_type": "STK",
            "expiry": "",
            "right": "",
            "strike": "0.00",
            "action": "BUY",
            "ratio": 1,
        }
        leg = LegSpec.from_payload(payload)
        assert leg.exchange == "SMART"
        assert leg.currency == "USD"


class TestMockBrokerBasic:
    @pytest.mark.asyncio
    async def test_qualify_contracts_passthrough(self, mock_broker: MockBroker) -> None:
        # F-G-08: ``qualify_contracts`` now stamps a synthetic ``con_id`` on
        # every previously-unqualified leg. We compare on the natural key
        # rather than full equality.
        legs = make_legs()
        out = await mock_broker.qualify_contracts(legs)
        assert len(out) == len(legs)
        for orig, qualified in zip(legs, out, strict=True):
            assert qualified.symbol == orig.symbol
            assert qualified.sec_type == orig.sec_type
            assert qualified.expiry == orig.expiry
            assert qualified.right == orig.right
            assert qualified.strike == orig.strike
            assert qualified.action == orig.action
            assert qualified.ratio == orig.ratio
            assert qualified.exchange == orig.exchange
            assert qualified.currency == orig.currency
            assert qualified.con_id is not None
            assert 0 <= qualified.con_id < 10**9

    @pytest.mark.asyncio
    async def test_default_place_order_emits_submitted_then_fill(
        self, mock_broker: MockBroker
    ) -> None:
        req = make_order_request(quantity=2, limit_price="1.50")
        order_id = await mock_broker.place_order(req)
        assert order_id.startswith("mock-")

        first = await mock_broker.poll_event()
        assert first is not None and first.event_type is BrokerEventType.SUBMITTED
        second = await mock_broker.poll_event()
        assert second is not None and second.event_type is BrokerEventType.FILL
        assert second.fill_quantity == 2
        assert second.fill_price == "1.50"

    @pytest.mark.asyncio
    async def test_queue_fill_overrides_default(self, mock_broker: MockBroker) -> None:
        mock_broker.queue_fill(price="0.80", quantity=1, bid_ask_spread="0.05")
        req = make_order_request(quantity=1)
        await mock_broker.place_order(req)
        await mock_broker.poll_event()  # submitted
        evt = await mock_broker.poll_event()
        assert evt is not None
        assert evt.event_type is BrokerEventType.FILL
        assert evt.fill_price == "0.80"
        assert evt.bid_ask_spread == "0.05"

    @pytest.mark.asyncio
    async def test_queue_partial_fill_keeps_order_working(self, mock_broker: MockBroker) -> None:
        mock_broker.queue_partial_fill(price="1.00", quantity=1)
        req = make_order_request(quantity=2)
        order_id = await mock_broker.place_order(req)
        await mock_broker.poll_event()  # submitted
        evt = await mock_broker.poll_event()
        assert evt is not None
        assert evt.event_type is BrokerEventType.PARTIAL_FILL
        # Order still working: 1 of 2 filled
        assert order_id in mock_broker.working_order_ids

    @pytest.mark.asyncio
    async def test_queue_reject(self, mock_broker: MockBroker) -> None:
        mock_broker.queue_reject(error_code=201, error_msg="insufficient margin")
        req = make_order_request()
        await mock_broker.place_order(req)
        await mock_broker.poll_event()  # submitted
        evt = await mock_broker.poll_event()
        assert evt is not None and evt.event_type is BrokerEventType.REJECT
        assert evt.error_code == 201
        assert evt.rejection_category == "insufficient_margin"

    @pytest.mark.asyncio
    async def test_queue_timeout_leaves_order_working(self, mock_broker: MockBroker) -> None:
        mock_broker.queue_timeout()
        req = make_order_request()
        order_id = await mock_broker.place_order(req)
        await mock_broker.poll_event()  # submitted
        evt = await mock_broker.poll_event()
        assert evt is not None and evt.event_type is BrokerEventType.TIMEOUT
        # The order still appears as working because the broker never
        # confirmed acceptance.
        assert order_id in mock_broker.working_order_ids


class TestMockBrokerCancellation:
    @pytest.mark.asyncio
    async def test_cancel_order_emits_cancelled(self, mock_broker: MockBroker) -> None:
        mock_broker.queue_partial_fill(price="1.00", quantity=1)
        req = make_order_request(quantity=2)
        order_id = await mock_broker.place_order(req)
        # Drain submitted + partial
        await mock_broker.poll_event()
        await mock_broker.poll_event()

        await mock_broker.cancel_order(order_id)
        evt = await mock_broker.poll_event()
        assert evt is not None and evt.event_type is BrokerEventType.CANCELLED
        assert order_id not in mock_broker.working_order_ids

    @pytest.mark.asyncio
    async def test_cancel_unknown_order_is_noop(self, mock_broker: MockBroker) -> None:
        await mock_broker.cancel_order("nonexistent")
        evt = await mock_broker.poll_event()
        assert evt is None

    @pytest.mark.asyncio
    async def test_cancel_already_filled_is_noop(self, mock_broker: MockBroker) -> None:
        # Default: full fill
        req = make_order_request(quantity=1)
        order_id = await mock_broker.place_order(req)
        # Drain submitted + fill
        await mock_broker.poll_event()
        await mock_broker.poll_event()

        await mock_broker.cancel_order(order_id)
        evt = await mock_broker.poll_event()
        # No CANCELLED event because order was already filled
        assert evt is None

    @pytest.mark.asyncio
    async def test_cancel_all_returns_count(self, mock_broker: MockBroker) -> None:
        # Two partial-fill orders → both stay working
        mock_broker.queue_partial_fill(price="1.00", quantity=1)
        mock_broker.queue_partial_fill(price="1.00", quantity=1)
        await mock_broker.place_order(make_order_request(quantity=2))
        await mock_broker.place_order(make_order_request(quantity=2))
        # Drain non-cancel events
        for _ in range(4):
            await mock_broker.poll_event()
        n = await mock_broker.cancel_all()
        assert n == 2
        # Both orders should now be cancelled
        assert mock_broker.working_order_ids == []


class TestMockBrokerPolling:
    @pytest.mark.asyncio
    async def test_poll_event_empty_queue(self, mock_broker: MockBroker) -> None:
        evt = await mock_broker.poll_event()
        assert evt is None

    @pytest.mark.asyncio
    async def test_poll_event_with_timeout(self, mock_broker: MockBroker) -> None:
        # No events queued; with non-zero timeout, returns None after sleep
        evt = await mock_broker.poll_event(timeout_s=0.01)
        assert evt is None

    @pytest.mark.asyncio
    async def test_order_state_introspection(self, mock_broker: MockBroker) -> None:
        req = make_order_request(quantity=1)
        order_id = await mock_broker.place_order(req)
        state = mock_broker.order_state(order_id)
        assert state is not None and state.order_id == order_id
        assert mock_broker.order_state("missing") is None


def test_new_trace_id_is_uuid() -> None:
    import uuid as _uuid

    tid = new_trace_id()
    parsed = _uuid.UUID(tid)
    assert str(parsed) == tid


def test_order_action_enum_values() -> None:
    # Sanity: enum string values match what we serialise
    assert OrderAction.BUY.value == "BUY"
    assert OrderAction.SELL.value == "SELL"


def test_order_request_is_frozen() -> None:
    from dataclasses import FrozenInstanceError

    req = make_order_request()
    with pytest.raises(FrozenInstanceError):
        cast(OrderRequest, req).quantity = 99  # type: ignore[misc]
