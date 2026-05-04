"""Unit tests for combo_orders.py — classify, validate_legs, build_order_request."""

from __future__ import annotations

import pytest
from execution.broker import LegSpec, OrderAction
from execution.combo_orders import (
    ComboValidationError,
    build_order_request,
    classify,
    from_trade_approval,
    validate_legs,
)

try:
    from agents.execution.tests.factories import make_legs, make_trade_approval
except ImportError:
    from factories import make_legs, make_trade_approval  # type: ignore[no-redef]


class TestClassify:
    def test_iron_condor_requires_4_legs(self) -> None:
        legs = make_legs() * 2  # 4 legs total
        c = classify("iron_condor", legs)
        assert c.is_combo is True
        assert c.n_legs == 4

    def test_iron_condor_wrong_leg_count(self) -> None:
        with pytest.raises(ComboValidationError, match="4 legs"):
            classify("iron_condor", make_legs())

    def test_long_call_single_leg(self) -> None:
        legs = [make_legs()[0]]
        c = classify("long_call", legs)
        # Single leg → not a combo
        assert c.is_combo is False
        assert c.n_legs == 1

    def test_debit_spread_two_legs(self) -> None:
        c = classify("debit_spread", make_legs())
        assert c.is_combo is True
        assert c.n_legs == 2

    def test_debit_spread_wrong_count(self) -> None:
        with pytest.raises(ComboValidationError):
            classify("debit_spread", make_legs() * 2)

    def test_unknown_strategy_no_count_check(self) -> None:
        # An unknown strategy with no expected count is permissive
        c = classify("custom_combo", make_legs())
        assert c.is_combo is True


class TestValidateLegs:
    def test_empty_legs_rejected(self) -> None:
        with pytest.raises(ComboValidationError, match="at least one"):
            validate_legs([])

    def test_mixed_underlyings_rejected(self) -> None:
        legs = [
            LegSpec("SPY", "OPT", "20260620", "C", "500.00", "BUY", 1),
            LegSpec("QQQ", "OPT", "20260620", "C", "400.00", "SELL", 1),
        ]
        with pytest.raises(ComboValidationError, match="share an underlying"):
            validate_legs(legs)

    def test_invalid_action_rejected(self) -> None:
        legs = [LegSpec("SPY", "OPT", "20260620", "C", "500.00", "FOO", 1)]
        with pytest.raises(ComboValidationError, match="action must be"):
            validate_legs(legs)

    def test_zero_ratio_rejected(self) -> None:
        legs = [LegSpec("SPY", "OPT", "20260620", "C", "500.00", "BUY", 0)]
        with pytest.raises(ComboValidationError, match="ratio"):
            validate_legs(legs)

    def test_opt_invalid_right(self) -> None:
        legs = [LegSpec("SPY", "OPT", "20260620", "X", "500.00", "BUY", 1)]
        with pytest.raises(ComboValidationError, match="right"):
            validate_legs(legs)

    def test_opt_zero_strike(self) -> None:
        legs = [LegSpec("SPY", "OPT", "20260620", "C", "0.00", "BUY", 1)]
        with pytest.raises(ComboValidationError, match="strike"):
            validate_legs(legs)

    def test_opt_garbage_strike(self) -> None:
        legs = [LegSpec("SPY", "OPT", "20260620", "C", "abc", "BUY", 1)]
        with pytest.raises(ComboValidationError, match="strike"):
            validate_legs(legs)

    def test_opt_bad_expiry(self) -> None:
        legs = [LegSpec("SPY", "OPT", "2026", "C", "500.00", "BUY", 1)]
        with pytest.raises(ComboValidationError, match="expiry"):
            validate_legs(legs)

    def test_stk_legs_ok(self) -> None:
        legs = [LegSpec("SPY", "STK", "", "", "0.00", "BUY", 1)]
        out = validate_legs(legs)
        assert len(out) == 1

    def test_unknown_sec_type(self) -> None:
        legs = [LegSpec("SPY", "BOND", "", "", "0.00", "BUY", 1)]
        with pytest.raises(ComboValidationError, match="sec_type"):
            validate_legs(legs)


class TestBuildOrderRequest:
    def test_happy_path_buy(self) -> None:
        req = build_order_request(
            trade_id="t-1",
            underlying="SPY",
            strategy_type="debit_spread",
            legs=make_legs(),
            action="buy",
            quantity=2,
            limit_price="1.5000",
            trace_id="trace-1",
        )
        assert req.action is OrderAction.BUY
        assert req.quantity == 2
        assert req.trade_id == "t-1"
        assert len(req.legs) == 2

    def test_happy_path_sell(self) -> None:
        req = build_order_request(
            trade_id="t-2",
            underlying="SPY",
            strategy_type="debit_spread",
            legs=make_legs(),
            action="sell",
            quantity=1,
            limit_price="0.50",
            trace_id="trace-2",
        )
        assert req.action is OrderAction.SELL

    def test_quantity_zero_rejected(self) -> None:
        with pytest.raises(ComboValidationError, match="quantity"):
            build_order_request(
                trade_id="t-3",
                underlying="SPY",
                strategy_type="debit_spread",
                legs=make_legs(),
                action="buy",
                quantity=0,
                limit_price="1.0",
                trace_id="t",
            )

    def test_invalid_action_rejected(self) -> None:
        with pytest.raises(ComboValidationError, match="action"):
            build_order_request(
                trade_id="t-4",
                underlying="SPY",
                strategy_type="debit_spread",
                legs=make_legs(),
                action="foobar",
                quantity=1,
                limit_price="1.0",
                trace_id="t",
            )

    def test_underlying_mismatch_rejected(self) -> None:
        with pytest.raises(ComboValidationError, match="underlying"):
            build_order_request(
                trade_id="t-5",
                underlying="QQQ",  # doesn't match leg symbols
                strategy_type="debit_spread",
                legs=make_legs(),
                action="buy",
                quantity=1,
                limit_price="1.0",
                trace_id="t",
            )

    def test_strategy_count_mismatch_rejected(self) -> None:
        with pytest.raises(ComboValidationError, match="legs"):
            build_order_request(
                trade_id="t-6",
                underlying="SPY",
                strategy_type="iron_condor",  # needs 4
                legs=make_legs(),  # only 2
                action="buy",
                quantity=1,
                limit_price="1.0",
                trace_id="t",
            )


class TestFromTradeApproval:
    def test_basic_payload(self) -> None:
        payload = make_trade_approval()
        req = from_trade_approval(payload)
        assert req.action is OrderAction.BUY
        assert req.quantity == 1
        assert req.expected_mid == "1.0000"
        assert req.trade_id == payload["trade_id"]

    def test_missing_expected_mid_yields_none(self) -> None:
        payload = make_trade_approval(expected_mid=None)
        payload.pop("expected_mid", None)
        req = from_trade_approval(payload)
        assert req.expected_mid is None

    def test_explicit_trace_id_overrides(self) -> None:
        payload = make_trade_approval()
        req = from_trade_approval(payload, trace_id="explicit-trace")
        assert req.trace_id == "explicit-trace"

    def test_invalid_payload_raises(self) -> None:
        payload = make_trade_approval(quantity=0)
        with pytest.raises(ComboValidationError):
            from_trade_approval(payload)
