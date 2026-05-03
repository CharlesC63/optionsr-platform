"""IBKRBroker — production BrokerProtocol implementation backed by ib_async.

Wraps a single :class:`ib_async.IB` client connected to Trader Workstation
(default paper port 7497) and translates ib_async events into
:class:`~execution.broker.BrokerEvent` records that the Execution Agent's
event pump consumes through the same surface as :class:`MockBroker`.

Design points worth calling out:

- ``ib_async`` is imported lazily at construction time so installations that
  only need the mock broker do not require the optional ``ibkr`` extra.
- All interaction with the IB client is funnelled through a single asyncio
  lock around connect / disconnect to make the lifecycle calls re-entrant
  safe under supervisor restarts.
- IBKR delivers order updates on three event handlers (``statusEvent``,
  ``fillEvent``, ``commissionReportEvent``) plus the top-level
  ``IB.errorEvent``. We bind each once at ``connect`` time, dedupe SUBMITTED
  per order, and translate every terminal status into the matching
  :class:`BrokerEventType` so the agent sees an event stream that is
  byte-for-byte compatible with the mock.
"""

from __future__ import annotations

import asyncio
import datetime
import importlib
import os
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

from execution.broker import (
    BrokerEvent,
    BrokerEventType,
    LegSpec,
    OrderRequest,
    categorise_error,
)

if TYPE_CHECKING:  # pragma: no cover — typing only
    from ib_async import IB, Trade

UTC = datetime.UTC

# Final IBKR statuses that imply the order is no longer working.
_DONE_STATUSES: frozenset[str] = frozenset(
    {"Cancelled", "ApiCancelled", "Inactive", "Rejected", "Filled"}
)
# Statuses that map to a SUBMITTED BrokerEvent (deduped per order).
_SUBMITTED_STATUSES: frozenset[str] = frozenset({"PendingSubmit", "PreSubmitted", "Submitted"})
# Statuses that map to a CANCELLED BrokerEvent.
_CANCELLED_STATUSES: frozenset[str] = frozenset({"Cancelled", "ApiCancelled", "Inactive"})
# IBKR error codes that signal a connection-state event rather than an
# order-level reject. We surface them as TIMEOUT for any in-flight orders.
_CONNECTION_ERROR_CODES: frozenset[int] = frozenset({1100, 1101, 1102})


@dataclass
class _OrderRecord:
    """Per-order bookkeeping kept alongside the ib_async :class:`Trade`."""

    trade_id: str
    request: OrderRequest
    contract: Any = None
    submitted_emitted: bool = False
    last_filled: int = 0
    terminal_emitted: bool = False
    fills: list[BrokerEvent] = field(default_factory=list)


class LiveTradingNotAuthorizedError(RuntimeError):
    """Raised when an order would go to a live account without explicit opt-in.

    The Execution Agent's hard safety gate requires *both* ``ibkr_is_paper=True``
    in policy *or* the operator setting ``OPTIONSR_LIVE=true`` before any live
    order is allowed. This belt-and-suspenders check is enforced inside
    :meth:`IBKRBroker.place_order` so every order submission path —
    including future callers we haven't yet imagined — must clear it.
    """


class IBKRBroker:
    """:class:`BrokerProtocol` implementation backed by ``ib_async``."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 7497,
        client_id: int = 7,
        connect_timeout_s: float = 10.0,
        order_timeout_s: float = 30.0,
        account: str | None = None,
        is_paper: bool = True,
        logger: structlog.stdlib.BoundLogger | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._client_id = client_id
        self._connect_timeout_s = connect_timeout_s
        self._order_timeout_s = order_timeout_s
        self._account = account
        self._is_paper = is_paper
        self._log = logger if logger is not None else structlog.get_logger("ibkr_broker")

        ib_async = importlib.import_module("ib_async")
        self._ib_async = ib_async
        self._ib: IB = ib_async.IB()

        self._lifecycle_lock = asyncio.Lock()
        self._events: deque[BrokerEvent] = deque()
        self._records: dict[str, _OrderRecord] = {}
        self._trades: dict[str, Trade] = {}
        self._handlers_wired = False

        self._wire_global_handlers()

    # ------------------------------------------------------------------
    # Lifecycle (used by ExecutionAgent.start / stop)
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        """Connect to Trader Workstation if not already connected."""
        async with self._lifecycle_lock:
            if self._ib.isConnected():
                return
            await self._do_connect()

    async def disconnect(self) -> None:
        """Disconnect cleanly. Idempotent."""
        async with self._lifecycle_lock:
            if not self._ib.isConnected():
                return
            try:
                self._ib.disconnect()
            except Exception as exc:  # pragma: no cover — defensive
                self._log.warning("ibkr_disconnect_error", error=str(exc))

    async def is_connected(self) -> bool:
        """Return True if the underlying IB client reports a live connection."""
        return bool(self._ib.isConnected())

    async def _do_connect(self) -> None:
        """Perform the actual connect handshake with bounded retries.

        Caller must hold :attr:`_lifecycle_lock`.
        """
        backoffs: tuple[float, ...] = (1.0, 2.0, 4.0)
        last_exc: Exception | None = None
        for attempt in range(len(backoffs) + 1):
            try:
                await asyncio.wait_for(
                    self._ib.connectAsync(
                        host=self._host,
                        port=self._port,
                        clientId=self._client_id,
                    ),
                    timeout=self._connect_timeout_s,
                )
                self._log.info(
                    "ibkr_connected",
                    host=self._host,
                    port=self._port,
                    client_id=self._client_id,
                )
                return
            except Exception as exc:
                last_exc = exc
                if attempt >= len(backoffs):
                    break
                backoff = backoffs[attempt]
                self._log.warning(
                    "ibkr_connect_failed",
                    attempt=attempt + 1,
                    backoff_s=backoff,
                    error=str(exc),
                )
                await asyncio.sleep(backoff)
        assert last_exc is not None
        raise ConnectionError(
            f"failed to connect to IBKR at {self._host}:{self._port} after retries"
        ) from last_exc

    # ------------------------------------------------------------------
    # Handler wiring
    # ------------------------------------------------------------------

    def _wire_global_handlers(self) -> None:
        """Bind top-level IB events once at construction time."""
        if self._handlers_wired:
            return
        self._ib.errorEvent += self._on_error
        self._ib.disconnectedEvent += self._on_disconnected
        self._handlers_wired = True

    def _wire_trade_handlers(self, trade: Trade) -> None:
        """Bind per-trade event handlers for an outbound order."""
        trade.statusEvent += self._on_status
        trade.fillEvent += self._on_fill
        trade.commissionReportEvent += self._on_commission

    # ------------------------------------------------------------------
    # BrokerProtocol surface
    # ------------------------------------------------------------------

    async def qualify_contracts(self, legs: Iterable[LegSpec]) -> list[LegSpec]:
        """Qualify each leg via ``IB.qualifyContractsAsync`` and copy ``conId``."""
        leg_list = list(legs)
        if not leg_list:
            return []
        contracts: list[Any] = []
        for leg in leg_list:
            contracts.append(self._build_contract(leg))
        qualified = await self._ib.qualifyContractsAsync(*contracts)
        if len(qualified) != len(leg_list):
            raise ValueError(
                "qualify_contracts: IBKR returned wrong number of contracts "
                f"({len(qualified)} vs {len(leg_list)})"
            )
        out: list[LegSpec] = []
        for leg, contract in zip(leg_list, qualified, strict=True):
            con_id = getattr(contract, "conId", 0) or 0
            if not con_id:
                raise ValueError(
                    f"qualify_contracts: no conId for "
                    f"({leg.symbol!r}, {leg.expiry!r}, {leg.strike!r}, {leg.right!r})"
                )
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
                    con_id=int(con_id),
                )
            )
        return out

    def _assert_live_trading_authorized(self) -> None:
        """Hard safety gate: refuse live orders without belt-and-suspenders opt-in.

        Two conditions must both be met for a live order to proceed:

        1. ``self._is_paper`` is True (configured paper mode), OR
        2. ``OPTIONSR_LIVE=true`` is set in the environment (operator opt-in).

        Both layers exist so a misconfigured policy file alone cannot push a
        live order, and an unset env var alone cannot either. The gate fires
        on every ``place_order`` invocation.
        """
        if self._is_paper:
            return
        env_flag = os.environ.get("OPTIONSR_LIVE", "").strip().lower()
        if env_flag != "true":
            raise LiveTradingNotAuthorizedError(
                "live trading is not authorized: ibkr_is_paper=False but "
                "OPTIONSR_LIVE != 'true' in environment. Refusing to place order. "
                "Set OPTIONSR_LIVE=true explicitly to enable live trading."
            )

    async def place_order(self, req: OrderRequest) -> str:
        """Submit a combo BAG limit order. Returns the IBKR order id as a string."""
        self._assert_live_trading_authorized()
        contract = self._build_bag_contract(req)
        order = self._build_limit_order(req)
        trade = self._ib.placeOrder(contract, order)
        order_id = str(trade.order.orderId)
        self._records[order_id] = _OrderRecord(
            trade_id=req.trade_id,
            request=req,
            contract=contract,
        )
        self._trades[order_id] = trade
        self._wire_trade_handlers(trade)

        try:
            await asyncio.wait_for(self._wait_for_ack(order_id), timeout=self._order_timeout_s)
        except TimeoutError:
            self._log.warning(
                "ibkr_place_order_timeout",
                order_id=order_id,
                trade_id=req.trade_id,
            )
            self._enqueue(
                BrokerEvent(
                    event_type=BrokerEventType.TIMEOUT,
                    order_id=order_id,
                    trade_id=req.trade_id,
                    occurred_at=_now(),
                )
            )
        return order_id

    async def cancel_order(self, order_id: str) -> None:
        """Cancel a single working order. Idempotent if not working."""
        trade = self._trades.get(order_id)
        if trade is None:
            return
        if trade.isDone():
            return
        try:
            self._ib.cancelOrder(trade.order)
        except Exception as exc:  # pragma: no cover — defensive
            self._log.warning(
                "ibkr_cancel_order_error",
                order_id=order_id,
                error=str(exc),
            )

    async def cancel_all(self) -> int:
        """Cancel every working order. Returns the count cancelled."""
        ids = list(self.working_order_ids)
        for oid in ids:
            await self.cancel_order(oid)
        return len(ids)

    async def modify_order(
        self,
        order_id: str,
        *,
        limit_price: str | None = None,
        quantity: int | None = None,
    ) -> None:
        """Modify a working order's limit price and/or quantity.

        ib_async modifies via re-``placeOrder`` of the same ``Order`` object
        with mutated fields — the IBKR API treats it as a replace-in-place
        keyed by ``orderId``. Idempotent if the order is no longer working.

        Raises:
            KeyError: if *order_id* is unknown to this broker instance.
            ValueError: if neither field is supplied.
        """
        if limit_price is None and quantity is None:
            raise ValueError("modify_order requires at least one of limit_price/quantity")
        trade = self._trades.get(order_id)
        record = self._records.get(order_id)
        if trade is None or record is None:
            raise KeyError(f"order_id {order_id!r} not known to this broker")
        if trade.isDone():
            return
        order = trade.order
        contract = record.contract
        if limit_price is not None:
            order.lmtPrice = float(limit_price)
        if quantity is not None:
            order.totalQuantity = int(quantity)
        try:
            self._ib.placeOrder(contract, order)
        except Exception as exc:  # pragma: no cover — defensive
            self._log.warning(
                "ibkr_modify_order_error",
                order_id=order_id,
                error=str(exc),
            )

    async def get_order_status(self, order_id: str) -> dict[str, Any]:
        """Return a snapshot of an order's current IBKR status.

        Returns a serialisable dict with the live IBKR ``OrderStatus`` fields
        plus the broker's bookkeeping (``trade_id``, ``terminal_emitted``).

        Raises:
            KeyError: if *order_id* is unknown to this broker instance.
        """
        trade = self._trades.get(order_id)
        record = self._records.get(order_id)
        if trade is None or record is None:
            raise KeyError(f"order_id {order_id!r} not known to this broker")
        os_ = trade.orderStatus
        return {
            "order_id": order_id,
            "trade_id": record.trade_id,
            "status": getattr(os_, "status", "Unknown"),
            "filled": int(getattr(os_, "filled", 0) or 0),
            "remaining": int(getattr(os_, "remaining", 0) or 0),
            "avg_fill_price": _fmt_price(float(getattr(os_, "avgFillPrice", 0.0) or 0.0)),
            "perm_id": int(getattr(trade.order, "permId", 0) or 0) or None,
            "is_done": bool(trade.isDone()),
            "terminal_emitted": record.terminal_emitted,
        }

    async def get_fills_since(self, since: datetime.datetime) -> list[BrokerEvent]:
        """Return all FILL / PARTIAL_FILL events recorded since *since* (inclusive).

        Used by reconciliation flows to replay fills after a restart or to
        backfill stats. The result is the broker's own copy of the events;
        unrelated to the live ``poll_event`` queue.
        """
        out: list[BrokerEvent] = []
        for record in self._records.values():
            for evt in record.fills:
                if evt.occurred_at >= since:
                    out.append(evt)
        out.sort(key=lambda e: e.occurred_at)
        return out

    async def poll_event(self, timeout_s: float = 0.0) -> BrokerEvent | None:
        """Drain one event from the queue, optionally sleeping up to *timeout_s*."""
        if self._events:
            return self._events.popleft()
        if timeout_s > 0:
            await asyncio.sleep(timeout_s)
            if self._events:
                return self._events.popleft()
        return None

    @property
    def working_order_ids(self) -> list[str]:
        """Order ids whose IBKR :class:`Trade` is not yet done."""
        out: list[str] = []
        for oid, trade in self._trades.items():
            status = trade.orderStatus.status
            if trade.isDone() or status in _DONE_STATUSES:
                continue
            out.append(oid)
        return out

    # ------------------------------------------------------------------
    # Contract / order builders
    # ------------------------------------------------------------------

    def _build_contract(self, leg: LegSpec) -> Any:
        """Build an ib_async contract from a :class:`LegSpec`."""
        ib = self._ib_async
        sec_type = leg.sec_type.upper()
        if sec_type == "STK":
            return ib.Stock(
                symbol=leg.symbol,
                exchange=leg.exchange or "SMART",
                currency=leg.currency or "USD",
            )
        if sec_type == "OPT":
            try:
                strike_f = float(leg.strike)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"OPT leg has invalid strike {leg.strike!r}") from exc
            return ib.Option(
                symbol=leg.symbol,
                lastTradeDateOrContractMonth=leg.expiry,
                strike=strike_f,
                right=leg.right.upper(),
                exchange=leg.exchange or "SMART",
                currency=leg.currency or "USD",
            )
        if sec_type == "FUT":
            return ib.Future(
                symbol=leg.symbol,
                lastTradeDateOrContractMonth=leg.expiry,
                exchange=leg.exchange or "SMART",
                currency=leg.currency or "USD",
            )
        raise ValueError(f"unsupported sec_type {leg.sec_type!r}")

    def _build_bag_contract(self, req: OrderRequest) -> Any:
        """Build a BAG (combo) :class:`Contract` from the request's legs."""
        ib = self._ib_async
        combo_legs: list[Any] = []
        for leg in req.legs:
            if leg.con_id is None:
                raise ValueError(f"leg {leg.symbol!r} has no con_id; call qualify_contracts first")
            combo_legs.append(
                ib.ComboLeg(
                    conId=int(leg.con_id),
                    ratio=int(leg.ratio),
                    action=leg.action.upper(),
                    exchange=leg.exchange or "SMART",
                )
            )
        return ib.Contract(
            secType="BAG",
            symbol=req.underlying,
            exchange="SMART",
            currency="USD",
            comboLegs=combo_legs,
        )

    def _build_limit_order(self, req: OrderRequest) -> Any:
        """Build the parent BAG :class:`LimitOrder` with combo routing params."""
        ib = self._ib_async
        order = ib.LimitOrder(
            req.action.value,
            req.quantity,
            float(req.limit_price),
            tif=req.tif,
        )
        order.orderRef = req.trade_id
        if self._account:
            order.account = self._account
        order.smartComboRoutingParams = [
            ib.TagValue("NonGuaranteed", "1" if req.non_guaranteed else "0"),
        ]
        return order

    # ------------------------------------------------------------------
    # Event translation
    # ------------------------------------------------------------------

    def _enqueue(self, event: BrokerEvent) -> None:
        self._events.append(event)

    def _record_for_trade(self, trade: Trade) -> _OrderRecord | None:
        return self._records.get(str(trade.order.orderId))

    def _on_status(self, trade: Trade) -> None:
        """``trade.statusEvent`` handler — translate to BrokerEvent.

        Emits SUBMITTED at most once per order; CANCELLED on terminal
        cancel statuses; FILL when ``filled() == totalQuantity`` and we
        have not yet emitted a fill via :meth:`_on_fill`.
        """
        record = self._record_for_trade(trade)
        if record is None:
            return
        order_id = str(trade.order.orderId)
        status = trade.orderStatus.status

        if status in _SUBMITTED_STATUSES and not record.submitted_emitted:
            record.submitted_emitted = True
            self._enqueue(
                BrokerEvent(
                    event_type=BrokerEventType.SUBMITTED,
                    order_id=order_id,
                    trade_id=record.trade_id,
                    occurred_at=_now(),
                )
            )
            return

        if status in _CANCELLED_STATUSES and not record.terminal_emitted:
            record.terminal_emitted = True
            self._enqueue(
                BrokerEvent(
                    event_type=BrokerEventType.CANCELLED,
                    order_id=order_id,
                    trade_id=record.trade_id,
                    occurred_at=_now(),
                    fill_quantity=int(getattr(trade.orderStatus, "filled", 0) or 0),
                )
            )
            return

        if status == "Filled" and not record.terminal_emitted:
            filled = int(getattr(trade.orderStatus, "filled", 0) or 0)
            remaining = int(getattr(trade.orderStatus, "remaining", 0) or 0)
            if remaining == 0 and filled >= record.request.quantity:
                record.terminal_emitted = True
                avg = getattr(trade.orderStatus, "avgFillPrice", 0.0) or 0.0
                evt = BrokerEvent(
                    event_type=BrokerEventType.FILL,
                    order_id=order_id,
                    trade_id=record.trade_id,
                    occurred_at=_now(),
                    fill_price=_fmt_price(avg),
                    fill_quantity=filled,
                    perm_id=int(getattr(trade.order, "permId", 0) or 0) or None,
                )
                record.fills.append(evt)
                self._enqueue(evt)

    def _on_fill(self, trade: Trade, fill: Any) -> None:
        """``trade.fillEvent`` handler — emit PARTIAL_FILL while remainder > 0."""
        record = self._record_for_trade(trade)
        if record is None:
            return
        filled = int(getattr(trade.orderStatus, "filled", 0) or 0)
        remaining = int(getattr(trade.orderStatus, "remaining", 0) or 0)
        if filled <= record.last_filled:
            return
        record.last_filled = filled
        if remaining > 0:
            avg = getattr(trade.orderStatus, "avgFillPrice", 0.0) or 0.0
            evt = BrokerEvent(
                event_type=BrokerEventType.PARTIAL_FILL,
                order_id=str(trade.order.orderId),
                trade_id=record.trade_id,
                occurred_at=_now(),
                fill_price=_fmt_price(avg),
                fill_quantity=filled,
                perm_id=int(getattr(trade.order, "permId", 0) or 0) or None,
            )
            record.fills.append(evt)
            self._enqueue(evt)

    def _on_commission(self, trade: Trade, fill: Any, report: Any) -> None:
        """Commission report — captured for slippage but not emitted as an event."""
        # Reserved for future slippage-with-commission accounting. Kept as a
        # no-op handler so the binding does not raise.
        return

    def _on_error(
        self,
        reqId: int,  # noqa: N803 — ib_async event signature
        errorCode: int,  # noqa: N803 — ib_async event signature
        errorString: str,  # noqa: N803 — ib_async event signature
        contract: Any | None = None,
    ) -> None:
        """Top-level ``IB.errorEvent`` — translate to REJECT or TIMEOUT."""
        if errorCode in _CONNECTION_ERROR_CODES:
            self._log.warning(
                "ibkr_connection_event",
                code=errorCode,
                msg=errorString,
            )
            for oid, trade in list(self._trades.items()):
                record = self._records.get(oid)
                if record is None or record.terminal_emitted or trade.isDone():
                    continue
                record.terminal_emitted = True
                self._enqueue(
                    BrokerEvent(
                        event_type=BrokerEventType.REJECT,
                        order_id=oid,
                        trade_id=record.trade_id,
                        occurred_at=_now(),
                        error_code=errorCode,
                        error_msg=errorString,
                        rejection_category=categorise_error(errorCode),
                    )
                )
            return

        order_id_str = str(reqId)
        record = self._records.get(order_id_str)
        if record is None or record.terminal_emitted:
            return
        record.terminal_emitted = True
        self._enqueue(
            BrokerEvent(
                event_type=BrokerEventType.REJECT,
                order_id=order_id_str,
                trade_id=record.trade_id,
                occurred_at=_now(),
                error_code=errorCode,
                error_msg=errorString,
                rejection_category=categorise_error(errorCode),
            )
        )

    def _on_disconnected(self) -> None:
        """``IB.disconnectedEvent`` — log and surface TIMEOUT for in-flight orders."""
        self._log.warning(
            "ibkr_disconnected",
            host=self._host,
            port=self._port,
        )
        for oid, trade in list(self._trades.items()):
            record = self._records.get(oid)
            if record is None or record.terminal_emitted or trade.isDone():
                continue
            self._enqueue(
                BrokerEvent(
                    event_type=BrokerEventType.TIMEOUT,
                    order_id=oid,
                    trade_id=record.trade_id,
                    occurred_at=_now(),
                )
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _wait_for_ack(self, order_id: str) -> None:
        """Block until SUBMITTED is emitted for *order_id* or the order is done."""
        while True:
            record = self._records.get(order_id)
            if record is None:
                return
            if record.submitted_emitted or record.terminal_emitted:
                return
            trade = self._trades.get(order_id)
            if trade is not None and trade.isDone():
                return
            await asyncio.sleep(0.05)


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=UTC)


def _fmt_price(value: float) -> str:
    """Format a fill price as a 4dp decimal string (matches schema)."""
    return f"{value:.4f}"


__all__ = ["IBKRBroker", "LiveTradingNotAuthorizedError"]
