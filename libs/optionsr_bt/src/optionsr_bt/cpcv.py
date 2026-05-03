"""Combinatorial Purged Cross-Validation, DSR, and PBO.

References
----------
* Lopez de Prado, *Advances in Financial Machine Learning* (AFML, 2018) §7, §12.
* Bailey & Lopez de Prado, "The Deflated Sharpe Ratio" (2014), JoPM.
* Bailey, Borwein, Lopez de Prado & Zhu, "The Probability of Backtest
  Overfitting" (2014).

Splits
------
``cpcv_splits`` partitions the timeline into ``n_splits`` contiguous groups,
then iterates over every C(n_splits, n_test_groups) combination. For each
combination the chosen groups form the test set (their indices are
concatenated in order) and the remaining groups form the train set, with an
embargo of ``embargo_pct * n_obs`` purged from the train side around each
contiguous test region.

DSR
---
Given per-split returns and a count of trials performed, ``deflated_sharpe_ratio``
returns the Probabilistic Sharpe Ratio (PSR) at the *deflated* threshold —
i.e. the SR you would expect from the best of ``n_trials`` independent random
strategies under the null of zero true SR.

PBO
---
Given an (n_configs, n_trials) matrix of in-sample and out-of-sample
performance, the *probability of backtest overfitting* is the fraction of
trials where the IS-best configuration ranked in the bottom half OOS.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations

import numpy as np
import pandas as pd
from scipy.stats import norm


@dataclass(frozen=True)
class CPCVConfig:
    n_splits: int = 6
    n_test_groups: int = 2
    embargo_pct: float = 0.01

    def __post_init__(self) -> None:
        if self.n_splits < 2:
            raise ValueError("n_splits must be >= 2")
        if self.n_test_groups < 1 or self.n_test_groups >= self.n_splits:
            raise ValueError(
                "n_test_groups must satisfy 1 <= n_test_groups < n_splits"
            )
        if not 0.0 <= self.embargo_pct < 1.0:
            raise ValueError("embargo_pct must be in [0, 1)")


def cpcv_splits(
    timestamps: pd.DatetimeIndex,
    config: CPCVConfig,
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Yield (train_idx, test_idx) for every C(n_splits, n_test_groups)."""
    if not isinstance(timestamps, pd.DatetimeIndex):
        raise TypeError("timestamps must be a pd.DatetimeIndex")
    if not timestamps.is_monotonic_increasing:
        raise ValueError("timestamps must be monotonic increasing")

    n = len(timestamps)
    if n < config.n_splits:
        raise ValueError(
            f"need at least n_splits={config.n_splits} observations, got {n}"
        )

    boundaries = np.linspace(0, n, config.n_splits + 1, dtype=int)
    groups: list[np.ndarray] = [
        np.arange(boundaries[i], boundaries[i + 1]) for i in range(config.n_splits)
    ]
    embargo = math.ceil(config.embargo_pct * n)

    for combo in combinations(range(config.n_splits), config.n_test_groups):
        test_idx = np.concatenate([groups[g] for g in combo])
        test_idx.sort()

        excluded: set[int] = set(int(i) for i in test_idx.tolist())
        for g in combo:
            test_lo = int(groups[g][0])
            test_hi = int(groups[g][-1])
            for j in range(test_hi + 1, min(test_hi + 1 + embargo, n)):
                excluded.add(j)
            for j in range(max(0, test_lo - embargo), test_lo):
                excluded.add(j)

        train_idx = np.array(
            [i for i in range(n) if i not in excluded], dtype=np.int64
        )

        if len(train_idx) > 0 and len(test_idx) > 0:
            yield train_idx, test_idx


def _sharpe_ratio(returns: pd.Series) -> float:
    if len(returns) < 2:
        return 0.0
    std = float(returns.std(ddof=1))
    if std == 0.0:
        return 0.0
    return float(returns.mean() / std)


def probabilistic_sharpe_ratio(
    sr: float,
    sr_benchmark: float,
    n: int,
    skew: float,
    kurt: float,
) -> float:
    """PSR (Bailey & Lopez de Prado 2012).

    Returns the probability that the true SR exceeds ``sr_benchmark`` given
    the observed SR over ``n`` samples with the supplied skew and excess
    kurtosis.
    """
    if n <= 1:
        return 0.0
    denom = math.sqrt(max(1e-12, 1.0 - skew * sr + (kurt / 4.0) * sr * sr))
    z = (sr - sr_benchmark) * math.sqrt(n - 1) / denom
    return float(norm.cdf(z))


def deflated_sharpe_ratio(
    returns_per_split: Sequence[pd.Series],
    n_trials: int,
) -> float:
    """Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014).

    Pools per-split returns into a single series, computes the expected
    maximum SR under the null of ``n_trials`` independent zero-SR strategies,
    and returns the PSR at that deflated threshold.

    Returns a value in [0, 1] interpretable as the probability that the
    observed SR is not a product of trial selection bias.
    """
    if n_trials < 1:
        raise ValueError("n_trials must be >= 1")
    if len(returns_per_split) == 0:
        raise ValueError("returns_per_split must be non-empty")

    pooled = pd.concat(list(returns_per_split), ignore_index=True).dropna()
    n = len(pooled)
    if n < 4:
        return 0.0

    sr = _sharpe_ratio(pooled)
    skew = float(pooled.skew())
    kurt = float(pooled.kurt())

    sr_per_trial_std = math.sqrt(
        max(0.0, (1.0 - skew * sr + (kurt / 4.0) * sr * sr) / max(1, n - 1))
    )

    if n_trials <= 1:
        e_max = 0.0
    else:
        euler_mascheroni = 0.5772156649015329
        e_max = sr_per_trial_std * (
            (1.0 - euler_mascheroni) * norm.ppf(1.0 - 1.0 / n_trials)
            + euler_mascheroni * norm.ppf(1.0 - 1.0 / (n_trials * math.e))
        )

    return probabilistic_sharpe_ratio(
        sr=sr, sr_benchmark=e_max, n=n, skew=skew, kurt=kurt
    )


def probability_of_backtest_overfitting(
    in_sample_metrics: np.ndarray,
    out_of_sample_metrics: np.ndarray,
) -> float:
    """PBO via the rank-logit method (Bailey et al. 2014).

    Parameters
    ----------
    in_sample_metrics, out_of_sample_metrics
        Arrays of shape (n_configs, n_trials). For each trial column, identify
        the IS-best config and check whether its OOS rank places it at or
        below the median.

    Returns
    -------
    float
        Probability in [0, 1] that the best in-sample configuration ranks in
        the bottom half out-of-sample.
    """
    is_arr = np.asarray(in_sample_metrics, dtype=float)
    oos_arr = np.asarray(out_of_sample_metrics, dtype=float)
    if is_arr.shape != oos_arr.shape:
        raise ValueError("in_sample and out_of_sample must have equal shape")
    if is_arr.ndim != 2:
        raise ValueError("metrics must be 2D (n_configs, n_trials)")
    n_configs, n_trials = is_arr.shape
    if n_configs < 2 or n_trials < 1:
        raise ValueError("need at least 2 configs and 1 trial")

    overfit = 0
    counted = 0
    for t in range(n_trials):
        is_col = is_arr[:, t]
        oos_col = oos_arr[:, t]
        best = int(np.argmax(is_col))
        rank = float(np.sum(oos_col < oos_col[best])) + 0.5 * float(
            np.sum(oos_col == oos_col[best])
        )
        omega = (rank + 1.0) / (n_configs + 1.0)
        if omega <= 0.0 or omega >= 1.0:
            continue
        logit = math.log(omega / (1.0 - omega))
        if logit <= 0.0:
            overfit += 1
        counted += 1

    if counted == 0:
        return 0.0
    return overfit / counted
