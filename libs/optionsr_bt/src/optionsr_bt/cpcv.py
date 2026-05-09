"""Combinatorial Purged Cross-Validation (CPCV).

Implements CPCV per Marcos López de Prado, *Advances in Financial Machine
Learning* (2018), Chapter 12 (§12.5), with embargo and purge logic from
Chapter 7 (§7.4).

Math summary
------------
- Partition the time-ordered observation set into ``N = n_groups`` equal
  contiguous groups :math:`G_1, \\dots, G_N`.
- For every combination of ``k = n_test_groups`` test groups out of the
  ``N`` groups (``C(N, k)`` such combinations), train on the remaining
  ``N - k`` groups and evaluate on the held-out groups.
- Each observation is held out (OOS-tested) in exactly
  :math:`\\binom{N-1}{k-1}` combinations, which equals the number of
  reconstructable backtest paths (López de Prado, eq. 12.4).
- For ``N = 6, k = 2``: ``C(6, 2) = 15`` splits and
  :math:`\\binom{5}{1} = 5` paths.

Embargo (López de Prado §7.4.1, eq. 7.5)
   Drop ``e = floor(embargo_pct * T)`` training observations adjacent to
   each test-group boundary on each side.

Purge (López de Prado §7.4)
   For each training observation ``i`` with label horizon ``h_i`` (the
   timestamp at which the label is fully realized), drop ``i`` if
   :math:`[t_i, h_i]` overlaps any test observation's
   :math:`[t_j, h_j]` window. We use the standard sufficient condition
   ``h_i >= t_j_min`` AND ``t_i <= h_j_max`` against the test set's time
   span.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from math import comb, floor
from typing import Callable, Optional

import numpy as np
import pandas as pd
import structlog

logger = structlog.get_logger(__name__)

__all__ = [
    "CPCVConfig",
    "CPCVSplit",
    "CPCVResult",
    "generate_splits",
    "run_cpcv",
]


# ---------------------------------------------------------------------------
# Config / result dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CPCVConfig:
    """Configuration for combinatorial purged cross-validation.

    Attributes
    ----------
    n_groups:
        Number of contiguous time-ordered groups (``N``). Default 6.
    n_test_groups:
        Number of groups held out for testing in each combination (``k``).
        Default 2.
    embargo_pct:
        Fraction of total observations ``T`` to drop on each side of every
        test-group boundary in the training set. Default 0.01 (1%).
    """

    n_groups: int = 6
    n_test_groups: int = 2
    embargo_pct: float = 0.01


@dataclass(frozen=True)
class CPCVSplit:
    """One ``(train_idx, test_idx)`` pair with metadata.

    Attributes
    ----------
    combination_id:
        Index of this combination in ``range(C(N, k))``.
    train_idx:
        Integer positions of training observations after embargo + purge.
    test_idx:
        Integer positions of test observations.
    test_group_ids:
        Tuple of ``k`` group ids (in ``range(N)``) that form the test set
        for this combination.
    """

    combination_id: int
    train_idx: np.ndarray
    test_idx: np.ndarray
    test_group_ids: tuple[int, ...]


@dataclass(frozen=True)
class CPCVResult:
    """Aggregate output of :func:`generate_splits`.

    Attributes
    ----------
    splits:
        Tuple of ``C(N, k)`` :class:`CPCVSplit` objects.
    n_paths:
        Number of reconstructable backtest paths,
        :math:`\\binom{N-1}{k-1}` (López de Prado eq. 12.4).
    config:
        The :class:`CPCVConfig` used to generate these splits.
    """

    splits: tuple[CPCVSplit, ...]
    n_paths: int
    config: CPCVConfig


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _make_groups(t: int, n_groups: int) -> list[np.ndarray]:
    """Partition ``range(t)`` into ``n_groups`` (almost) equal contiguous slices.

    Uses ``np.array_split`` semantics: if ``t`` is not divisible by
    ``n_groups`` the first ``t % n_groups`` groups receive one extra element.
    """
    if n_groups <= 0:
        raise ValueError("n_groups must be >= 1")
    if t < n_groups:
        raise ValueError(f"need at least n_groups={n_groups} observations, got T={t}")
    return [np.asarray(g, dtype=np.int64) for g in np.array_split(np.arange(t), n_groups)]


def _apply_embargo(
    train_mask: np.ndarray,
    test_idx: np.ndarray,
    embargo: int,
    t: int,
) -> np.ndarray:
    """Mark training positions within ``embargo`` of any test position as excluded.

    López de Prado §7.4.1: an embargo on either side of every test
    block. We compute contiguous test runs (since groups are contiguous,
    there can be at most ``n_test_groups`` runs) and drop ``embargo``
    training positions on each side of each run.
    """
    if embargo <= 0 or test_idx.size == 0:
        return train_mask

    # Find contiguous test runs.
    sorted_test = np.sort(test_idx)
    breaks = np.where(np.diff(sorted_test) > 1)[0]
    starts = np.concatenate(([sorted_test[0]], sorted_test[breaks + 1]))
    ends = np.concatenate((sorted_test[breaks], [sorted_test[-1]]))

    new_mask = train_mask.copy()
    for s, e in zip(starts, ends):
        lo = max(0, int(s) - embargo)
        hi = min(t, int(e) + embargo + 1)  # exclusive
        new_mask[lo:hi] = False
    return new_mask


def _apply_purge(
    train_mask: np.ndarray,
    test_idx: np.ndarray,
    times: np.ndarray,
    horizons: np.ndarray,
) -> np.ndarray:
    """Purge training observations whose label horizon overlaps the test window.

    López de Prado §7.4 (eq. 7.4): observation ``i`` overlaps observation
    ``j`` iff ``t_i <= h_j`` AND ``h_i >= t_j``. We purge any training
    ``i`` that overlaps **any** test ``j``. Implemented in vectorised
    form using the test set's running min start and max horizon: a
    training obs is safe iff ``h_i < min(t_test)`` OR ``t_i > max(h_test)``,
    otherwise it is purged.
    """
    if test_idx.size == 0:
        return train_mask

    test_starts = times[test_idx]
    test_horizons = horizons[test_idx]
    t_min = test_starts.min()
    h_max = test_horizons.max()

    # A training obs i is non-overlapping iff h_i < t_min OR t_i > h_max.
    # Otherwise potentially overlapping → purge.
    non_overlap = (horizons < t_min) | (times > h_max)
    new_mask = train_mask & non_overlap

    # Restore: training indices that are non-overlap with the *aggregate*
    # test span are safe. The aggregate span check above is conservative
    # only when test set is contiguous; for combinatorial CPCV the test
    # set may be split into multiple blocks. To match López de Prado
    # exactly when test blocks are non-contiguous, we additionally check
    # against each block separately and *union* the safe sets.
    sorted_test = np.sort(test_idx)
    breaks = np.where(np.diff(sorted_test) > 1)[0]
    starts = np.concatenate(([sorted_test[0]], sorted_test[breaks + 1]))
    ends = np.concatenate((sorted_test[breaks], [sorted_test[-1]]))

    if len(starts) > 1:
        # Per-block: a training obs is purged iff it overlaps any block.
        purge = np.zeros(len(times), dtype=bool)
        for s, e in zip(starts, ends):
            block_t_min = times[int(s)]
            block_h_max = horizons[int(s) : int(e) + 1].max()
            overlap = ~((horizons < block_t_min) | (times > block_h_max))
            purge |= overlap
        new_mask = train_mask & ~purge

    return new_mask


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def generate_splits(
    times: pd.DatetimeIndex,
    label_horizons: Optional[pd.Series] = None,
    config: CPCVConfig = CPCVConfig(),
) -> CPCVResult:
    """Generate CPCV ``(train_idx, test_idx)`` splits with embargo and purge.

    Parameters
    ----------
    times:
        Sorted ascending :class:`pd.DatetimeIndex` of observation timestamps.
    label_horizons:
        Optional :class:`pd.Series` aligned with ``times`` whose value at
        position ``i`` is the timestamp by which observation ``i``'s label
        is fully realized. If ``None``, embargo is applied but purge is
        skipped.
    config:
        :class:`CPCVConfig`. Defaults to ``n_groups=6, n_test_groups=2,
        embargo_pct=0.01``.

    Returns
    -------
    CPCVResult
        Holds ``C(N, k)`` splits, the number of backtest paths
        :math:`\\binom{N-1}{k-1}`, and the config.

    Notes
    -----
    Reference: López de Prado, *Advances in Financial Machine Learning*
    (2018), §12.5 (CPCV) and §7.4 (purge & embargo).
    """
    if not isinstance(times, pd.DatetimeIndex):
        raise TypeError("times must be a pd.DatetimeIndex")
    t = len(times)
    if t == 0:
        raise ValueError("times must be non-empty")
    if not times.is_monotonic_increasing:
        raise ValueError("times must be sorted ascending")

    n = config.n_groups
    k = config.n_test_groups
    if not (1 <= k < n):
        raise ValueError(f"require 1 <= n_test_groups < n_groups; got k={k}, N={n}")
    if not (0.0 <= config.embargo_pct < 1.0):
        raise ValueError(f"embargo_pct must be in [0, 1); got {config.embargo_pct}")

    embargo = int(floor(config.embargo_pct * t))

    times_arr = times.asi8  # int64 ns
    if label_horizons is not None:
        if len(label_horizons) != t:
            raise ValueError("label_horizons must have same length as times")
        horizons_arr = pd.DatetimeIndex(label_horizons.values).asi8
    else:
        horizons_arr = None

    groups = _make_groups(t, n)

    splits: list[CPCVSplit] = []
    n_paths = comb(n - 1, k - 1)
    n_combos = comb(n, k)

    logger.info(
        "cpcv.generate_splits.start",
        T=t,
        n_groups=n,
        n_test_groups=k,
        n_combinations=n_combos,
        n_paths=n_paths,
        embargo_pct=config.embargo_pct,
        embargo_obs=embargo,
        purge_enabled=label_horizons is not None,
    )

    for combo_id, test_groups in enumerate(combinations(range(n), k)):
        test_idx = np.concatenate([groups[g] for g in test_groups])
        test_idx.sort()

        train_mask = np.ones(t, dtype=bool)
        train_mask[test_idx] = False

        # Embargo: López de Prado §7.4.1
        train_mask = _apply_embargo(train_mask, test_idx, embargo, t)

        # Purge: López de Prado §7.4
        if horizons_arr is not None:
            train_mask = _apply_purge(train_mask, test_idx, times_arr, horizons_arr)

        train_idx = np.where(train_mask)[0].astype(np.int64)

        splits.append(
            CPCVSplit(
                combination_id=combo_id,
                train_idx=train_idx,
                test_idx=test_idx.astype(np.int64),
                test_group_ids=tuple(test_groups),
            )
        )

    logger.info("cpcv.generate_splits.done", n_splits=len(splits))

    return CPCVResult(
        splits=tuple(splits),
        n_paths=n_paths,
        config=config,
    )


def run_cpcv(
    times: pd.DatetimeIndex,
    fit_predict_fn: Callable[[np.ndarray, np.ndarray], pd.Series],
    label_horizons: Optional[pd.Series] = None,
    config: CPCVConfig = CPCVConfig(),
) -> dict:
    """Execute CPCV: fit on each split's ``train_idx`` and predict on ``test_idx``.

    For each of the ``C(N, k)`` splits, ``fit_predict_fn(train_idx,
    test_idx)`` is invoked and is expected to return a :class:`pd.Series`
    of OOS predictions (or returns) of length ``len(test_idx)``, indexed
    by ``test_idx`` (integer positions).

    The function then assembles ``C(N-1, k-1)`` distinct backtest paths
    (López de Prado §12.5): each observation has been OOS-predicted
    exactly that many times, once per "path slot".

    Parameters
    ----------
    times:
        See :func:`generate_splits`.
    fit_predict_fn:
        Callable ``(train_idx, test_idx) -> pd.Series`` indexed by
        ``test_idx`` (int positions).
    label_horizons:
        See :func:`generate_splits`.
    config:
        See :func:`generate_splits`.

    Returns
    -------
    dict
        Keys:

        - ``'paths'``: list of ``n_paths`` :class:`pd.Series` (each indexed
          by all observation positions) — one full reconstructed backtest
          path per slot.
        - ``'splits'``: the underlying :class:`CPCVResult`.
        - ``'oos_predictions'``: :class:`pd.DataFrame` of shape
          ``(T, C(N, k))`` whose column ``c`` is the prediction series
          from combination ``c`` (NaN where the obs was in train).
    """
    result = generate_splits(times, label_horizons, config)
    t = len(times)
    n_combos = len(result.splits)

    oos = pd.DataFrame(
        np.nan,
        index=np.arange(t),
        columns=[f"combo_{s.combination_id}" for s in result.splits],
        dtype=float,
    )

    # path_assignment[group_id] -> list of length n_paths giving which
    # combination occupies that path slot for this group.
    n = config.n_groups
    k = config.n_test_groups

    # For each group g, collect the combinations in which g is a test group.
    # There are exactly C(N-1, k-1) such combinations → these are the path
    # slots for group g.
    group_to_combos: dict[int, list[int]] = {g: [] for g in range(n)}
    for s in result.splits:
        for g in s.test_group_ids:
            group_to_combos[g].append(s.combination_id)

    # Sanity: each group should appear in exactly C(N-1, k-1) combos.
    expected = result.n_paths
    for g, cs in group_to_combos.items():
        if len(cs) != expected:
            raise RuntimeError(
                f"group {g} appears in {len(cs)} combos, expected {expected}"
            )
        cs.sort()  # deterministic path ordering

    logger.info(
        "cpcv.run_cpcv.start",
        n_splits=n_combos,
        n_paths=result.n_paths,
        T=t,
    )

    for split in result.splits:
        preds = fit_predict_fn(split.train_idx, split.test_idx)
        if not isinstance(preds, pd.Series):
            raise TypeError(
                f"fit_predict_fn must return pd.Series, got {type(preds).__name__}"
            )
        if len(preds) != len(split.test_idx):
            raise ValueError(
                f"fit_predict_fn returned {len(preds)} predictions; "
                f"expected {len(split.test_idx)}"
            )
        col = f"combo_{split.combination_id}"
        # Align by integer position.
        oos.loc[preds.index, col] = preds.values

    # Reconstruct paths. For path slot p ∈ [0, n_paths):
    #   for each group g, take predictions from combination
    #   group_to_combos[g][p] for the observations in group g.
    groups = _make_groups(t, n)
    paths: list[pd.Series] = []
    for p in range(result.n_paths):
        path_vals = np.full(t, np.nan)
        for g, idxs in enumerate(groups):
            combo_id = group_to_combos[g][p]
            col = f"combo_{combo_id}"
            path_vals[idxs] = oos[col].values[idxs]
        paths.append(pd.Series(path_vals, index=times, name=f"path_{p}"))

    logger.info("cpcv.run_cpcv.done", n_paths=len(paths))

    return {
        "paths": paths,
        "splits": result,
        "oos_predictions": oos,
    }
