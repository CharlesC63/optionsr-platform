"""Deflated Sharpe Ratio (DSR) per Bailey & López de Prado, 2014.

Reference:
    Bailey, D.H., López de Prado, M. (2014). "The Deflated Sharpe Ratio:
    Correcting for Selection Bias, Backtest Overfitting, and Non-Normality."
    Journal of Portfolio Management, 40(5), 94-107.

The DSR adjusts an observed Sharpe ratio for (a) the selection bias induced
by trying many strategy variants and (b) the non-normality of returns
(skewness and excess kurtosis).  A strategy "passes" when the probability
that its true Sharpe is greater than zero, after deflation, exceeds the
configured confidence level.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
import structlog
from scipy.stats import norm

logger = structlog.get_logger(__name__)

# Euler-Mascheroni constant used in the Bailey-López de Prado expected-max
# Sharpe approximation.
_EULER_GAMMA: float = 0.5772156649


@dataclass(frozen=True)
class DSRConfig:
    """Configuration for :func:`compute_dsr`.

    Attributes:
        confidence: One-sided confidence threshold the deflated p-value must
            exceed for ``passed`` to be ``True``. Defaults to 0.95.
    """

    confidence: float = 0.95


@dataclass(frozen=True)
class DSRResult:
    """Container for the output of :func:`compute_dsr`.

    Attributes:
        sharpe_observed: Observed (raw) Sharpe ratio of the chosen strategy.
        expected_max_sharpe: Expected maximum Sharpe under the null across
            ``n_trials`` independent attempts (Bailey-López de Prado approx).
        n_trials: Number of independent strategy variants considered.
        n_observations: Length of the returns series ``T``.
        z_score: Deflated z-statistic.
        p_value: One-sided probability that the true Sharpe exceeds zero.
        passed: ``True`` iff ``p_value > config.confidence``.
        skew: Sample skewness of returns.
        kurt: Sample kurtosis (non-excess; i.e. excess + 3).
    """

    sharpe_observed: float
    expected_max_sharpe: float
    n_trials: int
    n_observations: int
    z_score: float
    p_value: float
    passed: bool
    skew: float
    kurt: float


def _expected_max_sharpe(n_trials: int, var_trial_sharpes: float) -> float:
    """Bailey-López de Prado expected max Sharpe across N independent trials.

    Implements the closed-form approximation:

        E[max SR] ≈ √V × ((1−γ)·Φ⁻¹(1 − 1/N) + γ·Φ⁻¹(1 − 1/(N·e)))

    where γ is the Euler-Mascheroni constant and V is the cross-trial variance
    of the candidate Sharpe ratios.

    Args:
        n_trials: Number of strategy variants tried (``N``). Must be ≥ 1.
        var_trial_sharpes: Variance of the Sharpe ratios across trials.

    Returns:
        float: Expected maximum Sharpe under the null. Returns ``0.0`` when
        ``n_trials == 1`` or ``var_trial_sharpes <= 0`` (no deflation).
    """
    if n_trials <= 1:
        return 0.0
    if var_trial_sharpes is None or not np.isfinite(var_trial_sharpes):
        return 0.0
    if var_trial_sharpes <= 0.0:
        return 0.0

    sqrt_v = math.sqrt(var_trial_sharpes)
    term_a = (1.0 - _EULER_GAMMA) * norm.ppf(1.0 - 1.0 / n_trials)
    term_b = _EULER_GAMMA * norm.ppf(1.0 - 1.0 / (n_trials * math.e))
    return float(sqrt_v * (term_a + term_b))


def _observed_sharpe(returns: pd.Series) -> tuple[float, float, float, int]:
    """Compute the raw Sharpe and shape statistics of a returns series.

    Args:
        returns: Periodic returns (e.g. daily) as a pandas Series.

    Returns:
        tuple[float, float, float, int]: ``(sharpe, skew, kurt, T)`` where
        ``sharpe`` uses ``ddof=1`` standard deviation, ``skew`` is the sample
        skewness, ``kurt`` is the *non-excess* kurtosis (excess + 3), and
        ``T`` is the number of observations.
    """
    r = pd.Series(returns).dropna().astype(float)
    T = int(r.shape[0])
    if T == 0:
        return float('nan'), float('nan'), float('nan'), 0

    std = float(r.std(ddof=1))
    mean = float(r.mean())
    if not np.isfinite(std) or std == 0.0:
        sharpe = float('nan')
    else:
        sharpe = mean / std

    skew = float(r.skew()) if T >= 3 else float('nan')
    kurt_excess = float(r.kurt()) if T >= 4 else float('nan')
    kurt = kurt_excess + 3.0 if np.isfinite(kurt_excess) else float('nan')
    return sharpe, skew, kurt, T


def compute_dsr(
    returns: pd.Series,
    trial_sharpes,
    config: DSRConfig = DSRConfig(),
) -> DSRResult:
    """Compute the Deflated Sharpe Ratio for a chosen strategy.

    Uses the published Bailey-López de Prado standard error of the Sharpe
    ratio that already accounts for higher moments:

        σ_SR = √( (1 − skew·SR + (kurt − 1)/4 · SR²) / (T − 1) )

    The deflated z-score is::

        z = (SR_obs − E[max SR]) / σ_SR

    and ``p_value = Φ(z)`` is interpreted as the one-sided probability that
    the true Sharpe exceeds zero. The strategy ``passed`` iff
    ``p_value > config.confidence``.

    Args:
        returns: Returns series of the chosen (winning) strategy.
        trial_sharpes: Iterable of Sharpe ratios across all candidate
            strategies considered. ``len`` of this is taken as ``n_trials``.
        config: DSR configuration (confidence level).

    Returns:
        DSRResult: All inputs, intermediate stats, and the pass/fail verdict.
    """
    sharpe_obs, skew, kurt, T = _observed_sharpe(pd.Series(returns))
    trial_arr = np.asarray(list(trial_sharpes), dtype=float)
    n_trials = int(trial_arr.shape[0])

    if n_trials > 1:
        var_trials = float(np.var(trial_arr, ddof=1))
    else:
        var_trials = 0.0

    e_max = _expected_max_sharpe(n_trials, var_trials)

    # Bailey-López de Prado SR standard error (already includes the 1/(T-1)).
    if T < 2 or not np.isfinite(sharpe_obs):
        sigma_sr = float('nan')
    else:
        skew_use = skew if np.isfinite(skew) else 0.0
        kurt_use = kurt if np.isfinite(kurt) else 3.0
        var_term = 1.0 - skew_use * sharpe_obs + ((kurt_use - 1.0) / 4.0) * (
            sharpe_obs ** 2
        )
        if not np.isfinite(var_term) or var_term <= 0.0:
            sigma_sr = float('nan')
        else:
            sigma_sr = math.sqrt(var_term / (T - 1))

    if (
        not np.isfinite(sigma_sr)
        or sigma_sr == 0.0
        or not np.isfinite(sharpe_obs)
    ):
        z = float('nan')
        p_value = float('nan')
        passed = False
    else:
        z = (sharpe_obs - e_max) / sigma_sr
        p_value = float(norm.cdf(z))
        passed = bool(p_value > config.confidence)

    logger.info(
        'dsr_computed',
        sharpe_observed=sharpe_obs,
        expected_max_sharpe=e_max,
        n_trials=n_trials,
        n_observations=T,
        z=z,
        p_value=p_value,
        passed=passed,
    )

    return DSRResult(
        sharpe_observed=float(sharpe_obs) if np.isfinite(sharpe_obs) else float('nan'),
        expected_max_sharpe=float(e_max),
        n_trials=n_trials,
        n_observations=T,
        z_score=float(z) if np.isfinite(z) else float('nan'),
        p_value=float(p_value) if np.isfinite(p_value) else float('nan'),
        passed=passed,
        skew=float(skew) if np.isfinite(skew) else float('nan'),
        kurt=float(kurt) if np.isfinite(kurt) else float('nan'),
    )
