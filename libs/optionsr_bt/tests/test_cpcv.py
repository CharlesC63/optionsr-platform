"""Tests for CPCV splits, DSR, and PBO."""

from __future__ import annotations

import math
from itertools import combinations

import numpy as np
import pandas as pd
import pytest
from optionsr_bt.cpcv import (
    CPCVConfig,
    cpcv_splits,
    deflated_sharpe_ratio,
    probabilistic_sharpe_ratio,
    probability_of_backtest_overfitting,
)


def _ts(n: int) -> pd.DatetimeIndex:
    return pd.date_range("2024-01-01", periods=n, freq="D")


class TestCPCVConfig:
    def test_default(self) -> None:
        c = CPCVConfig()
        assert c.n_splits == 6 and c.n_test_groups == 2 and c.embargo_pct == 0.01

    def test_validates_n_splits(self) -> None:
        with pytest.raises(ValueError, match="n_splits"):
            CPCVConfig(n_splits=1)

    def test_validates_n_test_groups(self) -> None:
        with pytest.raises(ValueError, match="n_test_groups"):
            CPCVConfig(n_splits=4, n_test_groups=4)

    def test_validates_embargo(self) -> None:
        with pytest.raises(ValueError, match="embargo"):
            CPCVConfig(embargo_pct=1.5)


class TestCPCVSplits:
    def test_split_count_matches_combinations(self) -> None:
        ts = _ts(120)
        cfg = CPCVConfig(n_splits=6, n_test_groups=2, embargo_pct=0.0)
        splits = list(cpcv_splits(ts, cfg))
        # C(6,2) = 15
        assert len(splits) == len(list(combinations(range(6), 2))) == 15

    def test_split_count_for_n_test_one(self) -> None:
        ts = _ts(120)
        cfg = CPCVConfig(n_splits=5, n_test_groups=1, embargo_pct=0.0)
        splits = list(cpcv_splits(ts, cfg))
        assert len(splits) == 5

    def test_train_test_disjoint(self) -> None:
        ts = _ts(120)
        cfg = CPCVConfig(n_splits=6, n_test_groups=2, embargo_pct=0.0)
        for tr, te in cpcv_splits(ts, cfg):
            assert len(np.intersect1d(tr, te)) == 0

    def test_embargo_shrinks_train(self) -> None:
        ts = _ts(120)
        no_emb = list(cpcv_splits(ts, CPCVConfig(n_splits=6, n_test_groups=2)))
        with_emb = list(
            cpcv_splits(
                ts, CPCVConfig(n_splits=6, n_test_groups=2, embargo_pct=0.05)
            )
        )
        assert len(no_emb) == len(with_emb)
        for (tr_a, _), (tr_b, _) in zip(no_emb, with_emb, strict=True):
            assert len(tr_b) <= len(tr_a)

    def test_indices_in_bounds(self) -> None:
        ts = _ts(60)
        cfg = CPCVConfig(n_splits=4, n_test_groups=2)
        for tr, te in cpcv_splits(ts, cfg):
            assert tr.min() >= 0 and tr.max() < 60
            assert te.min() >= 0 and te.max() < 60

    def test_rejects_too_few_obs(self) -> None:
        cfg = CPCVConfig(n_splits=10, n_test_groups=2)
        with pytest.raises(ValueError, match="at least"):
            list(cpcv_splits(_ts(5), cfg))

    def test_rejects_non_monotonic(self) -> None:
        ts = pd.DatetimeIndex(["2024-01-03", "2024-01-01", "2024-01-02"])
        cfg = CPCVConfig(n_splits=3, n_test_groups=1, embargo_pct=0.0)
        with pytest.raises(ValueError, match="monotonic"):
            list(cpcv_splits(ts, cfg))

    def test_test_indices_are_sorted(self) -> None:
        ts = _ts(60)
        cfg = CPCVConfig(n_splits=4, n_test_groups=2, embargo_pct=0.0)
        for _, te in cpcv_splits(ts, cfg):
            assert (te[1:] >= te[:-1]).all()


class TestPSR:
    def test_psr_above_one_when_strong_signal(self) -> None:
        # high SR with low skew/kurt -> probability close to 1
        psr = probabilistic_sharpe_ratio(sr=2.0, sr_benchmark=0.0, n=252, skew=0.0, kurt=0.0)
        assert psr > 0.99

    def test_psr_below_half_when_weak_signal(self) -> None:
        psr = probabilistic_sharpe_ratio(sr=0.0, sr_benchmark=0.5, n=252, skew=0.0, kurt=0.0)
        assert psr < 0.5

    def test_psr_handles_n_le_one(self) -> None:
        assert probabilistic_sharpe_ratio(1.0, 0.0, 1, 0.0, 0.0) == 0.0


class TestDSR:
    def test_known_value_strong_signal_one_trial(self) -> None:
        rng = np.random.default_rng(42)
        # 1000 IID returns with a strong drift -> SR ~ 1.0; with n_trials=1
        # the deflation reduces to PSR(SR, 0).
        r = pd.Series(rng.normal(loc=0.001, scale=0.001, size=1000))
        dsr = deflated_sharpe_ratio([r], n_trials=1)
        # PSR at benchmark zero with such a strong signal must be near 1.
        assert 0.99 <= dsr <= 1.0

    def test_dsr_decreases_with_more_trials(self) -> None:
        rng = np.random.default_rng(123)
        # Modest signal so deflation is observable rather than clipping at 1.
        r = pd.Series(rng.normal(loc=0.0005, scale=0.005, size=200))
        dsr_low = deflated_sharpe_ratio([r], n_trials=1)
        dsr_high = deflated_sharpe_ratio([r], n_trials=1000)
        assert dsr_high < dsr_low

    def test_dsr_zero_returns(self) -> None:
        r = pd.Series([0.0] * 100)
        dsr = deflated_sharpe_ratio([r], n_trials=10)
        # zero-return strategy -> SR=0 -> PSR(0, e_max>=0) <= 0.5
        assert 0.0 <= dsr <= 0.5

    def test_dsr_pools_multiple_splits(self) -> None:
        rng = np.random.default_rng(7)
        r1 = pd.Series(rng.normal(0.001, 0.001, 500))
        r2 = pd.Series(rng.normal(0.001, 0.001, 500))
        dsr = deflated_sharpe_ratio([r1, r2], n_trials=10)
        assert 0.0 <= dsr <= 1.0

    def test_dsr_rejects_zero_trials(self) -> None:
        r = pd.Series([0.001, 0.002])
        with pytest.raises(ValueError, match="n_trials"):
            deflated_sharpe_ratio([r], n_trials=0)

    def test_dsr_rejects_empty_input(self) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            deflated_sharpe_ratio([], n_trials=1)

    def test_dsr_within_tolerance(self) -> None:
        # Reference: deterministic returns where we know SR exactly.
        # mean=0.01, std (ddof=1) over [0.011, 0.009] is 0.001*sqrt(2)/sqrt(1)
        # but a longer series gives a stable comparison.
        rng = np.random.default_rng(2024)
        n = 5000
        r = pd.Series(rng.normal(0.0, 0.01, size=n))
        # zero-mean returns -> observed SR ≈ 0; with n_trials=1, PSR(0,0)=0.5
        dsr = deflated_sharpe_ratio([r], n_trials=1)
        assert math.isclose(dsr, 0.5, abs_tol=0.05)


class TestPBO:
    def test_pbo_in_unit_interval(self) -> None:
        rng = np.random.default_rng(1)
        is_ = rng.normal(size=(20, 50))
        oos = rng.normal(size=(20, 50))
        pbo = probability_of_backtest_overfitting(is_, oos)
        assert 0.0 <= pbo <= 1.0

    def test_pbo_known_high_when_oos_uncorrelated(self) -> None:
        rng = np.random.default_rng(42)
        n_configs, n_trials = 20, 200
        is_ = rng.normal(size=(n_configs, n_trials))
        oos = rng.normal(size=(n_configs, n_trials))  # independent
        pbo = probability_of_backtest_overfitting(is_, oos)
        # Independent: best IS config has 50/50 chance to land below median OOS.
        assert 0.35 <= pbo <= 0.65

    def test_pbo_low_when_perfectly_correlated(self) -> None:
        rng = np.random.default_rng(7)
        n_configs, n_trials = 10, 50
        is_ = rng.normal(size=(n_configs, n_trials))
        oos = is_ + rng.normal(scale=1e-6, size=(n_configs, n_trials))
        pbo = probability_of_backtest_overfitting(is_, oos)
        assert pbo < 0.05

    def test_pbo_high_when_anticorrelated(self) -> None:
        rng = np.random.default_rng(11)
        n_configs, n_trials = 10, 50
        is_ = rng.normal(size=(n_configs, n_trials))
        oos = -is_
        pbo = probability_of_backtest_overfitting(is_, oos)
        assert pbo > 0.95

    def test_pbo_rejects_shape_mismatch(self) -> None:
        with pytest.raises(ValueError, match="equal shape"):
            probability_of_backtest_overfitting(
                np.zeros((3, 4)), np.zeros((3, 5))
            )

    def test_pbo_rejects_1d(self) -> None:
        with pytest.raises(ValueError, match="2D"):
            probability_of_backtest_overfitting(
                np.zeros(4), np.zeros(4)
            )

    def test_pbo_rejects_too_few(self) -> None:
        with pytest.raises(ValueError, match="at least"):
            probability_of_backtest_overfitting(
                np.zeros((1, 5)), np.zeros((1, 5))
            )
