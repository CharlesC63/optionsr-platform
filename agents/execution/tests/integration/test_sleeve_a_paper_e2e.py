"""Sleeve A end-to-end paper trade against IBKR paper.

Acceptance gate for the IBKR adapter: spin up the full ExecutionAgent against
a real Trader Workstation paper session, publish a Sleeve A trade_approval
(SPY long-call vertical, debit, near ATM, 30-45 DTE), and verify the order
is submitted and then cancelled cleanly with the expected event flow.

Skipped unless ``IBKR_LIVE_TEST=1`` and TWS paper is reachable on the
configured host/port.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import uuid
from typing import Any

import pytest
from execution.agent import ExecutionAgent
from execution.broker import BrokerEventType
from execution.policies import ExecutionSettings
from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.redis_client import RedisClient

pytestmark = pytest.mark.live_ibkr_e2e


def _enabled() -> bool:
    return os.environ.get("IBKR_LIVE_TEST") == "1"


def _expiry_30_to_45_days() -> str:
    """Return a YYYYMMDD ~35 days out, snapped to the third Friday."""
    today = datetime.date.today()
    target = today + datetime.timedelta(days=35)
    first = target.replace(day=1)
    first_friday_offset = (4 - first.weekday()) % 7
    third_friday = first.replace(day=1 + first_friday_offset + 14)
    return third_friday.strftime("%Y%m%d")


def _build_trade_approval(*, atm_strike: int = 500, width: int = 5) -> dict[str, Any]:
    expiry = _expiry_30_to_45_days()
    long_strike = atm_strike
    short_strike = atm_strike + width
    return {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        "trade_id": str(uuid.uuid4()),
        "signal_id": "sleeve-a-e2e",
        "sleeve_id": "sleeve-A",
        "underlying": "SPY",
        "strategy_type": "debit_spread",
        "legs": [
            {
                "symbol": "SPY",
                "sec_type": "OPT",
                "expiry": expiry,
                "right": "C",
                "strike": f"{long_strike:.2f}",
                "action": "BUY",
                "ratio": 1,
            },
            {
                "symbol": "SPY",
                "sec_type": "OPT",
                "expiry": expiry,
                "right": "C",
                "strike": f"{short_strike:.2f}",
                "action": "SELL",
                "ratio": 1,
            },
        ],
        "action": "buy",
        # Intentionally low so the order does not fill while we exercise the
        # placement and cancellation paths.
        "quantity": 1,
        "limit_price": "0.05",
        "expected_mid": "0.05",
        "currency": "USD",
        "ev_per_dollar": "0.1000",
        "p_win_haircut": "0.4000",
        "kelly_fraction_used": "0.2000",
        "regime_snapshot": {},
        "sizing_scalar_applied": "1.0000",
        "approved_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
    }


@pytest.fixture
def live_settings() -> ExecutionSettings:
    return ExecutionSettings(
        broker_mode="ib_async",
        midpoint_price_tolerance_pct=0.99,  # accept any limit while testing
        ibkr_host=os.environ.get("IBKR_HOST", "127.0.0.1"),
        ibkr_port=int(os.environ.get("IBKR_PORT", "7497")),
        ibkr_client_id=int(os.environ.get("IBKR_CLIENT_ID", "78")),
        ibkr_account=os.environ.get("IBKR_ACCOUNT") or None,
    )


@pytest.fixture
def live_agent_config() -> AgentConfig:
    return AgentConfig(
        agent_name="execution",
        env=Environment.dev,
        port=8006,
        heartbeat_ttl_s=30,
        heartbeat_interval_s=10,
        build_version="0.1.0",
    )


@pytest.fixture
def fake_redis_client() -> RedisClient:
    import fakeredis.aioredis  # type: ignore[import-untyped]

    return RedisClient(redis_instance=fakeredis.aioredis.FakeRedis(decode_responses=True))


@pytest.mark.asyncio
async def test_sleeve_a_full_round_trip(
    live_settings: ExecutionSettings,
    live_agent_config: AgentConfig,
    fake_redis_client: RedisClient,
) -> None:
    if not _enabled():
        pytest.skip("set IBKR_LIVE_TEST=1 to run; requires TWS paper on 127.0.0.1:7497")

    agent = ExecutionAgent(
        config=live_agent_config,
        exec_settings=live_settings,
        pg_pool=None,
    )
    agent._redis_client = fake_redis_client

    try:
        await agent._startup()
    except (ConnectionError, ConnectionRefusedError, OSError) as exc:
        pytest.skip(f"IBKR not reachable: {exc}")

    try:
        ta = _build_trade_approval()
        await agent._on_trade_approval(ta)
        order = agent.order_book.get(ta["trade_id"])
        assert order is not None
        assert order.order_id is not None
        assert order.order_id in agent._broker.working_order_ids

        submitted = await _drain_for(agent, BrokerEventType.SUBMITTED, timeout_s=5.0)
        assert submitted is not None

        await agent._broker.cancel_all()
        cancelled = await _drain_for(agent, BrokerEventType.CANCELLED, timeout_s=5.0)
        assert cancelled is not None
        assert agent._broker.working_order_ids == []
    finally:
        await agent._shutdown()


async def _drain_for(
    agent: ExecutionAgent,
    target: BrokerEventType,
    *,
    timeout_s: float,
) -> object | None:
    deadline = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=timeout_s)
    while datetime.datetime.now(tz=datetime.UTC) < deadline:
        ev = await agent._broker.poll_event(timeout_s=0.1)
        if ev is None:
            await asyncio.sleep(0.05)
            continue
        await agent._dispatch_broker_event(ev)
        if ev.event_type is target:
            return ev
    return None
