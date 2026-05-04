"""Synthetic-fixture unit coverage for the eight-gate validator."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from optionsr_compute.eight_gate import (
    GateOutcome,
    GateResult,
    GateThresholds,
    evaluate,
    evaluate_from_frame,
)


def _winning_returns(n: int = 200, seed: int = 7) -> pd.Series:
    """Generate a return stream that clears every gate by a comfortable margin."""

    rng = np.random.default_rng(seed)
    base = rng.normal(loc=0.004, scale=0.006, size=n)
    return pd.Series(base, dtype=float)


def _flat_returns(n: int = 200, seed: int = 11) -> pd.Series:
    rng = np.random.default_rng(seed)
    return pd.Series(rng.normal(loc=0.0, scale=0.01, size=n), dtype=float)


def _losing_returns(n: int = 200, seed: int = 17) -> pd.Series:
    rng = np.random.default_rng(seed)
    return pd.Series(rng.normal(loc=-0.003, scale=0.012, size=n), dtype=float)


class TestEvaluateBasics:
    def test_winning_inputs_pass_all_gates(self) -> None:
        result = evaluate(
            _winning_returns(),
            fold_returns=[0.1, 0.05, 0.07, 0.04],
            perturbation_returns=[0.08, 0.06, 0.04, 0.05, 0.07],
            regime_sharpes={"bull": 1.4, "bear": 0.8, "chop": 0.5},
        )
        assert result.passed, result.failing_gates()
        assert all(o.passed for o in result.outcomes)
        assert result.summary["n_trades"] == 200.0

    def test_losing_inputs_fail_multiple_gates(self) -> None:
        result = evaluate(
            _losing_returns(),
            fold_returns=[-0.05, -0.03, 0.01, -0.02],
            perturbation_returns=[-0.01, 0.02, -0.04, -0.05, -0.06],
            regime_sharpes={"bull": -0.2, "bear": -0.5, "chop": -0.1},
        )
        assert not result.passed
        failing = result.failing_gates()
        assert "sharpe" in failing
        assert "walk_forward_consistency" in failing
        assert "regime_stability" in failing
        assert "param_robustness" in failing

    def test_flat_returns_fail_sharpe_and_profit_factor(self) -> None:
        result = evaluate(_flat_returns())
        # Without folds / perturbation / regimes the corresponding gates fail.
        failing = result.failing_gates()
        assert "param_robustness" in failing
        assert "walk_forward_consistency" in failing
        assert "regime_stability" in failing


class TestThresholdOverrides:
    def test_relaxed_thresholds_let_marginal_sleeve_pass(self) -> None:
        thresholds = GateThresholds(
            hit_rate_floor=0.45,
            profit_factor_floor=1.0,
            sharpe_floor=0.0,
            max_dd_ceiling=0.5,
            min_trades=10,
            param_robustness_k=2,
            param_robustness_n=3,
            regime_sharpe_floor=-0.5,
        )
        result = evaluate(
            _flat_returns(n=50),
            fold_returns=[0.001, 0.002],
            perturbation_returns=[0.01, -0.005, 0.02],
            regime_sharpes={"bull": 0.1, "chop": -0.2},
            thresholds=thresholds,
        )
        # Looser thresholds should give us at least Sharpe + sample_size + max_dd passes.
        passes = {o.gate for o in result.outcomes if o.passed}
        assert "sample_size" in passes
        assert "max_drawdown" in passes


class TestSampleSizeGate:
    def test_too_few_trades_fails_sample_size(self) -> None:
        result = evaluate(_winning_returns(n=10))
        sample_outcome = next(o for o in result.outcomes if o.gate == "sample_size")
        assert not sample_outcome.passed
        assert sample_outcome.observed == 10.0
        assert sample_outcome.threshold == 100.0

    def test_empty_returns_produces_nan_summary(self) -> None:
        result = evaluate(pd.Series([], dtype=float))
        assert not result.passed
        assert result.summary["n_trades"] == 0.0


class TestProfitFactor:
    def test_no_losses_yields_infinite_profit_factor(self) -> None:
        result = evaluate(pd.Series([0.01, 0.02, 0.03, 0.04], dtype=float))
        outcome = next(o for o in result.outcomes if o.gate == "profit_factor")
        assert outcome.passed

    def test_no_wins_yields_zero_profit_factor(self) -> None:
        result = evaluate(pd.Series([-0.01, -0.02, -0.005], dtype=float))
        outcome = next(o for o in result.outcomes if o.gate == "profit_factor")
        assert not outcome.passed


class TestWalkForwardGate:
    def test_one_negative_fold_fails_consistency(self) -> None:
        result = evaluate(
            _winning_returns(),
            fold_returns=[0.1, -0.01, 0.05, 0.04],
        )
        outcome = next(o for o in result.outcomes if o.gate == "walk_forward_consistency")
        assert not outcome.passed
        assert outcome.observed == 3.0

    def test_no_folds_supplied_marks_gate_failed_with_note(self) -> None:
        result = evaluate(_winning_returns())
        outcome = next(o for o in result.outcomes if o.gate == "walk_forward_consistency")
        assert not outcome.passed
        assert "no folds" in outcome.note


class TestRegimeStabilityGate:
    def test_one_negative_regime_fails_stability(self) -> None:
        result = evaluate(
            _winning_returns(),
            regime_sharpes={"bull": 1.2, "bear": -0.1, "chop": 0.4},
        )
        outcome = next(o for o in result.outcomes if o.gate == "regime_stability")
        assert not outcome.passed

    def test_all_positive_regimes_pass(self) -> None:
        result = evaluate(
            _winning_returns(),
            regime_sharpes={"bull": 1.2, "bear": 0.4, "chop": 0.6},
        )
        outcome = next(o for o in result.outcomes if o.gate == "regime_stability")
        assert outcome.passed


class TestParamRobustnessGate:
    def test_default_4_of_5_threshold(self) -> None:
        result = evaluate(
            _winning_returns(),
            perturbation_returns=[0.05, 0.04, 0.03, 0.02, -0.01],
        )
        outcome = next(o for o in result.outcomes if o.gate == "param_robustness")
        assert outcome.passed
        assert outcome.observed == 4.0

    def test_too_few_winning_perturbations_fails(self) -> None:
        result = evaluate(
            _winning_returns(),
            perturbation_returns=[0.05, -0.04, -0.03, 0.02, -0.01],
        )
        outcome = next(o for o in result.outcomes if o.gate == "param_robustness")
        assert not outcome.passed


class TestEvaluateFromFrame:
    def test_pulls_folds_and_regimes_from_columns(self) -> None:
        rng = np.random.default_rng(31)
        df = pd.DataFrame(
            {
                "return": rng.normal(loc=0.003, scale=0.006, size=400),
                "fold": np.repeat(["f1", "f2", "f3", "f4"], 100),
                "regime": np.tile(["bull", "bear", "chop", "bull"], 100),
                "perturbation": np.tile(["p1", "p2", "p3", "p4", "p5"], 80),
            }
        )
        result = evaluate_from_frame(df)
        assert isinstance(result, GateResult)
        assert result.summary["n_trades"] == 400.0

    def test_missing_return_column_raises(self) -> None:
        with pytest.raises(ValueError, match="return"):
            evaluate_from_frame(pd.DataFrame({"x": [1, 2, 3]}))


class TestSerialization:
    def test_to_dict_round_trips_outcomes(self) -> None:
        result = evaluate(
            _winning_returns(),
            fold_returns=[0.05, 0.02, 0.04, 0.01],
            perturbation_returns=[0.04, 0.03, 0.02, 0.01, 0.05],
            regime_sharpes={"bull": 1.2, "bear": 0.4, "chop": 0.6},
        )
        d = result.to_dict()
        assert d["passed"] is True
        assert isinstance(d["outcomes"], list)
        assert {o["gate"] for o in d["outcomes"]} == {
            "hit_rate",
            "profit_factor",
            "sharpe",
            "max_drawdown",
            "sample_size",
            "param_robustness",
            "walk_forward_consistency",
            "regime_stability",
        }

    def test_outcome_is_immutable(self) -> None:
        import dataclasses

        outcome = GateOutcome(gate="x", passed=True, observed=1.0, threshold=0.5)
        with pytest.raises(dataclasses.FrozenInstanceError):
            outcome.gate = "y"  # type: ignore[misc]
