"""Tests for ``research.gates.tail_hedge_effectiveness``.

100% line + branch coverage of the gate, covering:

* every pass and fail branch (sample, hit, PF, cost)
* the no-tail-days short-circuit (mask.any() == False)
* annualised_cost_from_premium argument validation
* degrade_to_fail reason-code lookup
* pass-through of locked constants
"""

from __future__ import annotations

import math

import pytest
from research.gates.tail_hedge_effectiveness import (
    MIN_TAIL_SAMPLES,
    SLEEVE_M_ANNUAL_COST_CAP,
    TAIL_DECILE_HIT_FLOOR,
    TAIL_DECILE_PCT,
    TAIL_PROFIT_FACTOR_FLOOR,
    TailHedgeGateResult,
    _profit_factor,  # type: ignore[attr-defined]
    annualised_cost_from_premium,
    degrade_to_fail,
    evaluate_tail_hedge,
)


def test_locked_constants() -> None:
    assert SLEEVE_M_ANNUAL_COST_CAP == 0.015
    assert TAIL_DECILE_HIT_FLOOR == 0.70
    assert MIN_TAIL_SAMPLES == 80
    assert TAIL_DECILE_PCT == 0.10
    assert TAIL_PROFIT_FACTOR_FLOOR == 1.0


def test_evaluate_passes_when_all_gates_satisfied() -> None:
    n = 1000
    book = [-0.05 if i < 100 else 0.001 for i in range(n)]
    sleeve: list[float] = []
    for i in range(n):
        if i < 100:
            sleeve.append(0.05 if i < 80 else -0.01)
        else:
            sleeve.append(-0.001)
    out = evaluate_tail_hedge(
        sleeve_pnl=sleeve,
        book_pnl=book,
        annualised_cost=0.012,
    )
    assert out.passed, out.failing_gates()
    assert "tail_count" in out.summary
    assert out.failing_gates() == ()


def test_evaluate_fails_when_sample_below_floor() -> None:
    book = [-0.05] * 30 + [0.001] * 70
    sleeve = [0.05] * 30 + [-0.001] * 70
    out = evaluate_tail_hedge(
        sleeve_pnl=sleeve,
        book_pnl=book,
        annualised_cost=0.001,
    )
    assert not out.passed
    assert "tail_sample_size" in out.failing_gates()


def test_evaluate_fails_when_hit_rate_below_floor() -> None:
    n = 1000
    book = [-0.05 if i < 100 else 0.001 for i in range(n)]
    sleeve = [-0.05 if i < 100 else -0.001 for i in range(n)]
    out = evaluate_tail_hedge(
        sleeve_pnl=sleeve,
        book_pnl=book,
        annualised_cost=0.001,
    )
    assert not out.passed
    assert "tail_decile_hit_rate" in out.failing_gates()


def test_evaluate_fails_when_pf_below_floor() -> None:
    n = 1000
    sleeve: list[float] = []
    book: list[float] = []
    for i in range(n):
        if i < 100:
            book.append(-0.05)
            sleeve.append(0.001 if i < 75 else -0.10)
        else:
            book.append(0.001)
            sleeve.append(-0.0005)
    out = evaluate_tail_hedge(
        sleeve_pnl=sleeve,
        book_pnl=book,
        annualised_cost=0.001,
    )
    assert "tail_profit_factor" in out.failing_gates()


def test_evaluate_fails_when_cost_above_cap() -> None:
    n = 1000
    book = [-0.05 if i < 100 else 0.001 for i in range(n)]
    sleeve = [0.05 if i < 100 else -0.001 for i in range(n)]
    out = evaluate_tail_hedge(
        sleeve_pnl=sleeve,
        book_pnl=book,
        annualised_cost=0.99,
    )
    assert not out.passed
    assert "annualised_cost" in out.failing_gates()


def test_evaluate_rejects_mismatched_lengths() -> None:
    with pytest.raises(ValueError, match="same length"):
        evaluate_tail_hedge(sleeve_pnl=[1.0, 2.0], book_pnl=[1.0], annualised_cost=0.01)


def test_evaluate_no_tail_days_branch() -> None:
    out = evaluate_tail_hedge(
        sleeve_pnl=[],
        book_pnl=[],
        annualised_cost=0.0,
    )
    assert not out.passed
    assert "tail_sample_size" in out.failing_gates()


def test_profit_factor_handles_pure_winners() -> None:
    import pandas as pd

    series = pd.Series([1.0, 2.0, 3.0])
    assert _profit_factor(series) == math.inf


def test_profit_factor_handles_zero_total() -> None:
    import pandas as pd

    assert math.isnan(_profit_factor(pd.Series([], dtype=float)))


def test_profit_factor_handles_pure_zeros() -> None:
    import pandas as pd

    series = pd.Series([0.0, 0.0])
    assert math.isnan(_profit_factor(series))


def test_annualised_cost_basic() -> None:
    out = annualised_cost_from_premium(total_premium_spend=100.0, nav=10_000.0, days=252)
    assert out == pytest.approx(0.01)


def test_annualised_cost_rejects_zero_nav() -> None:
    with pytest.raises(ValueError, match="nav"):
        annualised_cost_from_premium(total_premium_spend=10.0, nav=0.0, days=252)


def test_annualised_cost_rejects_zero_days() -> None:
    with pytest.raises(ValueError, match="days"):
        annualised_cost_from_premium(total_premium_spend=10.0, nav=10.0, days=0)


def test_degrade_to_fail_known_reason() -> None:
    out = degrade_to_fail("synthetic_kernel")
    assert isinstance(out, TailHedgeGateResult)
    assert not out.passed
    assert out.summary["reason_code"] == 1.0


def test_degrade_to_fail_unknown_reason() -> None:
    out = degrade_to_fail("totally_unknown")
    assert out.summary["reason_code"] == 0.0


def test_degrade_to_fail_empty_reason() -> None:
    out = degrade_to_fail("")
    assert out.summary["reason_code"] == 0.0


def test_to_dict_round_trip() -> None:
    out = evaluate_tail_hedge(
        sleeve_pnl=[0.1, -0.05] * 100,
        book_pnl=[-0.05, 0.01] * 100,
        annualised_cost=0.01,
    )
    payload = out.to_dict()
    assert "passed" in payload
    assert "outcomes" in payload
    assert "summary" in payload
    assert isinstance(payload["failing_gates"], list)
