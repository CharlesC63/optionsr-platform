"""BrokerProtocol + MockBroker.

Defines the minimal IBKR-compatible surface the Execution Agent uses to talk
to a broker. The :class:`MockBroker` implements the same surface backed by
deterministic in-memory queues so the agent code is identical against IBKR
and inside unit tests.

Surface chosen to match ``ib_async`` (`ib_insync` successor) closely enough
that swapping to a real ``IB`` instance is a one-line change. We intentionally
expose async methods even when the underlying ib_async call is sync — the
production wrapper uses :func:`asyncio.to_thread` so the agent never blocks.

The protocol:

    qualify_contracts(legs)        — resolve contract IDs for combo legs
    place_order(req)               — submit a single combo BAG order
    cancel_order(order_id)         — cancel a working order
    cancel_all()                   — cancel everything (circuit breaker)
    poll_event()                   — drain one BrokerEvent from the queue

Test injection helpers (MockBroker only):

    queue_fill / queue_partial_fill / queue_reject / queue_timeout
"""

from __future__ import annotations

import asyncio
import datetime
import enum
import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Public data classes
# ---------------------------------------------------------------------------


class OrderAction(str, enum.Enum):
    """Combo-level direction."""

    BUY = "BUY"
    SELL = "SELL"


class BrokerEventType(str, enum.Enum):
    """Async broker event categories."""

    FILL = "fill"
    PARTIAL_FILL = "partial_fill"
    REJECT = "reject"
    SUBMITTED = "submitted"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


@dataclass(frozen=True)
class LegSpec:
    """Per-leg combo spec (matches schema ``trade_approval.legs[*]``)."""

    symbol: str
    sec_type: str  # OPT | STK | FUT
    expiry: str  # YYYYMMDD or "" for stock
    right: str  # C | P | "" (stock)
    strike: str  # decimal string or "0.00" for stock
    action: str  # BUY | SELL  (per-leg direction)
    ratio: int  # combo leg ratio
    exchange: str = "SMART"
    currency: str = "USD"
    # F-G-08: IBKR contract id resolved by ``qualify_contracts``. ``None``
    # before qualification, populated post-qualify so downstream order
    # placement (and reconciliation against IBKR position reports) can
    # match by ``conId`` instead of fragile (symbol, expiry, strike) tuples.
    con_id: int | None = None

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> LegSpec:
        """Build a LegSpec from a trade_approval legs[*] dict."""
        return cls(
            symbol=str(payload["symbol"]),
            sec_type=str(payload["sec_type"]),
            expiry=str(payload.get("expiry", "")),
            right=str(payload.get("right", "")),
            strike=str(payload.get("strike", "0.00")),
            action=str(payload["action"]),
            ratio=int(payload["ratio"]),
            exchange=str(payload.get("exchange", "SMART")),
            currency=str(payload.get("currency", "USD")),
            con_id=(int(payload["con_id"]) if payload.get("con_id") is not None else None),
        )


@dataclass(frozen=True)
class OrderRequest:
    """A single combo order request submitted to the broker."""

    trade_id: str  # UUID4 from TradeApproval
    underlying: str
    action: OrderAction  # combo-level direction
    quantity: int  # number of combos
    limit_price: str  # decimal string, debit positive
    legs: tuple[LegSpec, ...]
    order_type: str = "LMT"
    tif: str = "DAY"
    trace_id: str = ""
    expected_mid: str | None = None  # mid at submission for slippage measurement
    # F-G-08: combo-order non-guaranteed flag. IBKR exposes this as the BAG
    # ``nonGuaranteed`` attribute -- when ``True`` (the default for our
    # multi-leg debit / credit spreads) IBKR is allowed to leg into the
    # combo, otherwise it must fill all legs at once or none. Defaulting
    # ``True`` matches Wave-3 broker policy (we accept legging risk in
    # exchange for a higher fill rate on illiquid spreads).
    non_guaranteed: bool = True


@dataclass(frozen=True)
class BrokerEvent:
    """An async event emitted by the broker (fill, reject, etc.)."""

    event_type: BrokerEventType
    order_id: str  # broker-assigned order id
    trade_id: str  # echo of OrderRequest.trade_id
    occurred_at: datetime.datetime
    fill_price: str | None = None
    fill_quantity: int | None = None
    perm_id: int | None = None
    error_code: int | None = None
    error_msg: str | None = None
    rejection_category: str | None = None
    bid_ask_spread: str | None = None  # at fill time, decimal string


@dataclass
class _MockOrderState:
    """Internal: tracks an order inside MockBroker."""

    order_id: str
    request: OrderRequest
    placed_at: datetime.datetime
    cumulative_filled: int = 0
    cancelled: bool = False
    rejected: bool = False


# ---------------------------------------------------------------------------
# IBKR error categorisation (used both by the mock and the production wrapper)
# ---------------------------------------------------------------------------

# Public mapping — agent.py uses this to enrich order_rejected payloads.
IBKR_ERROR_CATEGORY: dict[int, str] = {
    # Margin / sizing
    201: "insufficient_margin",
    202: "insufficient_margin",
    # Market state
    1100: "connection_lost",
    1101: "connection_lost",
    1102: "connection_lost",
    383: "market_closed",
    # Contract issues
    200: "contract_not_found",
    321: "contract_not_found",
    # Pricing
    110: "price_out_of_range",
    386: "price_out_of_range",
    # Duplicates
    103: "duplicate_order",
    104: "duplicate_order",
}


def categorise_error(error_code: int) -> str:
    """Return the rejection_category enum value for an IBKR error code.

    Returns ``"other"`` for unrecognised codes — matches the schema enum
    ``order_rejected.rejection_category``.
    """
    return IBKR_ERROR_CATEGORY.get(error_code, "other")


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


class BrokerProtocol(Protocol):
    """Minimal IBKR-compatible surface.

    Implemented by :class:`MockBroker` for tests and by the IBKR ib_async
    wrapper in production. The Execution Agent never accesses ib_async
    directly; it only goes through this protocol.
    """

    async def qualify_contracts(self, legs: Iterable[LegSpec]) -> list[LegSpec]:
        """Resolve broker contract IDs for *legs*.

        For the mock this is a passthrough; for IBKR it calls
        ``IB.qualifyContractsAsync``.
        """
        ...

    async def place_order(self, req: OrderRequest) -> str:
        """Submit a combo BAG order. Returns the broker-assigned order_id."""
        ...

    async def cancel_order(self, order_id: str) -> None:
        """Cancel a single working order."""
        ...

    async def cancel_all(self) -> int:
        """Cancel all working orders. Returns the number cancelled."""
        ...

    async def poll_event(self, timeout_s: float = 0.0) -> BrokerEvent | None:
        """Return the next broker event, or ``None`` if the queue is empty.

        ``timeout_s`` is an upper bound; implementations may return early.
        """
        ...

    @property
    def working_order_ids(self) -> list[str]:
        """List of order_ids currently working at the broker."""
        ...


# ---------------------------------------------------------------------------
# MockBroker
# ---------------------------------------------------------------------------


class MockBroker:
    """In-memory deterministic broker used in tests.

    Test injection workflow:

        broker = MockBroker()
        broker.queue_fill(price="1.20", quantity=1)
        order_id = await broker.place_order(req)
        evt = await broker.poll_event()  # → BrokerEventType.FILL

    Each ``queue_*`` call enqueues a *response* that will be paired with the
    next inbound :meth:`place_order`. Calls without a queued response default
    to a fill at the limit price (deterministic, no random behaviour).

    The mock also exposes :attr:`working_order_ids` so the agent can assert
    invariants like "after circuit breaker, working orders == 0".
    """

    def __init__(self) -> None:
        self._orders: dict[str, _MockOrderState] = {}
        self._events: deque[BrokerEvent] = deque()
        self._response_queue: deque[dict[str, Any]] = deque()
        self._next_order_id = 1000
        self._lock = asyncio.Lock()

    # -- test injection -------------------------------------------------

    def queue_fill(
        self,
        price: str | None = None,
        quantity: int | None = None,
        bid_ask_spread: str | None = None,
    ) -> None:
        """Queue a full-fill response for the next placeOrder."""
        self._response_queue.append(
            {
                "type": BrokerEventType.FILL,
                "price": price,
                "quantity": quantity,
                "bid_ask_spread": bid_ask_spread,
            }
        )

    def queue_partial_fill(
        self,
        price: str,
        quantity: int,
        bid_ask_spread: str | None = None,
    ) -> None:
        """Queue a partial-fill response (does not reduce working state).

        The remainder remains "working" until cancelled via
        :meth:`cancel_order` / :meth:`cancel_all`.
        """
        self._response_queue.append(
            {
                "type": BrokerEventType.PARTIAL_FILL,
                "price": price,
                "quantity": quantity,
                "bid_ask_spread": bid_ask_spread,
            }
        )

    def queue_reject(self, error_code: int, error_msg: str = "rejected") -> None:
        """Queue a broker reject for the next placeOrder."""
        self._response_queue.append(
            {
                "type": BrokerEventType.REJECT,
                "error_code": error_code,
                "error_msg": error_msg,
            }
        )

    def queue_timeout(self) -> None:
        """Queue a submission timeout (no ack within order_submission_timeout_s)."""
        self._response_queue.append({"type": BrokerEventType.TIMEOUT})

    # -- BrokerProtocol implementation ---------------------------------

    async def qualify_contracts(self, legs: Iterable[LegSpec]) -> list[LegSpec]:
        """Pass-through with synthetic ``con_id`` population.

        F-G-08: production qualifies via ``IB.qualifyContractsAsync`` which
        stamps every contract with a real IBKR ``conId``. To keep tests
        realistic we fabricate a deterministic 9-digit ``con_id`` from the
        contract's natural key so downstream consumers can rely on the
        attribute being set after qualification.
        """
        out: list[LegSpec] = []
        for leg in legs:
            if leg.con_id is not None:
                out.append(leg)
                continue
            natural_key = (
                leg.symbol,
                leg.sec_type,
                leg.expiry,
                leg.right,
                leg.strike,
                leg.exchange,
                leg.currency,
            )
            con_id = abs(hash(natural_key)) % 10**9
            out.append(
                LegSpec(
                    symbol=leg.symbol,
                    sec_type=leg.sec_type,
                    expiry=leg.expiry,
                    right=leg.right,
                    strike=leg.strike,
                    action=leg.action,
                    ratio=leg.ratio,
                    exchange=leg.exchange,
                    currency=leg.currency,
                    con_id=con_id,
                )
            )
        return out

    async def place_order(self, req: OrderRequest) -> str:
        """Submit an order; emit a corresponding event from the queued response.

        If no response is queued, default behaviour is a full fill at the
        limit price. This keeps the mock deterministic but flexible.
        """
        async with self._lock:
            order_id = f"mock-{self._next_order_id}"
            self._next_order_id += 1
            now = datetime.datetime.now(tz=UTC)
            state = _MockOrderState(order_id=order_id, request=req, placed_at=now)
            self._orders[order_id] = state
            # Always emit a SUBMITTED event first
            self._events.append(
                BrokerEvent(
                    event_type=BrokerEventType.SUBMITTED,
                    order_id=order_id,
                    trade_id=req.trade_id,
                    occurred_at=now,
                )
            )

            response = (
                self._response_queue.popleft()
                if self._response_queue
                else {"type": BrokerEventType.FILL}
            )
            response_type: BrokerEventType = response["type"]

            if response_type is BrokerEventType.FILL:
                price = response.get("price") or req.limit_price
                qty_raw = response.get("quantity") or req.quantity
                qty = int(qty_raw)
                state.cumulative_filled = qty
                self._events.append(
                    BrokerEvent(
                        event_type=BrokerEventType.FILL,
                        order_id=order_id,
                        trade_id=req.trade_id,
                        occurred_at=now,
                        fill_price=price,
                        fill_quantity=qty,
                        perm_id=self._next_order_id,
                        bid_ask_spread=response.get("bid_ask_spread"),
                    )
                )
            elif response_type is BrokerEventType.PARTIAL_FILL:
                price = response["price"]
                qty = int(response["quantity"])
                state.cumulative_filled = qty
                self._events.append(
                    BrokerEvent(
                        event_type=BrokerEventType.PARTIAL_FILL,
                        order_id=order_id,
                        trade_id=req.trade_id,
                        occurred_at=now,
                        fill_price=price,
                        fill_quantity=qty,
                        perm_id=self._next_order_id,
                        bid_ask_spread=response.get("bid_ask_spread"),
                    )
                )
            elif response_type is BrokerEventType.REJECT:
                state.rejected = True
                error_code = int(response.get("error_code", 0))
                self._events.append(
                    BrokerEvent(
                        event_type=BrokerEventType.REJECT,
                        order_id=order_id,
                        trade_id=req.trade_id,
                        occurred_at=now,
                        error_code=error_code,
                        error_msg=str(response.get("error_msg", "rejected")),
                        rejection_category=categorise_error(error_code),
                    )
                )
            elif response_type is BrokerEventType.TIMEOUT:
                # Emit a TIMEOUT event but leave the order in working state
                # so the agent can probe cancel paths.
                self._events.append(
                    BrokerEvent(
                        event_type=BrokerEventType.TIMEOUT,
                        order_id=order_id,
                        trade_id=req.trade_id,
                        occurred_at=now,
                    )
                )

            return order_id

    async def cancel_order(self, order_id: str) -> None:
        """Cancel a single order; emit CANCELLED if the order was working."""
        async with self._lock:
            state = self._orders.get(order_id)
            if state is None or state.cancelled or state.rejected:
                return
            if state.cumulative_filled >= state.request.quantity:
                # Already fully filled — no-op
                return
            state.cancelled = True
            self._events.append(
                BrokerEvent(
                    event_type=BrokerEventType.CANCELLED,
                    order_id=order_id,
                    trade_id=state.request.trade_id,
                    occurred_at=datetime.datetime.now(tz=UTC),
                    fill_quantity=state.cumulative_filled,
                )
            )

    async def cancel_all(self) -> int:
        """Cancel all currently working orders. Returns count cancelled."""
        cancelled = 0
        # Snapshot ids so we don't mutate while iterating
        for oid in list(self.working_order_ids):
            await self.cancel_order(oid)
            cancelled += 1
        return cancelled

    async def poll_event(self, timeout_s: float = 0.0) -> BrokerEvent | None:
        """Return the next event, or ``None`` if the queue is empty."""
        if self._events:
            return self._events.popleft()
        if timeout_s > 0:
            await asyncio.sleep(timeout_s)
            if self._events:
                return self._events.popleft()
        return None

    @property
    def working_order_ids(self) -> list[str]:
        """Order IDs whose cumulative_filled < quantity and not cancelled/rejected."""
        out: list[str] = []
        for oid, state in self._orders.items():
            if state.cancelled or state.rejected:
                continue
            if state.cumulative_filled >= state.request.quantity:
                continue
            out.append(oid)
        return out

    # -- diagnostics -----------------------------------------------------

    def order_state(self, order_id: str) -> _MockOrderState | None:
        """Return the (immutable from caller's view) state for an order."""
        return self._orders.get(order_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def new_trace_id() -> str:
    """Return a fresh UUID4 string suitable for trace_id propagation."""
    return str(uuid.uuid4())


__all__ = [
    "IBKR_ERROR_CATEGORY",
    "BrokerEvent",
    "BrokerEventType",
    "BrokerProtocol",
    "LegSpec",
    "MockBroker",
    "OrderAction",
    "OrderRequest",
    "categorise_error",
    "new_trace_id",
]


# Default field for dataclass mutable types — mypy strict requires explicit
# default_factory annotations; we keep this here for future state extensions.
_ = field
