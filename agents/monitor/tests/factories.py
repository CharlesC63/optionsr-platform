"""Test factory helpers for building sample message payloads."""

from __future__ import annotations

import datetime
from typing import Any


def make_heartbeat_payload(
    agent_id: str = "orchestrator",
    status: str = "ok",
    emitted_at: str | None = None,
) -> dict[str, Any]:
    """Build a heartbeat.v1 payload."""
    if emitted_at is None:
        emitted_at = datetime.datetime.now(tz=datetime.UTC).isoformat()
    return {
        "trace_id": "00000000-0000-0000-0000-000000000001",
        "schema_version": 1,
        "emitted_at": emitted_at,
        "agent_id": agent_id,
        "status": status,
        "build_version": "0.1.0",
    }


def make_fill_report(
    trade_id: str = "trade-001",
    signal_id: str = "sig-001",
    sleeve_id: str = "sleeve-A",
    underlying: str = "SPY",
    fill_price: str = "10.5000",
) -> dict[str, Any]:
    """Build a fill_report.v1 payload."""
    return {
        "trace_id": "00000000-0000-0000-0000-000000000002",
        "schema_version": 1,
        "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        "trade_id": trade_id,
        "signal_id": signal_id,
        "sleeve_id": sleeve_id,
        "underlying": underlying,
        "broker_order_id": "ibkr-123",
        "fill_price": fill_price,
        "fill_quantity": 1,
        "limit_price": "10.0000",
        "slippage_dollars": "0.5000",
        "fill_status": "filled",
        "fill_exchange_ts": datetime.datetime.now(tz=datetime.UTC).isoformat(),
    }


def make_position_delta(
    trade_id: str = "trade-001",
    signal_id: str = "sig-001",
    sleeve_id: str = "sleeve-A",
    underlying: str = "SPY",
    delta_type: str = "filled",
    new_status: str = "filled",
    unrealized_pnl: str = "50.0000",
) -> dict[str, Any]:
    """Build a position_delta.v1 payload."""
    return {
        "trace_id": "00000000-0000-0000-0000-000000000003",
        "schema_version": 1,
        "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        "trade_id": trade_id,
        "signal_id": signal_id,
        "sleeve_id": sleeve_id,
        "underlying": underlying,
        "delta_type": delta_type,
        "new_status": new_status,
        "event_ts": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        "unrealized_pnl": unrealized_pnl,
        "fill_price": "10.5000",
        "fill_quantity": 1,
    }


def make_slippage_report(
    trade_id: str = "trade-001",
    signal_id: str = "sig-001",
    sleeve_id: str = "sleeve-A",
    underlying: str = "SPY",
    slippage_per_combo: str = "0.5000",
    modeled_slippage: str = "0.3000",
) -> dict[str, Any]:
    """Build a slippage_report.v1 payload."""
    return {
        "trace_id": "00000000-0000-0000-0000-000000000004",
        "schema_version": 1,
        "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        "trade_id": trade_id,
        "signal_id": signal_id,
        "sleeve_id": sleeve_id,
        "underlying": underlying,
        "broker_order_id": "ibkr-123",
        "fill_price": "10.5000",
        "expected_mid": "10.0000",
        "slippage_per_combo": slippage_per_combo,
        "slippage_pct": "0.0500",
        "quantity": 1,
        "modeled_slippage": modeled_slippage,
        "fill_exchange_ts": datetime.datetime.now(tz=datetime.UTC).isoformat(),
    }
