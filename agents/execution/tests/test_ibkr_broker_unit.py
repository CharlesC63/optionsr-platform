# ruff: noqa: N803, N815 — fakes mirror ib_async's mixedCase API surface
"""Unit tests for :class:`execution.ibkr_broker.IBKRBroker`.

These tests stub ``ib_async`` with simple in-memory fakes so the full
event-translation surface can be exercised without a Trader Workstation
session. Coverage mirrors :mod:`tests.test_broker_protocol` plus IBKR-specific
behaviours (qualify ``conId`` propagation, ``errorEvent`` translation,
disconnect-during-flight, ``orderRef`` / account stamping).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from execution.broker import BrokerEventType, LegSpec, OrderAction, OrderRequest
from execution.ibkr_broker import IBKRBroker, LiveTradingNotAuthorizedError
from factories import make_legs, make_order_request

# ---------------------------------------------------------------------------
# ib_async fakes
# ---------------------------------------------------------------------------


class _FakeEvent:
    """Mimic the ib_async event protocol (``+= handler``, ``emit(...)``)."""

    def __init__(self) -> None:
        self.handlers: list[Callable[..., Any]] = []

    def __iadd__(self, handler: Callable[..., Any]) -> _FakeEvent:
        self.handlers.append(handler)
        return self

    def emit(self, *args: Any, **kwargs: Any) -> None:
        for h in list(self.handlers):
            h(*args, **kwargs)


@dataclass
class _FakeOrderStatus:
    status: str = "PendingSubmit"
    filled: int = 0
    remaining: int = 0
    avgFillPrice: float = 0.0


@dataclass
class _FakeOrder:
    orderId: int = 1000
    permId: int = 0
    action: str = "BUY"
    totalQuantity: int = 1
    lmtPrice: float = 0.0
    tif: str = "DAY"
    orderRef: str = ""
    account: str = ""
    smartComboRoutingParams: list[Any] = field(default_factory=list)


class _FakeTrade:
    """Stand-in for :class:`ib_async.Trade`."""

    def __init__(self, order: _FakeOrder) -> None:
        self.order = order
        self.orderStatus = _FakeOrderStatus()
        self.statusEvent = _FakeEvent()
        self.fillEvent = _FakeEvent()
        self.commissionReportEvent = _FakeEvent()

    def isDone(self) -> bool:
        return self.orderStatus.status in {"Cancelled", "ApiCancelled", "Inactive", "Filled"}

    # Convenience to drive transitions in tests
    def push_status(
        self,
        status: str,
        *,
        filled: int = 0,
        remaining: int = 0,
        avg: float = 0.0,
    ) -> None:
        self.orderStatus.status = status
        self.orderStatus.filled = filled
        self.orderStatus.remaining = remaining
        self.orderStatus.avgFillPrice = avg
        self.statusEvent.emit(self)


class _FakeContract:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)
        self.conId = kwargs.get("conId", 0)


def _make_qualified(**overrides: Any) -> _FakeContract:
    base: dict[str, Any] = {"conId": 123_456}
    base.update(overrides)
    return _FakeContract(**base)


class _FakeIB:
    """Stand-in for :class:`ib_async.IB` covering only what IBKRBroker uses."""

    def __init__(self) -> None:
        self.errorEvent = _FakeEvent()
        self.disconnectedEvent = _FakeEvent()
        self._connected = False
        self.placed: list[_FakeTrade] = []
        self.cancelled: list[int] = []
        self._next_order_id = 5000
        self.connect_calls = 0
        self.connect_should_fail_first_n = 0
        # When True, placeOrder does not auto-emit the initial Submitted ack
        # so tests can exercise the timeout path explicitly.
        self.suppress_initial_ack = False
        self._pending_acks: list[_FakeTrade] = []

    async def connectAsync(self, host: str, port: int, clientId: int) -> None:
        self.connect_calls += 1
        if self.connect_calls <= self.connect_should_fail_first_n:
            raise ConnectionRefusedError(f"refused (try {self.connect_calls})")
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False
        self.disconnectedEvent.emit()

    def isConnected(self) -> bool:
        return self._connected

    async def qualifyContractsAsync(self, *contracts: Any) -> list[_FakeContract]:
        out: list[_FakeContract] = []
        for c in contracts:
            con_id = 123_456 + len(out)
            out.append(_FakeContract(conId=con_id, _orig=c))
        return out

    def placeOrder(self, contract: Any, order: _FakeOrder) -> _FakeTrade:
        import asyncio

        order.orderId = self._next_order_id
        self._next_order_id += 1
        order.permId = order.orderId * 11
        trade = _FakeTrade(order)
        self.placed.append(trade)
        if not self.suppress_initial_ack:
            # Mimic ib_async's behaviour: handlers fire after the broker
            # binds them (which the broker does synchronously *after* this
            # call returns). Schedule the initial Submitted ack on the next
            # event-loop tick so the broker's `_wait_for_ack` observes it.
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:  # pragma: no cover — fixture-time guard
                loop = None
            if loop is not None:
                loop.call_soon(trade.push_status, "Submitted")
        return trade

    def cancelOrder(self, order: _FakeOrder) -> None:
        self.cancelled.append(order.orderId)


# ---------------------------------------------------------------------------
# Module-level fake ib_async injected before each test
# ---------------------------------------------------------------------------


class _FakeIBAsyncModule:
    def __init__(self) -> None:
        self.IB = _FakeIB
        self._latest: _FakeIB | None = None

    def Stock(self, **kwargs: Any) -> _FakeContract:
        return _FakeContract(secType="STK", **kwargs)

    def Option(self, **kwargs: Any) -> _FakeContract:
        return _FakeContract(secType="OPT", **kwargs)

    def Future(self, **kwargs: Any) -> _FakeContract:
        return _FakeContract(secType="FUT", **kwargs)

    def Contract(self, **kwargs: Any) -> _FakeContract:
        return _FakeContract(**kwargs)

    def ComboLeg(self, **kwargs: Any) -> _FakeContract:
        return _FakeContract(_kind="ComboLeg", **kwargs)

    def LimitOrder(self, action: str, qty: int, price: float, tif: str = "DAY") -> _FakeOrder:
        return _FakeOrder(action=action, totalQuantity=qty, lmtPrice=price, tif=tif)

    def TagValue(self, name: str, value: str) -> dict[str, str]:
        return {"name": name, "value": value}


@pytest.fixture
def fake_ib_async(monkeypatch: pytest.MonkeyPatch) -> _FakeIBAsyncModule:
    """Replace the ``ib_async`` module the broker imports with the fake."""
    fake = _FakeIBAsyncModule()
    import importlib
    import sys

    sys.modules["ib_async"] = fake  # type: ignore[assignment]
    # importlib.import_module returns whatever sys.modules holds.
    real_import = importlib.import_module

    def _patched(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "ib_async":
            return fake
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", _patched)
    yield fake
    sys.modules.pop("ib_async", None)


@pytest.fixture
def broker(fake_ib_async: _FakeIBAsyncModule) -> IBKRBroker:
    b = IBKRBroker(host="127.0.0.1", port=7497, client_id=42)
    return b


def _ib_of(broker: IBKRBroker) -> _FakeIB:
    """Reach into the broker's IB client (the fake)."""
    return broker._ib  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestConnectDisconnect:
    @pytest.mark.asyncio
    async def test_connect_then_disconnect(self, broker: IBKRBroker) -> None:
        await broker.connect()
        assert await broker.is_connected() is True
        await broker.disconnect()
        assert await broker.is_connected() is False

    @pytest.mark.asyncio
    async def test_connect_is_idempotent(self, broker: IBKRBroker) -> None:
        await broker.connect()
        await broker.connect()
        assert _ib_of(broker).connect_calls == 1

    @pytest.mark.asyncio
    async def test_connect_retries_on_transient_failure(self, broker: IBKRBroker) -> None:
        ib = _ib_of(broker)
        ib.connect_should_fail_first_n = 2
        await broker.connect()
        assert ib.connect_calls == 3

    @pytest.mark.asyncio
    async def test_connect_raises_after_exhausting_retries(self, broker: IBKRBroker) -> None:
        ib = _ib_of(broker)
        ib.connect_should_fail_first_n = 99
        with pytest.raises(ConnectionError):
            await broker.connect()


class TestQualifyContracts:
    @pytest.mark.asyncio
    async def test_qualify_passes_through_and_stamps_con_id(self, broker: IBKRBroker) -> None:
        legs = make_legs()
        out = await broker.qualify_contracts(legs)
        assert len(out) == len(legs)
        for orig, q in zip(legs, out, strict=True):
            assert q.symbol == orig.symbol
            assert q.expiry == orig.expiry
            assert q.right == orig.right
            assert q.strike == orig.strike
            assert q.action == orig.action
            assert q.con_id is not None
            assert q.con_id >= 123_456

    @pytest.mark.asyncio
    async def test_qualify_raises_when_no_con_id(
        self,
        broker: IBKRBroker,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ib = _ib_of(broker)

        async def _bad(*contracts: Any) -> list[_FakeContract]:
            return [_FakeContract(conId=0) for _ in contracts]

        monkeypatch.setattr(ib, "qualifyContractsAsync", _bad)
        with pytest.raises(ValueError, match="no conId"):
            await broker.qualify_contracts(make_legs())

    @pytest.mark.asyncio
    async def test_qualify_supports_stk_and_fut(self, broker: IBKRBroker) -> None:
        legs = [
            LegSpec(
                symbol="SPY",
                sec_type="STK",
                expiry="",
                right="",
                strike="0.00",
                action="BUY",
                ratio=1,
            ),
            LegSpec(
                symbol="ES",
                sec_type="FUT",
                expiry="20260620",
                right="",
                strike="0.00",
                action="BUY",
                ratio=1,
                exchange="CME",
            ),
        ]
        out = await broker.qualify_contracts(legs)
        assert all(leg.con_id is not None for leg in out)


class TestPlaceOrderEvents:
    @pytest.mark.asyncio
    async def test_place_order_emits_submitted_then_fill(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = make_order_request(quantity=1, limit_price="1.50")
        req = OrderRequest(
            trade_id=req.trade_id,
            underlying=req.underlying,
            action=req.action,
            quantity=req.quantity,
            limit_price=req.limit_price,
            legs=tuple(legs),
            order_type=req.order_type,
            tif=req.tif,
            trace_id=req.trace_id,
            expected_mid=req.expected_mid,
        )
        order_id = await broker.place_order(req)
        assert order_id.isdigit()

        ib = _ib_of(broker)
        trade = ib.placed[-1]
        # The fake auto-fires Submitted; now drive the rest of the state machine.
        trade.push_status("Filled", filled=1, remaining=0, avg=1.50)

        first = await broker.poll_event()
        assert first is not None and first.event_type is BrokerEventType.SUBMITTED
        second = await broker.poll_event()
        assert second is not None and second.event_type is BrokerEventType.FILL
        assert second.fill_quantity == 1
        assert second.fill_price == "1.5000"
        assert second.perm_id is not None

    @pytest.mark.asyncio
    async def test_partial_fill_then_remainder_cancel(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-partial",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=2,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        ib = _ib_of(broker)
        trade = ib.placed[-1]
        # Partial fill: 1 of 2 done
        trade.orderStatus.filled = 1
        trade.orderStatus.remaining = 1
        trade.orderStatus.avgFillPrice = 1.00
        trade.fillEvent.emit(trade, object())

        # Drain SUBMITTED, then PARTIAL_FILL
        ev = await broker.poll_event()
        assert ev is not None and ev.event_type is BrokerEventType.SUBMITTED
        ev = await broker.poll_event()
        assert ev is not None and ev.event_type is BrokerEventType.PARTIAL_FILL
        assert order_id in broker.working_order_ids

    @pytest.mark.asyncio
    async def test_reject_via_error_event_with_category(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-reject",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        ib = _ib_of(broker)
        # The fake auto-fires Submitted on the next loop tick; drain it.
        await broker.poll_event()  # SUBMITTED

        # Top-level errorEvent with margin reject
        ib.errorEvent.emit(int(order_id), 201, "insufficient margin", None)
        ev = await broker.poll_event()
        assert ev is not None and ev.event_type is BrokerEventType.REJECT
        assert ev.error_code == 201
        assert ev.rejection_category == "insufficient_margin"

    @pytest.mark.asyncio
    async def test_connection_error_surfaces_reject_for_inflight(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-conn",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        ib = _ib_of(broker)
        await broker.poll_event()  # drain SUBMITTED

        ib.errorEvent.emit(0, 1100, "connectivity lost", None)
        ev = await broker.poll_event()
        assert ev is not None and ev.event_type is BrokerEventType.REJECT
        assert ev.rejection_category == "connection_lost"
        assert ev.order_id == order_id

    @pytest.mark.asyncio
    async def test_place_order_timeout_emits_timeout_event(
        self,
        fake_ib_async: _FakeIBAsyncModule,
    ) -> None:
        broker = IBKRBroker(
            host="127.0.0.1",
            port=7497,
            client_id=42,
            order_timeout_s=0.1,
        )
        # Suppress the auto-emitted Submitted ack so the broker hits its
        # placeOrder ack timeout and synthesises a TIMEOUT event.
        _ib_of(broker).suppress_initial_ack = True
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-timeout",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        # The first event in the queue should be the synthesised TIMEOUT
        ev = await broker.poll_event()
        assert ev is not None and ev.event_type is BrokerEventType.TIMEOUT
        assert ev.order_id == order_id


class TestCancellation:
    @pytest.mark.asyncio
    async def test_cancel_emits_cancelled(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-cancel",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        ib = _ib_of(broker)
        trade = ib.placed[-1]
        await broker.poll_event()  # SUBMITTED (auto-fired by fake)

        await broker.cancel_order(order_id)
        # IBKR emits a Cancelled status update
        trade.push_status("Cancelled", filled=0)
        ev = await broker.poll_event()
        assert ev is not None and ev.event_type is BrokerEventType.CANCELLED
        assert order_id not in broker.working_order_ids

    @pytest.mark.asyncio
    async def test_cancel_unknown_order_is_noop(self, broker: IBKRBroker) -> None:
        await broker.cancel_order("9999999")
        ev = await broker.poll_event()
        assert ev is None

    @pytest.mark.asyncio
    async def test_cancel_all_returns_count(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req1 = OrderRequest(
            trade_id="t-a",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=2,
            limit_price="1.00",
            legs=tuple(legs),
        )
        req2 = OrderRequest(
            trade_id="t-b",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=2,
            limit_price="1.00",
            legs=tuple(legs),
        )
        await broker.place_order(req1)
        await broker.place_order(req2)
        # The fake auto-fires Submitted on next ticks; drain the two acks.
        for _ in range(2):
            await broker.poll_event()

        n = await broker.cancel_all()
        assert n == 2


class TestPolling:
    @pytest.mark.asyncio
    async def test_poll_event_empty_returns_none(self, broker: IBKRBroker) -> None:
        assert await broker.poll_event() is None

    @pytest.mark.asyncio
    async def test_poll_event_timeout_branch(self, broker: IBKRBroker) -> None:
        ev = await broker.poll_event(timeout_s=0.01)
        assert ev is None


class TestOrderStamping:
    @pytest.mark.asyncio
    async def test_order_ref_and_account_stamped(
        self,
        fake_ib_async: _FakeIBAsyncModule,
    ) -> None:
        broker = IBKRBroker(
            host="127.0.0.1",
            port=7497,
            client_id=42,
            account="DU1234567",
            order_timeout_s=0.05,
        )
        _ib_of(broker).suppress_initial_ack = True
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="trade-ref-xyz",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        await broker.place_order(req)
        ib = _ib_of(broker)
        order = ib.placed[-1].order
        assert order.orderRef == "trade-ref-xyz"
        assert order.account == "DU1234567"
        assert order.smartComboRoutingParams[0]["name"] == "NonGuaranteed"
        assert order.smartComboRoutingParams[0]["value"] == "1"


class TestDisconnectedSurfaces:
    @pytest.mark.asyncio
    async def test_disconnect_event_emits_timeout_for_inflight(
        self,
        broker: IBKRBroker,
    ) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-disc",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        ib = _ib_of(broker)
        await broker.poll_event()  # drain SUBMITTED

        ib.disconnectedEvent.emit()
        ev = await broker.poll_event()
        assert ev is not None and ev.event_type is BrokerEventType.TIMEOUT
        assert ev.order_id == order_id


# ---------------------------------------------------------------------------
# Live-mode safety gate (B5Q2)
# ---------------------------------------------------------------------------


class TestLiveTradingSafetyGate:
    """The hard belt-and-suspenders gate that protects against accidental live
    trading. Both ``ibkr_is_paper=False`` AND ``OPTIONSR_LIVE=true`` must hold
    before any ``place_order`` is allowed to flow through to IBKR.
    """

    @pytest.mark.asyncio
    async def test_paper_mode_default_allows_orders(
        self,
        fake_ib_async: _FakeIBAsyncModule,
    ) -> None:
        b = IBKRBroker(is_paper=True)
        legs = await b.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-paper",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        # Should not raise.
        order_id = await b.place_order(req)
        assert order_id

    @pytest.mark.asyncio
    async def test_live_mode_without_env_var_refuses(
        self,
        fake_ib_async: _FakeIBAsyncModule,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("OPTIONSR_LIVE", raising=False)
        b = IBKRBroker(is_paper=False)
        legs = await b.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-live-deny",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        with pytest.raises(LiveTradingNotAuthorizedError):
            await b.place_order(req)

    @pytest.mark.asyncio
    async def test_live_mode_with_wrong_env_value_refuses(
        self,
        fake_ib_async: _FakeIBAsyncModule,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("OPTIONSR_LIVE", "1")  # not "true"
        b = IBKRBroker(is_paper=False)
        legs = await b.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-live-wrong-val",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        with pytest.raises(LiveTradingNotAuthorizedError):
            await b.place_order(req)

    @pytest.mark.asyncio
    async def test_live_mode_with_explicit_optionsr_live_true_allows(
        self,
        fake_ib_async: _FakeIBAsyncModule,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("OPTIONSR_LIVE", "true")
        b = IBKRBroker(is_paper=False)
        legs = await b.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-live-allow",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        # Should succeed.
        order_id = await b.place_order(req)
        assert order_id

    @pytest.mark.asyncio
    async def test_live_mode_env_value_case_insensitive(
        self,
        fake_ib_async: _FakeIBAsyncModule,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("OPTIONSR_LIVE", "TRUE")
        b = IBKRBroker(is_paper=False)
        legs = await b.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-live-case",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await b.place_order(req)
        assert order_id


# ---------------------------------------------------------------------------
# modify_order / get_order_status / get_fills_since (B5Q2)
# ---------------------------------------------------------------------------


class TestModifyOrder:
    @pytest.mark.asyncio
    async def test_modify_price_replaces_via_place_order(
        self,
        broker: IBKRBroker,
    ) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-mod-price",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        await broker.modify_order(order_id, limit_price="1.20")
        ib = _ib_of(broker)
        # placeOrder is called twice on the same trade — initial submit + modify.
        assert len(ib.placed) == 2
        assert ib.placed[-1].order.lmtPrice == pytest.approx(1.20)

    @pytest.mark.asyncio
    async def test_modify_quantity_only(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-mod-qty",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        await broker.modify_order(order_id, quantity=5)
        ib = _ib_of(broker)
        assert ib.placed[-1].order.totalQuantity == 5

    @pytest.mark.asyncio
    async def test_modify_unknown_order_id_raises(self, broker: IBKRBroker) -> None:
        with pytest.raises(KeyError):
            await broker.modify_order("does-not-exist", limit_price="1.00")

    @pytest.mark.asyncio
    async def test_modify_with_no_fields_raises(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-mod-empty",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        with pytest.raises(ValueError):
            await broker.modify_order(order_id)

    @pytest.mark.asyncio
    async def test_modify_after_done_is_noop(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-mod-done",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        ib = _ib_of(broker)
        ib.placed[0].push_status("Filled", filled=1, remaining=0, avg=1.00)
        n_placed_before = len(ib.placed)
        await broker.modify_order(order_id, limit_price="2.00")
        # No replacement placeOrder happened.
        assert len(ib.placed) == n_placed_before


class TestGetOrderStatus:
    @pytest.mark.asyncio
    async def test_get_status_returns_live_fields(self, broker: IBKRBroker) -> None:
        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-status",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=2,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        ib = _ib_of(broker)
        ib.placed[0].push_status("Submitted", filled=0, remaining=2, avg=0.0)
        snap = await broker.get_order_status(order_id)
        assert snap["order_id"] == order_id
        assert snap["trade_id"] == "t-status"
        assert snap["status"] == "Submitted"
        assert snap["filled"] == 0
        assert snap["remaining"] == 2
        assert snap["is_done"] is False

    @pytest.mark.asyncio
    async def test_get_status_unknown_order_raises(self, broker: IBKRBroker) -> None:
        with pytest.raises(KeyError):
            await broker.get_order_status("does-not-exist")


class TestGetFillsSince:
    @pytest.mark.asyncio
    async def test_returns_recent_fills_only(self, broker: IBKRBroker) -> None:
        import datetime

        legs = await broker.qualify_contracts(make_legs())
        req = OrderRequest(
            trade_id="t-fills",
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=2,
            limit_price="1.00",
            legs=tuple(legs),
        )
        order_id = await broker.place_order(req)
        ib = _ib_of(broker)
        # Drain SUBMITTED so the queue starts clean.
        await broker.poll_event()
        before = datetime.datetime.now(tz=datetime.UTC)

        # First fill: partial, then full.
        trade = ib.placed[0]
        trade.fillEvent.emit(trade, object())
        trade.push_status("Submitted", filled=1, remaining=1, avg=1.00)
        # Now mark fully filled.
        trade.push_status("Filled", filled=2, remaining=0, avg=1.05)

        # poll_event drains the queue but record.fills should still hold them
        for _ in range(5):
            await broker.poll_event()

        fills = await broker.get_fills_since(before)
        assert any(e.event_type is BrokerEventType.FILL for e in fills)
        # Confirm chronological sort.
        from itertools import pairwise

        for a, b in pairwise(fills):
            assert a.occurred_at <= b.occurred_at
        assert all(e.order_id == order_id for e in fills)

    @pytest.mark.asyncio
    async def test_empty_when_no_fills_after_cutoff(self, broker: IBKRBroker) -> None:
        import datetime

        future = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=1)
        out = await broker.get_fills_since(future)
        assert out == []
