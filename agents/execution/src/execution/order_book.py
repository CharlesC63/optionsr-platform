"""In-memory order book — outstanding/working orders, parents + children.

The order book is the Execution Agent's runtime state for every combo it has
submitted to the broker. Each :class:`Order` represents a parent BAG combo;
its ``children`` list captures per-leg fills as they arrive. The agent uses
the book to:

- Track which orders are working (used by circuit-breaker cancel-all).
- Decide when to cancel a partially-filled order whose grace window has
  expired.
- Match async broker events back to a trade_id and trace_id.
- Snapshot the book to Postgres ``execution_order_book``.

The class is intentionally non-async — concurrent access is mediated by the
agent's asyncio loop (single-threaded). Tests cover the happy path plus the
partial-fill and cancel-all paths.
"""

from __future__ import annotations

import datetime
import enum
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from execution.broker import LegSpec, OrderRequest

UTC = datetime.UTC


class OrderStatus(str, enum.Enum):
    """Lifecycle states for an order in the book."""

    PENDING = "pending"  # built but not yet submitted
    SUBMITTED = "submitted"  # submitted, awaiting first fill
    PARTIAL = "partial_fill"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


@dataclass
class ChildFill:
    """A single fill event for a parent order.

    Multiple ChildFills accumulate against a parent on partial fills until
    cumulative_quantity equals the parent's requested quantity.
    """

    fill_price: str
    fill_quantity: int
    occurred_at: datetime.datetime
    perm_id: int | None = None


@dataclass
class Order:
    """An order in the book.

    Attributes:
        trade_id: From the originating ``trade_approval``.
        order_id: Broker-assigned identifier (set after place_order).
        request: The :class:`OrderRequest` we sent.
        status: Current lifecycle state.
        children: Per-fill list (each represents a partial or full fill).
        submitted_at: When the agent called placeOrder.
        last_event_at: Timestamp of the most recent broker event.
        cumulative_filled: Sum of children quantities (cached for speed).
        rejection_code: IBKR error code if rejected.
        rejection_msg: IBKR error message if rejected.
        trace_id: Propagated from trade_approval.
    """

    trade_id: str
    order_id: str | None
    request: OrderRequest
    status: OrderStatus = OrderStatus.PENDING
    children: list[ChildFill] = field(default_factory=list)
    submitted_at: datetime.datetime | None = None
    last_event_at: datetime.datetime | None = None
    cumulative_filled: int = 0
    rejection_code: int | None = None
    rejection_msg: str | None = None
    trace_id: str = ""
    signal_id: str = ""
    sleeve_id: str = ""

    @property
    def quantity(self) -> int:
        """Convenience: parent requested quantity."""
        return self.request.quantity

    @property
    def remaining(self) -> int:
        """Quantity still working."""
        return max(0, self.quantity - self.cumulative_filled)

    @property
    def is_terminal(self) -> bool:
        """True if the order has reached a terminal state."""
        return self.status in {
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
            OrderStatus.EXPIRED,
        }

    @property
    def legs(self) -> tuple[LegSpec, ...]:
        """Convenience: parent leg specs."""
        return self.request.legs

    def average_fill_price(self) -> str | None:
        """Quantity-weighted mean fill price across children, or None."""
        if not self.children:
            return None
        total_qty = sum(c.fill_quantity for c in self.children)
        if total_qty <= 0:
            return None
        weighted = sum(float(c.fill_price) * c.fill_quantity for c in self.children)
        return f"{weighted / total_qty:.4f}"


class OrderBook:
    """Indexed in-memory store of orders.

    Two indices are maintained:

    - ``by_trade_id`` (primary): UUID-keyed lookup for the agent's dedup +
      idempotency story. Each trade_id is unique across the book.
    - ``by_order_id``: broker-assigned id → trade_id, for matching async
      events back to the parent.
    """

    def __init__(self) -> None:
        self._by_trade_id: dict[str, Order] = {}
        self._by_order_id: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def add_pending(
        self,
        trade_id: str,
        request: OrderRequest,
        *,
        signal_id: str = "",
        sleeve_id: str = "",
        trace_id: str = "",
    ) -> Order:
        """Insert a new pending order (idempotent on trade_id).

        If a record for *trade_id* already exists, returns the existing
        record without modification. This mirrors the dedup_key contract on
        the inbox.
        """
        existing = self._by_trade_id.get(trade_id)
        if existing is not None:
            return existing
        order = Order(
            trade_id=trade_id,
            order_id=None,
            request=request,
            signal_id=signal_id,
            sleeve_id=sleeve_id,
            trace_id=trace_id,
        )
        self._by_trade_id[trade_id] = order
        return order

    def mark_submitted(self, trade_id: str, order_id: str) -> Order:
        """Bind a broker order_id and transition to SUBMITTED."""
        order = self._require(trade_id)
        order.order_id = order_id
        order.status = OrderStatus.SUBMITTED
        now = datetime.datetime.now(tz=UTC)
        order.submitted_at = now
        order.last_event_at = now
        self._by_order_id[order_id] = trade_id
        return order

    def record_fill(
        self,
        order_id: str,
        fill_price: str,
        fill_quantity: int,
        occurred_at: datetime.datetime,
        perm_id: int | None = None,
    ) -> Order:
        """Append a fill (full or partial) and update parent status."""
        order = self._require_by_order_id(order_id)
        order.children.append(
            ChildFill(
                fill_price=fill_price,
                fill_quantity=fill_quantity,
                occurred_at=occurred_at,
                perm_id=perm_id,
            )
        )
        order.cumulative_filled += fill_quantity
        order.last_event_at = occurred_at
        if order.cumulative_filled >= order.quantity:
            order.status = OrderStatus.FILLED
        else:
            order.status = OrderStatus.PARTIAL
        return order

    def mark_cancelled(self, order_id: str, occurred_at: datetime.datetime) -> Order:
        """Mark an order CANCELLED."""
        order = self._require_by_order_id(order_id)
        # If it had partial fills, keep cumulative_filled but transition state
        order.status = OrderStatus.CANCELLED
        order.last_event_at = occurred_at
        return order

    def mark_rejected(
        self,
        trade_id: str,
        error_code: int,
        error_msg: str,
        occurred_at: datetime.datetime,
        order_id: str | None = None,
    ) -> Order:
        """Mark an order REJECTED."""
        order = self._require(trade_id)
        order.status = OrderStatus.REJECTED
        order.rejection_code = error_code
        order.rejection_msg = error_msg
        order.last_event_at = occurred_at
        if order_id is not None:
            order.order_id = order_id
            self._by_order_id[order_id] = trade_id
        return order

    def mark_expired(self, trade_id: str, occurred_at: datetime.datetime) -> Order:
        """Mark an order EXPIRED (e.g. EOD flatten flushed remainder)."""
        order = self._require(trade_id)
        order.status = OrderStatus.EXPIRED
        order.last_event_at = occurred_at
        return order

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get(self, trade_id: str) -> Order | None:
        """Return the order for *trade_id* or ``None``."""
        return self._by_trade_id.get(trade_id)

    def get_by_order_id(self, order_id: str) -> Order | None:
        """Return the order for *order_id* or ``None``."""
        trade_id = self._by_order_id.get(order_id)
        if trade_id is None:
            return None
        return self._by_trade_id.get(trade_id)

    def working_orders(self) -> list[Order]:
        """Return all orders not yet in a terminal state."""
        return [o for o in self._by_trade_id.values() if not o.is_terminal]

    def all_orders(self) -> list[Order]:
        """Return every tracked order (including terminal ones)."""
        return list(self._by_trade_id.values())

    def __len__(self) -> int:
        return len(self._by_trade_id)

    def __contains__(self, trade_id: object) -> bool:
        return isinstance(trade_id, str) and trade_id in self._by_trade_id

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _require(self, trade_id: str) -> Order:
        order = self._by_trade_id.get(trade_id)
        if order is None:
            raise KeyError(f"trade_id {trade_id!r} not in order book")
        return order

    def _require_by_order_id(self, order_id: str) -> Order:
        order = self.get_by_order_id(order_id)
        if order is None:
            raise KeyError(f"order_id {order_id!r} not in order book")
        return order

    def to_snapshot(self) -> list[dict[str, Any]]:
        """Serialise the book as a list of dicts for persistence."""
        return [
            {
                "trade_id": o.trade_id,
                "order_id": o.order_id,
                "underlying": o.request.underlying,
                "action": o.request.action.value,
                "quantity": o.quantity,
                "limit_price": o.request.limit_price,
                "status": o.status.value,
                "cumulative_filled": o.cumulative_filled,
                "submitted_at": o.submitted_at.isoformat() if o.submitted_at else None,
                "last_event_at": o.last_event_at.isoformat() if o.last_event_at else None,
                "rejection_code": o.rejection_code,
                "rejection_msg": o.rejection_msg,
                "trace_id": o.trace_id,
                "signal_id": o.signal_id,
                "sleeve_id": o.sleeve_id,
                "n_children": len(o.children),
                "average_fill_price": o.average_fill_price(),
            }
            for o in self.all_orders()
        ]


def working_trade_ids(book: OrderBook) -> list[str]:
    """Convenience: trade_ids of orders currently in working state.

    Used by the agent's circuit-breaker handler to feed cancel_order calls.
    """
    return [o.trade_id for o in book.working_orders()]


def working_order_ids(book: OrderBook) -> list[str]:
    """Convenience: broker order_ids of working orders."""
    return [o.order_id for o in book.working_orders() if o.order_id is not None]


__all__ = [
    "ChildFill",
    "Order",
    "OrderBook",
    "OrderStatus",
    "working_order_ids",
    "working_trade_ids",
]


# Suppress unused-import warning under strict mypy (LegSpec / Iterable are
# used only in annotations / docstrings).
_ = (LegSpec, Iterable)
