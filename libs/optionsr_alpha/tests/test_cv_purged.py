"""Tests for purged k-fold CV with embargo."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from optionsr_alpha.cv_purged import PurgedKFold, purge_train_indices


def _make_info_sets(n: int = 100, horizon: int = 5) -> tuple[pd.DataFrame, pd.Series]:
    idx = pd.date_range("2024-01-01", periods=n, freq="D")
    rng = np.random.default_rng(0)
    X = pd.DataFrame({"x": rng.normal(size=n)}, index=idx)
    t1 = pd.Series(idx, index=idx).shift(-horizon)
    return X, t1


class TestPurgedKFold:
    def test_n_splits_property(self) -> None:
        X, t1 = _make_info_sets()
        cv = PurgedKFold(n_splits=5, samples_info_sets=t1)
        assert cv.n_splits == 5
        assert cv.get_n_splits() == 5
        assert cv.get_n_splits(X) == 5

    def test_split_yields_expected_count(self) -> None:
        X, t1 = _make_info_sets()
        cv = PurgedKFold(n_splits=5, samples_info_sets=t1, embargo_pct=0.0)
        splits = list(cv.split(X))
        assert len(splits) == 5

    def test_test_folds_are_disjoint_and_cover_all(self) -> None:
        X, t1 = _make_info_sets()
        cv = PurgedKFold(n_splits=4, samples_info_sets=t1, embargo_pct=0.0)
        union: set[int] = set()
        for _, test in cv.split(X):
            assert union.isdisjoint(test.tolist())
            union.update(test.tolist())
        assert union == set(range(len(X)))

    def test_purges_overlapping_train_samples(self) -> None:
        X, t1 = _make_info_sets(n=50, horizon=5)
        cv = PurgedKFold(n_splits=5, samples_info_sets=t1, embargo_pct=0.0)
        for train, test in cv.split(X):
            test_t0 = t1.iloc[test].index.min()
            test_t1 = t1.iloc[test].dropna().max()
            for tr in train:
                t1_train = t1.iloc[tr]
                t0_train = t1.index[tr]
                if pd.notna(t1_train):
                    assert not (t1_train >= test_t0 and t0_train <= test_t1)

    def test_embargo_drops_after_test(self) -> None:
        X, t1 = _make_info_sets(n=100, horizon=2)
        cv = PurgedKFold(n_splits=5, samples_info_sets=t1, embargo_pct=0.05)
        # Each fold has 20 samples; embargo = round(0.05 * 100) = 5
        for k, (train, test) in enumerate(cv.split(X)):
            test_end = test[-1] + 1
            if test_end < len(X) and k < 4:
                embargo_range = set(range(test_end, min(test_end + 5, len(X))))
                assert embargo_range.isdisjoint(set(train.tolist()))

    def test_rejects_few_splits(self) -> None:
        _, t1 = _make_info_sets()
        with pytest.raises(ValueError, match="≥ 2"):
            PurgedKFold(n_splits=1, samples_info_sets=t1)

    def test_rejects_negative_embargo(self) -> None:
        _, t1 = _make_info_sets()
        with pytest.raises(ValueError, match="≥ 0"):
            PurgedKFold(n_splits=5, samples_info_sets=t1, embargo_pct=-0.1)

    def test_rejects_unsorted_index(self) -> None:
        idx = pd.DatetimeIndex(["2024-01-03", "2024-01-01", "2024-01-02"])
        t1 = pd.Series(idx, index=idx)
        with pytest.raises(ValueError, match="monotonically increasing"):
            PurgedKFold(n_splits=3, samples_info_sets=t1)

    def test_split_rejects_misaligned_X(self) -> None:
        X, t1 = _make_info_sets()
        cv = PurgedKFold(n_splits=5, samples_info_sets=t1)
        bad = X.iloc[1:]
        with pytest.raises(ValueError, match=r"samples_info_sets\.index"):
            list(cv.split(bad))


class TestPurgeFunction:
    def test_purge_drops_overlap(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        info = pd.Series(idx, index=idx).shift(-2)
        # Test fold spans idx[4..6]; train sample at idx[3] has t1=idx[5] → overlap
        test_times = info.iloc[4:7]
        kept = purge_train_indices(info.iloc[:4], test_times)
        # idx[3]'s horizon is [idx[3], idx[5]] which overlaps test fold idx[4..6]
        assert idx[3] not in kept
        # idx[0]'s horizon is [idx[0], idx[2]] — fully before test, kept
        assert idx[0] in kept

    def test_purge_skips_nat(self) -> None:
        idx = pd.date_range("2024-01-01", periods=5, freq="D")
        info = pd.Series([pd.NaT, idx[3], pd.NaT], index=idx[:3])
        # NaT entries in test_times are skipped; nothing overlaps.
        result = purge_train_indices(info, pd.Series([pd.NaT], index=[idx[4]]))
        assert len(result) == 3
