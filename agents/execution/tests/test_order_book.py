"""Unit tests for order_book.py — Order, OrderBook, OrderStatus."""

from __future__ import annotations

import datetime

import pytest
from execution.order_book import (
    Order,
    OrderBook,
    OrderStatus,
    working_order_ids,
    working_trade_ids,
)

try:
    from agents.execution.tests.factories import make_order_request
except ImportError:
    from factories import make_order_request  # type: ignore[no-redef]

UTC = datetime.UTC


@pytest.fixture
def book() -> OrderBook:
    return OrderBook()


class TestOrderBookAdd:
    def test_add_pending_basic(self, book: OrderBook) -> None:
        req = make_order_request(quantity=2)
        o = book.add_pending(req.trade_id, req, signal_id="sig-1", sleeve_id="A")
        assert isinstance(o, Order)
        assert o.status is OrderStatus.PENDING
        assert o.trade_id == req.trade_id
        assert len(book) == 1

    def test_add_pending_idempotent(self, book: OrderBook) -> None:
        req = make_order_request()
        o1 = book.add_pending(req.trade_id, req)
        o2 = book.add_pending(req.trade_id, req)  # duplicate
        assert o1 is o2
        assert len(book) == 1

    def test_contains(self, book: OrderBook) -> None:
        req = make_order_request()
        book.add_pending(req.trade_id, req)
        assert req.trade_id in book
        assert "missing" not in book
        assert 123 not in book


class TestOrderBookSubmit:
    def test_mark_submitted_transitions(self, book: OrderBook) -> None:
        req = make_order_request()
        book.add_pending(req.trade_id, req)
        o = book.mark_submitted(req.trade_id, "ibkr-99")
        assert o.status is OrderStatus.SUBMITTED
        assert o.order_id == "ibkr-99"
        assert o.submitted_at is not None
        # Reverse index must work
        assert book.get_by_order_id("ibkr-99") is o

    def test_mark_submitted_unknown(self, book: OrderBook) -> None:
        with pytest.raises(KeyError):
            book.mark_submitted("nope", "x")


class TestOrderBookFills:
    def test_full_fill_marks_filled(self, book: OrderBook) -> None:
        req = make_order_request(quantity=2)
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "x-1")
        now = datetime.datetime.now(tz=UTC)
        o = book.record_fill("x-1", "1.20", 2, now)
        assert o.status is OrderStatus.FILLED
        assert o.cumulative_filled == 2
        assert o.is_terminal is True

    def test_partial_fill_keeps_working(self, book: OrderBook) -> None:
        req = make_order_request(quantity=2)
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "x-2")
        now = datetime.datetime.now(tz=UTC)
        o = book.record_fill("x-2", "1.20", 1, now)
        assert o.status is OrderStatus.PARTIAL
        assert o.cumulative_filled == 1
        assert o.remaining == 1

    def test_two_partial_fills_become_full(self, book: OrderBook) -> None:
        req = make_order_request(quantity=3)
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "x-3")
        now = datetime.datetime.now(tz=UTC)
        book.record_fill("x-3", "1.10", 1, now)
        o = book.record_fill("x-3", "1.20", 2, now)
        assert o.status is OrderStatus.FILLED
        assert o.cumulative_filled == 3
        # Average fill price is qty-weighted
        avg = o.average_fill_price()
        assert avg is not None
        # 1*1.10 + 2*1.20 = 3.50, /3 = 1.1667
        assert avg.startswith("1.166") or avg.startswith("1.167")

    def test_record_fill_unknown_order(self, book: OrderBook) -> None:
        with pytest.raises(KeyError):
            book.record_fill("missing", "1.0", 1, datetime.datetime.now(tz=UTC))


class TestOrderBookCancellation:
    def test_mark_cancelled(self, book: OrderBook) -> None:
        req = make_order_request(quantity=2)
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "x-c")
        now = datetime.datetime.now(tz=UTC)
        o = book.mark_cancelled("x-c", now)
        assert o.status is OrderStatus.CANCELLED
        assert o.is_terminal is True

    def test_mark_cancelled_after_partial_keeps_qty(self, book: OrderBook) -> None:
        req = make_order_request(quantity=3)
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "x-cc")
        now = datetime.datetime.now(tz=UTC)
        book.record_fill("x-cc", "1.0", 1, now)
        o = book.mark_cancelled("x-cc", now)
        assert o.status is OrderStatus.CANCELLED
        assert o.cumulative_filled == 1


class TestOrderBookRejection:
    def test_mark_rejected_with_order_id(self, book: OrderBook) -> None:
        req = make_order_request()
        book.add_pending(req.trade_id, req)
        now = datetime.datetime.now(tz=UTC)
        o = book.mark_rejected(req.trade_id, 201, "insufficient margin", now, order_id="ibkr-r")
        assert o.status is OrderStatus.REJECTED
        assert o.rejection_code == 201
        assert o.rejection_msg == "insufficient margin"
        assert book.get_by_order_id("ibkr-r") is o

    def test_mark_rejected_without_order_id(self, book: OrderBook) -> None:
        req = make_order_request()
        book.add_pending(req.trade_id, req)
        now = datetime.datetime.now(tz=UTC)
        o = book.mark_rejected(req.trade_id, 110, "price out", now)
        assert o.status is OrderStatus.REJECTED
        assert o.order_id is None


class TestOrderBookExpire:
    def test_mark_expired(self, book: OrderBook) -> None:
        req = make_order_request()
        book.add_pending(req.trade_id, req)
        now = datetime.datetime.now(tz=UTC)
        o = book.mark_expired(req.trade_id, now)
        assert o.status is OrderStatus.EXPIRED
        assert o.is_terminal is True


class TestOrderBookQueries:
    def test_working_orders_excludes_terminal(self, book: OrderBook) -> None:
        req1 = make_order_request()
        req2 = make_order_request()
        book.add_pending(req1.trade_id, req1)
        book.add_pending(req2.trade_id, req2)
        book.mark_submitted(req1.trade_id, "x1")
        book.mark_submitted(req2.trade_id, "x2")
        now = datetime.datetime.now(tz=UTC)
        book.record_fill("x1", "1.0", 1, now)  # full → terminal
        working = book.working_orders()
        assert [o.trade_id for o in working] == [req2.trade_id]

    def test_working_trade_ids_helper(self, book: OrderBook) -> None:
        req = make_order_request()
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "x")
        assert working_trade_ids(book) == [req.trade_id]

    def test_working_order_ids_helper(self, book: OrderBook) -> None:
        req = make_order_request()
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "y")
        assert working_order_ids(book) == ["y"]

    def test_get_returns_none_for_missing(self, book: OrderBook) -> None:
        assert book.get("missing") is None
        assert book.get_by_order_id("missing") is None

    def test_all_orders_includes_terminal(self, book: OrderBook) -> None:
        req = make_order_request()
        book.add_pending(req.trade_id, req)
        book.mark_submitted(req.trade_id, "x")
        now = datetime.datetime.now(tz=UTC)
        book.record_fill("x", "1.0", 1, now)
        assert len(book.all_orders()) == 1


class TestSnapshot:
    def test_snapshot_has_expected_fields(self, book: OrderBook) -> None:
        req = make_order_request(quantity=2)
        book.add_pending(req.trade_id, req, signal_id="s", sleeve_id="A")
        book.mark_submitted(req.trade_id, "ord-1")
        snap = book.to_snapshot()
        assert len(snap) == 1
        row = snap[0]
        # Must have all the columns the agent's ON CONFLICT row expects
        for key in (
            "trade_id",
            "order_id",
            "underlying",
            "action",
            "quantity",
            "limit_price",
            "status",
            "cumulative_filled",
            "submitted_at",
            "last_event_at",
            "rejection_code",
            "rejection_msg",
            "trace_id",
            "signal_id",
            "sleeve_id",
            "n_children",
            "average_fill_price",
        ):
            assert key in row, f"snapshot missing key {key!r}"


class TestOrderProperties:
    def test_quantity_and_remaining(self, book: OrderBook) -> None:
        req = make_order_request(quantity=5)
        o = book.add_pending(req.trade_id, req)
        assert o.quantity == 5
        assert o.remaining == 5
        o.cumulative_filled = 3
        assert o.remaining == 2

    def test_legs_property(self, book: OrderBook) -> None:
        req = make_order_request()
        o = book.add_pending(req.trade_id, req)
        assert len(o.legs) == 2

    def test_average_fill_price_empty_returns_none(self, book: OrderBook) -> None:
        req = make_order_request()
        o = book.add_pending(req.trade_id, req)
        assert o.average_fill_price() is None
