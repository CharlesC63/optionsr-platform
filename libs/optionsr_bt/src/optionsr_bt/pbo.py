"""Probability of Backtest Overfitting (PBO) via CSCV.

Reference:
    Bailey, D.H., Borwein, J.M., López de Prado, M., Zhu, Q.J. (2017).
    "The Probability of Backtest Overfitting." Journal of Computational
    Finance, 20(4), 39-69.

The Combinatorially Symmetric Cross-Validation (CSCV) procedure splits the
strategy returns matrix into ``S`` contiguous, equal-length partitions, then
for every C(S, S/2) split into in-sample (IS) and out-of-sample (OOS) halves
selects the IS-best strategy and observes its OOS rank. PBO is the fraction
of splits in which the IS winner under-performs the median OOS — equivalent
to a negative logit of the OOS rank percentile.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
import structlog
from scipy.stats import rankdata

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class PBOConfig:
    """Configuration for :func:`compute_pbo`.

    Attributes:
        n_partitions: Number of contiguous CSCV partitions ``S``. Must be even
            and must divide the number of return observations ``T``.
    """

    n_partitions: int = 16


@dataclass(frozen=True)
class PBOResult:
    """Container for the output of :func:`compute_pbo`.

    Attributes:
        pbo: Probability of Backtest Overfitting in ``[0, 1]``.
        n_combinations: Number of CSCV IS/OOS splits considered (= C(S, S/2)).
        median_logit: Median of the per-split logit ``λ = log(ω/(1-ω))``.
        n_strategies: Number of candidate strategies (columns).
        passed: ``True`` iff ``pbo < 0.5``.
        rank_distribution: ``np.ndarray`` of OOS ranks (1..N) of the IS
            winner, one entry per CSCV split.
    """

    pbo: float
    n_combinations: int
    median_logit: float
    n_strategies: int
    passed: bool
    rank_distribution: np.ndarray


def _sharpe_per_strategy(rows: np.ndarray) -> np.ndarray:
    """Compute per-column Sharpe (mean/std with ddof=1) for a slice of rows.

    Args:
        rows: 2-D array of shape ``(t, n_strategies)``.

    Returns:
        np.ndarray: 1-D array of length ``n_strategies``. Columns with zero
        or non-finite std produce ``0.0`` to keep arg-max well defined.
    """
    if rows.shape[0] < 2:
        return np.zeros(rows.shape[1], dtype=float)
    mean = np.nanmean(rows, axis=0)
    std = np.nanstd(rows, axis=0, ddof=1)
    out = np.zeros_like(mean, dtype=float)
    safe = np.isfinite(std) & (std > 0.0)
    out[safe] = mean[safe] / std[safe]
    return out


def compute_pbo(
    strategy_returns: pd.DataFrame,
    config: PBOConfig = PBOConfig(),
) -> PBOResult:
    """Compute the Probability of Backtest Overfitting via CSCV.

    Args:
        strategy_returns: A ``T × N`` DataFrame of periodic returns, one
            column per candidate strategy.
        config: CSCV configuration (number of partitions ``S``).

    Returns:
        PBOResult: PBO, the median logit, the rank distribution of IS
        winners across splits, and the pass/fail verdict.

    Raises:
        ValueError: If ``S`` is odd, or if ``S`` does not divide ``T``.
    """
    S = int(config.n_partitions)
    if S % 2 != 0:
        raise ValueError(f'n_partitions must be even, got {S}')

    df = pd.DataFrame(strategy_returns).copy()
    T, N = df.shape
    if T == 0 or N == 0:
        raise ValueError('strategy_returns must be a non-empty DataFrame')
    if T % S != 0:
        raise ValueError(
            f'n_observations T={T} must be divisible by n_partitions S={S}'
        )

    rows = df.to_numpy(dtype=float)
    chunk = T // S
    partitions = [rows[i * chunk : (i + 1) * chunk] for i in range(S)]

    half = S // 2
    logits: list[float] = []
    ranks: list[int] = []

    for is_idx in itertools.combinations(range(S), half):
        is_set = set(is_idx)
        oos_idx = [i for i in range(S) if i not in is_set]

        is_rows = np.concatenate([partitions[i] for i in is_idx], axis=0)
        oos_rows = np.concatenate([partitions[i] for i in oos_idx], axis=0)

        is_sharpes = _sharpe_per_strategy(is_rows)
        oos_sharpes = _sharpe_per_strategy(oos_rows)

        winner = int(np.argmax(is_sharpes))
        oos_ranks = rankdata(oos_sharpes, method='average')  # 1..N, best=N
        winner_rank = float(oos_ranks[winner])
        ranks.append(int(round(winner_rank)))

        omega = winner_rank / (N + 1.0)
        # Clip purely defensively; with method='average' and N≥2 we have
        # 1/(N+1) ≤ omega ≤ N/(N+1), so omega ∈ (0, 1) by construction.
        omega = min(max(omega, 1e-12), 1.0 - 1e-12)
        lam = math.log(omega / (1.0 - omega))
        logits.append(lam)

    logit_arr = np.asarray(logits, dtype=float)
    pbo = float(np.mean(logit_arr < 0.0)) if logit_arr.size else float('nan')
    median_logit = float(np.median(logit_arr)) if logit_arr.size else float('nan')

    logger.info(
        'pbo_computed',
        pbo=pbo,
        n_combinations=int(logit_arr.size),
        median_logit=median_logit,
        n_strategies=N,
        n_partitions=S,
    )

    return PBOResult(
        pbo=pbo,
        n_combinations=int(logit_arr.size),
        median_logit=median_logit,
        n_strategies=int(N),
        passed=bool(pbo < 0.5) if np.isfinite(pbo) else False,
        rank_distribution=np.asarray(ranks, dtype=int),
    )
