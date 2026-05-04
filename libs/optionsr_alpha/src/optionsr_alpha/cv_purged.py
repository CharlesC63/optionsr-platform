"""Purged k-fold cross-validation with embargo (AFML §7.4).

Standard k-fold is unsafe on financial labels because a label whose
horizon ``[t0, t1]`` straddles the train/test boundary leaks future
information into the training set. This module implements:

* **Purging** — drop training samples whose label horizons overlap the
  test fold's date range.
* **Embargo** — additionally drop training samples that begin within an
  embargo window after the test fold to prevent serial-correlation
  leakage in the other direction.

The class follows the scikit-learn cross-validator interface
(``split(X)`` returns ``(train_idx, test_idx)`` integer arrays) so it
can be passed straight to ``cross_val_score`` and friends.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import numpy as np
import pandas as pd

__all__ = ["PurgedKFold", "purge_train_indices"]


def purge_train_indices(
    samples_info_sets: pd.Series,
    test_times: pd.Series,
) -> pd.Index:
    """Return the index of training samples that survive purging.

    AFML §7.4.1 — a training sample is dropped if its horizon
    ``[t0, t1]`` overlaps any test event's horizon.

    Parameters
    ----------
    samples_info_sets
        Series mapping each sample's start (``t0``, the index) to its
        label end (``t1``, the value).
    test_times
        Same shape as ``samples_info_sets`` but covering the test fold.
    """
    train = samples_info_sets.copy()
    for t0, t1 in test_times.items():
        if pd.isna(t1):
            continue
        overlap = train.index.to_series().between(t0, t1) | (
            (train >= t0) & (train.index <= t1)
        )
        train = train.loc[~overlap]
    return train.index


class PurgedKFold:
    """Purged, embargoed k-fold cross-validator.

    Parameters
    ----------
    n_splits
        Number of folds. Must be ≥ 2.
    samples_info_sets
        Series mapping each sample's start (``t0``, the index) to its
        label end (``t1``, the value). Must align with the ``X`` passed
        to :meth:`split`.
    embargo_pct
        Fraction of total samples to embargo *after* each test fold.
        AFML's default is 0.01 (1%).

    The cross-validator is order-preserving: with ``n_splits=k``, fold
    ``i`` is the contiguous slice ``[i * n / k, (i+1) * n / k)``.
    """

    def __init__(
        self,
        n_splits: int,
        samples_info_sets: pd.Series,
        embargo_pct: float = 0.01,
    ) -> None:
        if n_splits < 2:
            raise ValueError(f"n_splits must be ≥ 2, got {n_splits}")
        if embargo_pct < 0.0:
            raise ValueError(f"embargo_pct must be ≥ 0, got {embargo_pct}")
        if not samples_info_sets.index.is_monotonic_increasing:
            raise ValueError("samples_info_sets index must be monotonically increasing")
        self._n_splits = int(n_splits)
        self._info = samples_info_sets
        self._embargo = float(embargo_pct)

    @property
    def n_splits(self) -> int:
        return self._n_splits

    def get_n_splits(self, X: Any = None, y: Any = None, groups: Any = None) -> int:  # noqa: N803
        """sklearn-compatible accessor."""
        return self._n_splits

    def split(
        self,
        X: pd.DataFrame | pd.Series,  # noqa: N803 — sklearn cross-validator convention
        y: Any = None,
        groups: Any = None,
    ) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """Yield ``(train_idx, test_idx)`` pairs of integer indices.

        ``X`` must share the index of ``samples_info_sets``.
        """
        if not X.index.equals(self._info.index):
            raise ValueError("X.index must equal samples_info_sets.index")

        n = len(X)
        embargo_n = round(self._embargo * n)
        fold_bounds = np.linspace(0, n, self._n_splits + 1, dtype=int)

        for k in range(self._n_splits):
            test_start, test_end = fold_bounds[k], fold_bounds[k + 1]
            test_idx = np.arange(test_start, test_end)
            test_times = self._info.iloc[test_idx]

            train_mask = np.ones(n, dtype=bool)
            train_mask[test_idx] = False

            # Purge: drop training samples whose horizon overlaps any
            # test sample's horizon. We linearize this by computing the
            # union [test_t0_min, test_t1_max] when contiguous.
            if not test_times.empty:
                t0_test_min = test_times.index.min()
                t1_test_max = test_times.dropna().max()
                if pd.notna(t1_test_max):
                    train_t0 = self._info.index.to_series()
                    train_t1 = self._info
                    overlap = (train_t1 >= t0_test_min) & (train_t0 <= t1_test_max)
                    train_mask &= ~overlap.to_numpy()

            # Embargo: zero-out a window of `embargo_n` samples after the test fold.
            if embargo_n > 0 and test_end < n:
                embargo_stop = min(test_end + embargo_n, n)
                train_mask[test_end:embargo_stop] = False

            train_idx = np.flatnonzero(train_mask)
            yield train_idx, test_idx
