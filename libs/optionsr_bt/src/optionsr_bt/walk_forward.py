"""Purged walk-forward cross-validation (Lopez de Prado, AFML §7).

Generates train/test index splits over a `pd.DatetimeIndex` with two modes:

* ``anchored``: training window grows from the first timestamp.
* ``rolling``: training window slides; oldest observations drop off the back.

An *embargo* of ``embargo_days`` is enforced after every test window: training
windows in any subsequent split skip the embargo region. This prevents leakage
when labels span multiple bars.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class WalkForwardConfig:
    train_window_days: int
    test_window_days: int
    embargo_days: int = 0
    mode: str = "anchored"

    def __post_init__(self) -> None:
        if self.train_window_days <= 0:
            raise ValueError("train_window_days must be positive")
        if self.test_window_days <= 0:
            raise ValueError("test_window_days must be positive")
        if self.embargo_days < 0:
            raise ValueError("embargo_days must be non-negative")
        if self.mode not in {"anchored", "rolling"}:
            raise ValueError(
                f"mode must be 'anchored' or 'rolling', got {self.mode!r}"
            )


def walk_forward_splits(
    timestamps: pd.DatetimeIndex,
    config: WalkForwardConfig,
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Yield (train_idx, test_idx) positional integer arrays.

    Training and testing windows do not overlap. After every test window an
    embargo of ``embargo_days`` is skipped before the next training window
    starts.
    """
    if not isinstance(timestamps, pd.DatetimeIndex):
        raise TypeError("timestamps must be a pd.DatetimeIndex")
    if not timestamps.is_monotonic_increasing:
        raise ValueError("timestamps must be monotonic increasing")

    n = len(timestamps)
    if n == 0:
        return

    train_delta = pd.Timedelta(days=config.train_window_days)
    test_delta = pd.Timedelta(days=config.test_window_days)
    embargo_delta = pd.Timedelta(days=config.embargo_days)

    series_start = timestamps[0]
    train_end = series_start + train_delta

    while True:
        test_start = train_end
        test_end = test_start + test_delta
        if test_start > timestamps[-1]:
            break

        train_start = (
            series_start if config.mode == "anchored" else train_end - train_delta
        )

        train_mask = (timestamps >= train_start) & (timestamps < train_end)
        test_mask = (timestamps >= test_start) & (timestamps < test_end)

        train_idx = np.where(train_mask)[0]
        test_idx = np.where(test_mask)[0]

        if len(train_idx) > 0 and len(test_idx) > 0:
            yield train_idx, test_idx

        train_end = test_end + embargo_delta
