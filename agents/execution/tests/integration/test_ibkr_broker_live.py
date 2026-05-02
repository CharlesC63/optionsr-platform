"""Live IBKR smoke test for :class:`IBKRBroker`.

Runs only when the env var ``IBKR_LIVE_TEST=1`` is set and Trader Workstation
(or IB Gateway) is reachable on the configured host/port. Skips with a clear
message otherwise.

The test places a single-leg far-out-of-the-money SPY put with a limit price
that should not fill, then cancels it. We assert the SUBMITTED and CANCELLED
events flow through the broker.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import uuid

import pytest
from execution.broker import BrokerEventType, LegSpec, OrderAction, OrderRequest
from execution.ibkr_broker import IBKRBroker

UTC = datetime.UTC


pytestmark = pytest.mark.live_ibkr


def _enabled() -> bool:
    return os.environ.get("IBKR_LIVE_TEST") == "1"


def _expiry_60_days_out() -> str:
    """Return a YYYYMMDD ~60 days out (third Friday of that month)."""
    today = datetime.date.today()
    target = today + datetime.timedelta(days=60)
    # Snap to the third Friday
    first = target.replace(day=1)
    first_friday_offset = (4 - first.weekday()) % 7
    third_friday = first.replace(day=1 + first_friday_offset + 14)
    return third_friday.strftime("%Y%m%d")


@pytest.fixture
def live_broker() -> IBKRBroker:
    if not _enabled():
        pytest.skip("set IBKR_LIVE_TEST=1 to run; requires TWS paper on 127.0.0.1:7497")
    host = os.environ.get("IBKR_HOST", "127.0.0.1")
    port = int(os.environ.get("IBKR_PORT", "7497"))
    client_id = int(os.environ.get("IBKR_CLIENT_ID", "77"))
    return IBKRBroker(host=host, port=port, client_id=client_id, order_timeout_s=10.0)


@pytest.mark.asyncio
async def test_submit_and_cancel_far_otm_put(live_broker: IBKRBroker) -> None:
    """Submit a far-OTM SPY put limit at 0.01 then cancel; assert event flow."""
    try:
        await live_broker.connect()
    except (ConnectionError, ConnectionRefusedError, OSError) as exc:
        pytest.skip(f"IBKR not reachable: {exc}")

    try:
        leg = LegSpec(
            symbol="SPY",
            sec_type="OPT",
            expiry=_expiry_60_days_out(),
            right="P",
            strike="200.00",
            action="BUY",
            ratio=1,
        )
        qualified = await live_broker.qualify_contracts([leg])
        assert qualified[0].con_id is not None

        req = OrderRequest(
            trade_id=str(uuid.uuid4()),
            underlying="SPY",
            action=OrderAction.BUY,
            quantity=1,
            limit_price="0.01",
            legs=tuple(qualified),
            tif="DAY",
        )
        order_id = await live_broker.place_order(req)
        assert order_id

        submitted = await _drain_until(live_broker, BrokerEventType.SUBMITTED, timeout_s=5.0)
        assert submitted is not None
        assert submitted.order_id == order_id

        await live_broker.cancel_order(order_id)
        cancelled = await _drain_until(live_broker, BrokerEventType.CANCELLED, timeout_s=5.0)
        assert cancelled is not None
        assert cancelled.order_id == order_id
    finally:
        await live_broker.disconnect()


async def _drain_until(
    broker: IBKRBroker,
    target: BrokerEventType,
    *,
    timeout_s: float,
) -> object | None:
    deadline = datetime.datetime.now(tz=UTC) + datetime.timedelta(seconds=timeout_s)
    while datetime.datetime.now(tz=UTC) < deadline:
        ev = await broker.poll_event(timeout_s=0.1)
        if ev is None:
            await asyncio.sleep(0.05)
            continue
        if ev.event_type is target:
            return ev
    return None
