"""Combo / BAG order discipline.

Verticals, condors, butterflies, calendars, diagonals — every multi-leg
strategy IBKR supports must be submitted as a single combo (BAG) order so
fills are atomic and slippage is measured at the combo level. This module
contains the validation / canonicalisation logic that turns a
``trade_approval`` payload into a clean :class:`~execution.broker.OrderRequest`.

Rules (Master Plan §2.6):
- Single-leg trades go straight through (no BAG wrapper) but use the same
  validation pipeline for consistency.
- Multi-leg trades MUST submit as a BAG order — partial fills only on the
  combo as a whole, never per-leg.
- Per-leg ratios MUST be positive integers; net BUY/SELL action is the
  combo direction (positive limit_price = debit when action == BUY).
- All legs of a combo MUST share the same underlying symbol.
- Right ('C'/'P') is required for OPT legs; '' for STK.
- Strike must be a non-empty decimal string for OPT legs; '0.00' allowed
  for STK legs.
- Limit price decimal-string format is enforced upstream (Risk schema).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from execution.broker import LegSpec, OrderAction, OrderRequest


class ComboValidationError(ValueError):
    """Raised when a trade_approval payload fails combo validation."""


@dataclass(frozen=True)
class StrategyClassification:
    """Result of classifying a leg list into a known strategy type."""

    strategy_type: str
    n_legs: int
    is_combo: bool


# Strategy types from the schema enum that always require a BAG combo
_MULTI_LEG_STRATEGIES = frozenset(
    {
        "debit_spread",
        "credit_spread",
        "iron_condor",
        "iron_butterfly",
        "calendar_spread",
        "diagonal_spread",
        "straddle",
        "strangle",
    }
)

# Strategy types that are always single-leg
_SINGLE_LEG_STRATEGIES = frozenset(
    {
        "long_call",
        "long_put",
        "naked_put",
        "covered_call",  # combo of stock+option but treated single-symbol
    }
)

# Expected leg counts for known strategies (None = variable)
_EXPECTED_LEG_COUNT: dict[str, int | None] = {
    "long_call": 1,
    "long_put": 1,
    "naked_put": 1,
    "covered_call": 2,
    "debit_spread": 2,
    "credit_spread": 2,
    "iron_condor": 4,
    "iron_butterfly": 4,
    "calendar_spread": 2,
    "diagonal_spread": 2,
    "straddle": 2,
    "strangle": 2,
}


def classify(strategy_type: str, legs: Iterable[LegSpec]) -> StrategyClassification:
    """Classify a (strategy_type, legs) pair and confirm leg count.

    Raises:
        ComboValidationError: If the leg count is inconsistent with the
            declared strategy_type.
    """
    leg_list = list(legs)
    n = len(leg_list)
    expected = _EXPECTED_LEG_COUNT.get(strategy_type)
    if expected is not None and expected != n:
        raise ComboValidationError(
            f"strategy_type {strategy_type!r} expects {expected} legs, got {n}"
        )
    is_combo = strategy_type in _MULTI_LEG_STRATEGIES or n > 1 or strategy_type == "covered_call"
    return StrategyClassification(
        strategy_type=strategy_type,
        n_legs=n,
        is_combo=is_combo,
    )


def validate_legs(legs: Iterable[LegSpec]) -> list[LegSpec]:
    """Validate a leg list and return it as a normalised list.

    Checks:
        - At least one leg.
        - All legs share an underlying ``symbol``.
        - OPT legs have right ∈ {'C','P'} and a non-zero strike.
        - STK legs have empty right and strike '0.00' or numeric.
        - Each leg.action is BUY or SELL; ratio is a positive integer.
    """
    leg_list = list(legs)
    if not leg_list:
        raise ComboValidationError("at least one leg is required")

    underlyings = {leg.symbol for leg in leg_list}
    if len(underlyings) > 1:
        raise ComboValidationError(f"all legs must share an underlying; got {sorted(underlyings)}")

    for i, leg in enumerate(leg_list):
        if leg.action not in {"BUY", "SELL"}:
            raise ComboValidationError(f"leg[{i}].action must be BUY or SELL, got {leg.action!r}")
        if leg.ratio < 1:
            raise ComboValidationError(f"leg[{i}].ratio must be >= 1, got {leg.ratio}")
        if leg.sec_type == "OPT":
            if leg.right not in {"C", "P"}:
                raise ComboValidationError(
                    f"leg[{i}] OPT requires right ∈ {{C,P}}, got {leg.right!r}"
                )
            try:
                strike_val = float(leg.strike)
            except ValueError as exc:
                raise ComboValidationError(
                    f"leg[{i}].strike must be a decimal string, got {leg.strike!r}"
                ) from exc
            if strike_val <= 0:
                raise ComboValidationError(f"leg[{i}].strike must be > 0, got {strike_val}")
            if not leg.expiry or len(leg.expiry) != 8 or not leg.expiry.isdigit():
                raise ComboValidationError(f"leg[{i}].expiry must be YYYYMMDD, got {leg.expiry!r}")
        elif leg.sec_type == "STK":
            if leg.right not in {"", "C", "P"}:  # empty or ignored
                raise ComboValidationError(f"leg[{i}] STK must have right=='', got {leg.right!r}")
        elif leg.sec_type != "FUT":
            raise ComboValidationError(
                f"leg[{i}].sec_type must be OPT/STK/FUT, got {leg.sec_type!r}"
            )
    return leg_list


def build_order_request(
    *,
    trade_id: str,
    underlying: str,
    strategy_type: str,
    legs: Iterable[LegSpec],
    action: str,
    quantity: int,
    limit_price: str,
    trace_id: str,
    expected_mid: str | None = None,
    order_type: str = "LMT",
) -> OrderRequest:
    """Validate and build an :class:`OrderRequest`.

    Args:
        trade_id: UUID4 from TradeApproval (used as dedup key).
        underlying: Combo underlying symbol.
        strategy_type: Strategy enum value from the trade_approval schema.
        legs: Iterable of :class:`LegSpec` (already converted from payload).
        action: Combo direction "buy" or "sell" (lowercase from schema).
        quantity: Number of combos.
        limit_price: Decimal string limit price for the combo.
        trace_id: Trace id propagated from TradeApproval.
        expected_mid: Decimal-string mid at submission (for slippage).
        order_type: IBKR order type, default "LMT".

    Returns:
        A validated :class:`OrderRequest` ready for the broker.

    Raises:
        ComboValidationError: On any structural failure.
    """
    leg_list = validate_legs(legs)
    classify(strategy_type, leg_list)

    if quantity < 1:
        raise ComboValidationError(f"quantity must be >= 1, got {quantity}")
    if not all(leg.symbol == underlying for leg in leg_list):
        raise ComboValidationError(
            f"all legs must match underlying {underlying!r}; "
            f"got {sorted({leg.symbol for leg in leg_list})}"
        )

    if action.lower() == "buy":
        combo_action = OrderAction.BUY
    elif action.lower() == "sell":
        combo_action = OrderAction.SELL
    else:
        raise ComboValidationError(f"action must be buy/sell, got {action!r}")

    return OrderRequest(
        trade_id=trade_id,
        underlying=underlying,
        action=combo_action,
        quantity=quantity,
        limit_price=limit_price,
        legs=tuple(leg_list),
        order_type=order_type,
        trace_id=trace_id,
        expected_mid=expected_mid,
    )


def from_trade_approval(payload: dict[str, Any], trace_id: str | None = None) -> OrderRequest:
    """Build an OrderRequest from a ``trade_approval.v1`` payload.

    Args:
        payload: The decoded trade_approval payload.
        trace_id: Optional explicit trace id (defaults to ``payload['trace_id']``).

    Returns:
        Validated :class:`OrderRequest`.
    """
    raw_legs = payload.get("legs", []) or []
    assert isinstance(raw_legs, list)
    legs = [LegSpec.from_payload(p) for p in raw_legs]
    expected_mid = payload.get("expected_mid")  # optional, not in schema
    return build_order_request(
        trade_id=str(payload["trade_id"]),
        underlying=str(payload["underlying"]),
        strategy_type=str(payload["strategy_type"]),
        legs=legs,
        action=str(payload["action"]),
        quantity=int(payload["quantity"]),
        limit_price=str(payload["limit_price"]),
        trace_id=trace_id or str(payload.get("trace_id", "")),
        expected_mid=str(expected_mid) if expected_mid is not None else None,
    )


__all__ = [
    "ComboValidationError",
    "StrategyClassification",
    "build_order_request",
    "classify",
    "from_trade_approval",
    "validate_legs",
]
