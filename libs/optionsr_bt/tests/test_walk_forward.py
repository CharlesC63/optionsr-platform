"""Tests for purged walk-forward CV."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from optionsr_bt.walk_forward import WalkForwardConfig, walk_forward_splits


def _ts(n: int, freq: str = "D") -> pd.DatetimeIndex:
    return pd.date_range("2024-01-01", periods=n, freq=freq)


class TestWalkForwardConfig:
    def test_validates_train_window(self) -> None:
        with pytest.raises(ValueError, match="train_window_days"):
            WalkForwardConfig(train_window_days=0, test_window_days=5)

    def test_validates_test_window(self) -> None:
        with pytest.raises(ValueError, match="test_window_days"):
            WalkForwardConfig(train_window_days=10, test_window_days=-1)

    def test_validates_embargo(self) -> None:
        with pytest.raises(ValueError, match="embargo_days"):
            WalkForwardConfig(
                train_window_days=10, test_window_days=5, embargo_days=-1
            )

    def test_validates_mode(self) -> None:
        with pytest.raises(ValueError, match="mode"):
            WalkForwardConfig(
                train_window_days=10, test_window_days=5, mode="bogus"
            )

    def test_anchored_default(self) -> None:
        c = WalkForwardConfig(train_window_days=10, test_window_days=5)
        assert c.mode == "anchored"


class TestSplits:
    def test_anchored_grows_train_window(self) -> None:
        ts = _ts(60)
        cfg = WalkForwardConfig(
            train_window_days=10, test_window_days=5, mode="anchored"
        )
        splits = list(walk_forward_splits(ts, cfg))
        assert len(splits) >= 2

        train_sizes = [len(tr) for tr, _ in splits]
        assert all(
            train_sizes[i] >= train_sizes[i - 1] for i in range(1, len(train_sizes))
        )

    def test_rolling_keeps_train_size_bounded(self) -> None:
        ts = _ts(60)
        cfg = WalkForwardConfig(
            train_window_days=10, test_window_days=5, mode="rolling"
        )
        splits = list(walk_forward_splits(ts, cfg))
        train_sizes = [len(tr) for tr, _ in splits]
        assert max(train_sizes) <= 10

    def test_no_overlap_between_train_and_test(self) -> None:
        ts = _ts(40)
        cfg = WalkForwardConfig(train_window_days=10, test_window_days=5)
        for train_idx, test_idx in walk_forward_splits(ts, cfg):
            assert len(np.intersect1d(train_idx, test_idx)) == 0

    def test_embargo_skips_observations(self) -> None:
        ts = _ts(60)
        cfg_no_embargo = WalkForwardConfig(
            train_window_days=10, test_window_days=5, embargo_days=0
        )
        cfg_embargo = WalkForwardConfig(
            train_window_days=10, test_window_days=5, embargo_days=3
        )
        no_emb = list(walk_forward_splits(ts, cfg_no_embargo))
        emb = list(walk_forward_splits(ts, cfg_embargo))
        # Embargo eats time, so we expect equal-or-fewer splits.
        assert len(emb) <= len(no_emb)

    def test_embargo_creates_gap_between_consecutive_splits(self) -> None:
        ts = _ts(80)
        cfg = WalkForwardConfig(
            train_window_days=10,
            test_window_days=5,
            embargo_days=3,
            mode="anchored",
        )
        splits = list(walk_forward_splits(ts, cfg))
        for i in range(1, len(splits)):
            prev_test_end = ts[splits[i - 1][1][-1]]
            cur_train_end_ts = ts[splits[i][0][-1]]
            cur_test_start = ts[splits[i][1][0]]
            gap = (cur_test_start - prev_test_end).days
            assert gap >= 3, f"split {i}: gap={gap} (train_end={cur_train_end_ts})"

    def test_test_indices_are_strictly_increasing(self) -> None:
        ts = _ts(50)
        cfg = WalkForwardConfig(train_window_days=10, test_window_days=5)
        splits = list(walk_forward_splits(ts, cfg))
        prev_max: int | None = None
        for _, test_idx in splits:
            assert (test_idx[1:] > test_idx[:-1]).all()
            if prev_max is not None:
                assert test_idx[0] > prev_max
            prev_max = int(test_idx[-1])

    def test_empty_index_yields_no_splits(self) -> None:
        ts = pd.DatetimeIndex([])
        cfg = WalkForwardConfig(train_window_days=10, test_window_days=5)
        assert list(walk_forward_splits(ts, cfg)) == []

    def test_short_index_yields_no_splits(self) -> None:
        ts = _ts(5)
        cfg = WalkForwardConfig(train_window_days=10, test_window_days=5)
        assert list(walk_forward_splits(ts, cfg)) == []

    def test_rejects_non_datetime_index(self) -> None:
        cfg = WalkForwardConfig(train_window_days=10, test_window_days=5)
        with pytest.raises(TypeError):
            list(walk_forward_splits(pd.Index([1, 2, 3]), cfg))  # type: ignore[arg-type]

    def test_rejects_non_monotonic_index(self) -> None:
        ts = pd.DatetimeIndex(
            ["2024-01-03", "2024-01-01", "2024-01-02"]
        )
        cfg = WalkForwardConfig(train_window_days=1, test_window_days=1)
        with pytest.raises(ValueError, match="monotonic"):
            list(walk_forward_splits(ts, cfg))

    def test_indices_are_in_bounds(self) -> None:
        ts = _ts(40)
        cfg = WalkForwardConfig(train_window_days=10, test_window_days=5)
        for tr, te in walk_forward_splits(ts, cfg):
            assert tr.min() >= 0 and tr.max() < len(ts)
            assert te.min() >= 0 and te.max() < len(ts)
