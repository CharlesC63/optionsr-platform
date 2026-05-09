"""Tests for :mod:`optionsr_bt.dsr` (M11.3 Deflated Sharpe Ratio)."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

# Ensure the M11.3 module is importable when running from the repo root.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_BT_SRC = _REPO_ROOT / 'libs' / 'optionsr_bt' / 'src'
if str(_BT_SRC) not in sys.path:
    sys.path.insert(0, str(_BT_SRC))

from optionsr_bt.dsr import (  # noqa: E402
    DSRConfig,
    DSRResult,
    _expected_max_sharpe,
    compute_dsr,
)


def _gauss_returns(seed: int, T: int, mu: float = 0.001, sigma: float = 0.01) -> pd.Series:
    rng = np.random.default_rng(seed)
    return pd.Series(rng.normal(mu, sigma, size=T))


def test_dsr_single_trial_no_deflation() -> None:
    r = _gauss_returns(0, T=252, mu=0.002, sigma=0.01)
    res = compute_dsr(r, trial_sharpes=[r.mean() / r.std(ddof=1)])
    assert res.expected_max_sharpe == 0.0
    # With one trial, passed depends only on the raw Sharpe being significant.
    assert res.sharpe_observed > 0.0


def test_dsr_many_trials_crashes() -> None:
    r = _gauss_returns(1, T=252, mu=0.001, sigma=0.01)
    sharpes = list(np.linspace(-1.0, 1.0, 1000))  # var ≈ 0.33, plenty
    res = compute_dsr(r, trial_sharpes=sharpes)
    assert res.passed is False
    assert res.p_value < 0.5


def test_dsr_negative_skew_penalty() -> None:
    rng = np.random.default_rng(7)
    base = rng.normal(0.001, 0.01, size=400)
    # Construct a pair with the same Sharpe but different skew signs.
    pos = pd.Series(base.copy())
    neg = pd.Series(-base + 2 * base.mean())  # mirror around mean → flips skew

    # Re-scale so both have the *same* sample mean and std (hence Sharpe).
    def _normalize(x: pd.Series, target_mean: float, target_std: float) -> pd.Series:
        z = (x - x.mean()) / x.std(ddof=1)
        return z * target_std + target_mean

    target_mean, target_std = pos.mean(), pos.std(ddof=1)
    pos = _normalize(pos, target_mean, target_std)
    neg = _normalize(neg, target_mean, target_std)
    assert math.isclose(pos.mean(), neg.mean(), rel_tol=1e-9, abs_tol=1e-12)
    assert math.isclose(pos.std(ddof=1), neg.std(ddof=1), rel_tol=1e-9, abs_tol=1e-12)
    # Make sure we actually built opposite-sign skews.
    assert pos.skew() * neg.skew() < 0.0
    if pos.skew() < 0.0:
        pos, neg = neg, pos  # ensure `neg` is the negative-skew one

    trials = [0.5, 1.0, 1.5, 2.0]
    res_pos = compute_dsr(pos, trial_sharpes=trials)
    res_neg = compute_dsr(neg, trial_sharpes=trials)
    assert res_neg.p_value < res_pos.p_value


def test_dsr_reference_hand_computed() -> None:
    rng = np.random.default_rng(42)
    r = pd.Series(rng.normal(0.02, 0.01, size=252))
    trials = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 0.0, -0.5, 1.2, 1.8]

    res = compute_dsr(r, trial_sharpes=trials)

    # Hand-computation using the same formula (self-validating).
    sr = float(r.mean() / r.std(ddof=1))
    skew = float(r.skew())
    kurt = float(r.kurt()) + 3.0
    T = len(r)
    var_trials = float(np.var(np.asarray(trials, dtype=float), ddof=1))
    gamma = 0.5772156649
    n = len(trials)
    e_max = math.sqrt(var_trials) * (
        (1.0 - gamma) * norm.ppf(1.0 - 1.0 / n)
        + gamma * norm.ppf(1.0 - 1.0 / (n * math.e))
    )
    sigma_sr = math.sqrt(
        (1.0 - skew * sr + ((kurt - 1.0) / 4.0) * sr ** 2) / (T - 1)
    )
    z = (sr - e_max) / sigma_sr
    p_expected = float(norm.cdf(z))

    assert res.p_value == pytest.approx(p_expected, abs=1e-6)
    assert res.expected_max_sharpe == pytest.approx(e_max, abs=1e-6)


def test_dsr_zero_variance_trials() -> None:
    r = _gauss_returns(2, T=252)
    res = compute_dsr(r, trial_sharpes=[1.0] * 50)
    assert res.expected_max_sharpe == 0.0


def test_dsr_returns_dataclass_shape() -> None:
    r = _gauss_returns(3, T=252)
    res = compute_dsr(r, trial_sharpes=[0.5, 1.0])
    assert isinstance(res, DSRResult)
    expected = {
        'sharpe_observed', 'expected_max_sharpe', 'n_trials',
        'n_observations', 'z_score', 'p_value', 'passed', 'skew', 'kurt',
    }
    assert expected <= set(res.__dataclass_fields__.keys())
    assert len(expected) == 9


def test_dsr_empty_returns_raises_or_nan() -> None:
    res = compute_dsr(pd.Series([], dtype=float), trial_sharpes=[1.0])
    assert math.isnan(res.p_value)
    assert res.passed is False


def _symmetrize(s: pd.Series) -> pd.Series:
    """Force skew → 0 by mirroring around the mean."""
    m = s.mean()
    mirror = 2 * m - s
    return pd.concat([s, mirror], ignore_index=True)


def test_dsr_high_kurt_penalty() -> None:
    """Higher kurtosis → smaller z_score (penalty), holding skew and Sharpe equal.

    We assert on z_score rather than p_value because Φ(z) saturates at 1.0
    for z > ~8 in float64, hiding real kurtosis effects in the comparison.
    """
    rng = np.random.default_rng(11)
    T_half = 500

    target_mean = 0.005
    target_std = 0.01

    g_raw = rng.normal(0.0, 1.0, size=T_half)
    h_raw = rng.standard_t(df=4, size=T_half)

    g_sym = _symmetrize(pd.Series(g_raw))
    h_sym = _symmetrize(pd.Series(h_raw))

    g = (g_sym - g_sym.mean()) / g_sym.std(ddof=1) * target_std + target_mean
    h = (h_sym - h_sym.mean()) / h_sym.std(ddof=1) * target_std + target_mean

    # Identical mean and std → identical Sharpe.
    assert math.isclose(g.mean(), h.mean(), rel_tol=1e-9, abs_tol=1e-12)
    assert math.isclose(g.std(ddof=1), h.std(ddof=1), rel_tol=1e-9, abs_tol=1e-12)
    # Skew controlled to ~0 in both via symmetrization.
    assert abs(g.skew()) < 0.05, f"gaussian skew not killed: {g.skew()}"
    assert abs(h.skew()) < 0.05, f"heavy skew not killed: {h.skew()}"
    # Heavy series has strictly larger kurtosis.
    assert h.kurt() > g.kurt() + 1.0, f"kurt gap too small: {g.kurt()} vs {h.kurt()}"

    trials = [0.1, 0.2, 0.3, 0.4]
    res_g = compute_dsr(g, trial_sharpes=trials)
    res_h = compute_dsr(h, trial_sharpes=trials)

    # Sharpe must be identical (sanity).
    assert math.isclose(res_g.sharpe_observed, res_h.sharpe_observed, rel_tol=1e-9)
    # E[max] must be identical (same trial set).
    assert math.isclose(res_g.expected_max_sharpe, res_h.expected_max_sharpe, rel_tol=1e-9)

    # CORE ASSERTION: heavy-tail z_score is strictly lower than gaussian's
    # because σ_SR = √((1 + (kurt-1)/4 · SR²) / (T-1)) grows with kurtosis,
    # and z = (SR - E[max]) / σ_SR. Both numerators are equal, so the larger
    # σ in the heavy case shrinks z.
    assert res_h.z_score < res_g.z_score, (
        f"kurt penalty on z failed: gaussian z={res_g.z_score:.4f} (kurt={res_g.kurt:.2f}) "
        f"vs heavy z={res_h.z_score:.4f} (kurt={res_h.kurt:.2f})"
    )

    # Quantify: at SR=0.5, kurt_g≈3, kurt_h≈5, the σ ratio should be:
    #   √((1 + (5-1)/4 · 0.25) / (1 + (3-1)/4 · 0.25)) = √(1.25/1.125) ≈ 1.054
    # so z_h / z_g should be ≈ 1/1.054 ≈ 0.949
    z_ratio = res_h.z_score / res_g.z_score
    assert 0.93 < z_ratio < 0.97, (
        f"z ratio outside expected band: {z_ratio:.4f} (expected ≈0.949)"
    )

def test_dsr_high_kurt_penalty() -> None:
    """Higher kurtosis → lower DSR p_value, holding skew and Sharpe equal."""
    rng = np.random.default_rng(11)
    T_half = 500

    # Build two series with controlled SR, controlled skew (both ≈ 0 after
    # symmetrization), differing kurtosis.
    target_mean = 0.005
    target_std = 0.01

    # Gaussian baseline.
    g_raw = rng.normal(0.0, 1.0, size=T_half)
    # Heavy-tailed (Student-t df=4 → excess kurt ≈ 6).
    h_raw = rng.standard_t(df=4, size=T_half)

    # Symmetrize both to kill skew.
    g_sym = _symmetrize(pd.Series(g_raw))
    h_sym = _symmetrize(pd.Series(h_raw))

    # Standardize then rescale to identical mean and std → identical Sharpe.
    g = (g_sym - g_sym.mean()) / g_sym.std(ddof=1) * target_std + target_mean
    h = (h_sym - h_sym.mean()) / h_sym.std(ddof=1) * target_std + target_mean

    # Sanity checks.
    assert math.isclose(g.mean(), h.mean(), rel_tol=1e-9, abs_tol=1e-12)
    assert math.isclose(g.std(ddof=1), h.std(ddof=1), rel_tol=1e-9, abs_tol=1e-12)
    # Skew should be ~0 in both after symmetrization.
    assert abs(g.skew()) < 0.05, f"gaussian skew not killed: {g.skew()}"
    assert abs(h.skew()) < 0.05, f"heavy skew not killed: {h.skew()}"
    # Heavy series must have strictly larger kurtosis.
    assert h.kurt() > g.kurt() + 1.0, f"kurt gap too small: {g.kurt()} vs {h.kurt()}"

    # SR ≈ 0.5 — large enough that the kurtosis term in σ_SR matters,
    # but not so large that everything passes trivially.
    trials = [0.1, 0.2, 0.3, 0.4]  # all below observed SR → DSR should be high
    res_g = compute_dsr(g, trial_sharpes=trials)
    res_h = compute_dsr(h, trial_sharpes=trials)

    # CORE ASSERTION: assert on z_score not p_value. Φ(z) saturates at 1.0
    # in float64 once z > ~8, hiding real kurtosis effects in p-space.
    # σ_SR = √((1 + (kurt-1)/4 · SR²) / (T-1)) grows with kurtosis →
    # z = (SR - E[max]) / σ_SR shrinks for heavy-tail at fixed numerator.
    assert res_h.z_score < res_g.z_score, (
        f"kurt penalty on z failed: gaussian z={res_g.z_score:.4f} "
        f"(kurt={res_g.kurt:.2f}) vs heavy z={res_h.z_score:.4f} "
        f"(kurt={res_h.kurt:.2f})"
    )
    # Quantitative band: at SR=0.5, kurt_g≈3, kurt_h≈5,
    # σ ratio ≈ √(1.25/1.125) ≈ 1.054 → z_h/z_g ≈ 0.949
    z_ratio = res_h.z_score / res_g.z_score
    assert 0.93 < z_ratio < 0.97, (
        f"z ratio outside expected band: {z_ratio:.4f} (expected ≈0.949)"
    )

