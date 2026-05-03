"""Test factory helpers for building sample payloads + broker artefacts."""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from execution.broker import LegSpec, OrderAction, OrderRequest

UTC = datetime.UTC


def _now_iso() -> str:
    return datetime.datetime.now(tz=UTC).isoformat()


def make_trade_approval(
    *,
    trade_id: str | None = None,
    signal_id: str = "sig-001",
    sleeve_id: str = "sleeve-A",
    underlying: str = "SPY",
    strategy_type: str = "debit_spread",
    action: str = "buy",
    quantity: int = 1,
    limit_price: str = "1.0000",
    expected_mid: str | None = "1.0000",
    legs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a ``trade_approval.v1`` payload (a 2-leg debit_spread by default)."""
    if trade_id is None:
        trade_id = str(uuid.uuid4())
    if legs is None:
        legs = [
            {
                "symbol": underlying,
                "sec_type": "OPT",
                "expiry": "20260620",
                "right": "C",
                "strike": "500.00",
                "action": "BUY",
                "ratio": 1,
            },
            {
                "symbol": underlying,
                "sec_type": "OPT",
                "expiry": "20260620",
                "right": "C",
                "strike": "510.00",
                "action": "SELL",
                "ratio": 1,
            },
        ]
    return {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": _now_iso(),
        "trade_id": trade_id,
        "signal_id": signal_id,
        "sleeve_id": sleeve_id,
        "underlying": underlying,
        "strategy_type": strategy_type,
        "legs": legs,
        "action": action,
        "quantity": quantity,
        "limit_price": limit_price,
        "expected_mid": expected_mid,
        "currency": "USD",
        "ev_per_dollar": "0.1000",
        "p_win_haircut": "0.4000",
        "kelly_fraction_used": "0.2000",
        "regime_snapshot": {},
        "sizing_scalar_applied": "1.0000",
        "approved_at": _now_iso(),
    }


def make_circuit_breaker_set(
    *,
    scope: str = "global",
    status: str = "open",
    action: str = "halt",
) -> dict[str, Any]:
    """Build a ``circuit_breaker_set.v1`` payload."""
    return {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": _now_iso(),
        "scope": scope,
        "status": status,
        "action": action,
        "triggered_by": "monitor",
        "triggered_at": _now_iso(),
        "reason": "test",
    }


def make_execution_context_update(
    *,
    is_stressed_intraday: bool = False,
    regime_override: str = "none",
) -> dict[str, Any]:
    """Build an ``execution_context_update.v1`` payload."""
    return {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": _now_iso(),
        "is_stressed_intraday": is_stressed_intraday,
        "regime_override": regime_override,
    }


def make_legs(symbol: str = "SPY") -> list[LegSpec]:
    """Two-leg debit_spread leg list as :class:`LegSpec`."""
    return [
        LegSpec(
            symbol=symbol,
            sec_type="OPT",
            expiry="20260620",
            right="C",
            strike="500.00",
            action="BUY",
            ratio=1,
        ),
        LegSpec(
            symbol=symbol,
            sec_type="OPT",
            expiry="20260620",
            right="C",
            strike="510.00",
            action="SELL",
            ratio=1,
        ),
    ]


def make_order_request(
    *,
    trade_id: str | None = None,
    underlying: str = "SPY",
    quantity: int = 1,
    limit_price: str = "1.0000",
    expected_mid: str | None = "1.0000",
    action: OrderAction = OrderAction.BUY,
) -> OrderRequest:
    """Build a basic combo OrderRequest (2-leg debit spread)."""
    return OrderRequest(
        trade_id=trade_id or str(uuid.uuid4()),
        underlying=underlying,
        action=action,
        quantity=quantity,
        limit_price=limit_price,
        legs=tuple(make_legs(underlying)),
        order_type="LMT",
        trace_id=str(uuid.uuid4()),
        expected_mid=expected_mid,
    )
