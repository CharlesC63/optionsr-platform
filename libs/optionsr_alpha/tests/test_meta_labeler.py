"""Tests for the meta-labeler."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest
from optionsr_alpha import meta_labeler as ml
from optionsr_alpha.meta_labeler import MetaLabeler, build_meta_labels
from sklearn.linear_model import LogisticRegression


def _make_features(n: int = 200, seed: int = 0) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2024-01-01", periods=n, freq="D")
    feature = rng.normal(0, 1, n)
    # Primary fires +1 when feature > 0, -1 when feature < -0.5, else 0
    primary = pd.Series(
        np.where(feature > 0, 1, np.where(feature < -0.5, -1, 0)),
        index=idx,
        dtype=int,
    )
    # Realized bin agrees with primary half the time
    bins = pd.Series(
        np.where(rng.random(n) > 0.4, primary, -primary),
        index=idx,
        dtype=int,
    )
    features = pd.DataFrame({"x": feature, "x2": feature**2}, index=idx)
    return features, primary, bins


class TestBuildMetaLabels:
    def test_drops_zero_primary(self) -> None:
        idx = pd.date_range("2024-01-01", periods=4, freq="D")
        primary = pd.Series([0, 1, -1, 0], index=idx)
        bins = pd.Series([0, 1, -1, 1], index=idx)
        out = build_meta_labels(primary, bins)
        assert len(out) == 2
        assert (out == 1).all()

    def test_disagree_returns_zero(self) -> None:
        idx = pd.date_range("2024-01-01", periods=2, freq="D")
        primary = pd.Series([1, -1], index=idx)
        bins = pd.Series([-1, 1], index=idx)
        out = build_meta_labels(primary, bins)
        assert (out == 0).all()

    def test_aligns_indices(self) -> None:
        idx_a = pd.date_range("2024-01-01", periods=3, freq="D")
        idx_b = pd.date_range("2024-01-02", periods=3, freq="D")
        primary = pd.Series([1, 1, 1], index=idx_a)
        bins = pd.Series([1, 1, 1], index=idx_b)
        out = build_meta_labels(primary, bins)
        assert len(out) == 2

    def test_zero_bin_returns_zero(self) -> None:
        idx = pd.date_range("2024-01-01", periods=2, freq="D")
        primary = pd.Series([1, 1], index=idx)
        bins = pd.Series([0, 1], index=idx)
        out = build_meta_labels(primary, bins)
        assert out.iloc[0] == 0
        assert out.iloc[1] == 1


class TestMetaLabeler:
    def test_fit_and_predict_round_trip(self) -> None:
        features, primary, bins = _make_features(seed=1)
        meta = MetaLabeler(LogisticRegression(max_iter=200), threshold=0.5)
        meta.fit(features, primary, bins)
        assert meta.is_fitted

        preds = meta.predict(features, primary)
        # Predictions only nonzero where primary fired
        non_fire = primary == 0
        assert (preds[non_fire] == 0).all()
        # Where primary fired, prediction is either 0 or matches primary side
        fired = primary != 0
        for ts in primary[fired].index:
            assert preds.loc[ts] in (0, int(primary.loc[ts]))

    def test_predict_proba_take_alignment(self) -> None:
        features, primary, bins = _make_features(seed=2)
        meta = MetaLabeler(LogisticRegression(max_iter=200))
        meta.fit(features, primary, bins)
        proba = meta.predict_proba_take(features, primary)
        fired_idx = primary[primary != 0].index
        assert proba.index.equals(fired_idx)
        assert proba.between(0.0, 1.0).all()

    def test_threshold_zero_takes_all(self) -> None:
        features, primary, bins = _make_features(seed=3)
        meta = MetaLabeler(LogisticRegression(max_iter=200), threshold=0.0)
        meta.fit(features, primary, bins)
        preds = meta.predict(features, primary)
        # Every fired primary should be taken
        fired = primary != 0
        assert (preds[fired] != 0).all()

    def test_threshold_one_takes_none(self) -> None:
        features, primary, bins = _make_features(seed=4)
        meta = MetaLabeler(LogisticRegression(max_iter=200), threshold=1.0)
        meta.fit(features, primary, bins)
        preds = meta.predict(features, primary)
        # Probability cannot strictly equal 1.0 → no take
        assert (preds == 0).all()

    def test_predict_before_fit_raises(self) -> None:
        features, primary, _ = _make_features()
        meta = MetaLabeler(LogisticRegression())
        with pytest.raises(RuntimeError, match="not fitted"):
            meta.predict(features, primary)
        with pytest.raises(RuntimeError, match="not fitted"):
            meta.predict_proba_take(features, primary)

    def test_fit_rejects_misaligned_indices(self) -> None:
        features, primary, bins = _make_features()
        meta = MetaLabeler(LogisticRegression())
        bad_primary = primary.iloc[1:]
        with pytest.raises(ValueError, match="share an index"):
            meta.fit(features, bad_primary, bins)
        bad_bins = bins.iloc[1:]
        with pytest.raises(ValueError, match="share an index"):
            meta.fit(features, primary, bad_bins)

    def test_fit_rejects_empty(self) -> None:
        meta = MetaLabeler(LogisticRegression())
        with pytest.raises(ValueError, match="non-empty"):
            meta.fit(pd.DataFrame(), pd.Series(dtype=int), pd.Series(dtype=int))

    def test_fit_rejects_no_primary_fires(self) -> None:
        features, primary, bins = _make_features()
        meta = MetaLabeler(LogisticRegression())
        primary_zero = pd.Series(0, index=primary.index, dtype=int)
        with pytest.raises(ValueError, match="never fired"):
            meta.fit(features, primary_zero, bins)

    def test_fit_rejects_constant_meta_labels(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        features = pd.DataFrame({"x": np.arange(10)}, index=idx)
        primary = pd.Series(1, index=idx, dtype=int)
        bins = pd.Series(1, index=idx, dtype=int)  # all agree → constant 1
        meta = MetaLabeler(LogisticRegression())
        with pytest.raises(ValueError, match="constant"):
            meta.fit(features, primary, bins)

    def test_invalid_threshold(self) -> None:
        with pytest.raises(ValueError, match=r"\[0, 1\]"):
            MetaLabeler(LogisticRegression(), threshold=1.5)
        with pytest.raises(ValueError, match=r"\[0, 1\]"):
            MetaLabeler(LogisticRegression(), threshold=-0.1)

    def test_rejects_non_proba_classifier(self) -> None:
        class NotAClassifier:
            def fit(self, X: Any, y: Any) -> None: ...

        with pytest.raises(TypeError, match="predict_proba"):
            MetaLabeler(NotAClassifier())  # type: ignore[arg-type]

    def test_sample_weights_forwarded(self) -> None:
        features, primary, bins = _make_features(seed=5)
        captured: dict[str, Any] = {}

        class Spy:
            classes_: np.ndarray = np.array([0, 1])

            def fit(
                self, X: Any, y: Any, sample_weight: Any | None = None
            ) -> Spy:
                captured["sample_weight"] = sample_weight
                self.classes_ = np.array([0, 1])
                return self

            def predict_proba(self, X: Any) -> np.ndarray:
                return np.tile([0.4, 0.6], (len(X), 1))

        weights = pd.Series(0.7, index=features.index)
        meta = MetaLabeler(Spy())
        meta.fit(features, primary, bins, sample_weight=weights)
        assert captured["sample_weight"] is not None
        assert (np.asarray(captured["sample_weight"]) == 0.7).all()

    def test_predict_with_misaligned_index_raises(self) -> None:
        features, primary, bins = _make_features()
        meta = MetaLabeler(LogisticRegression(max_iter=200))
        meta.fit(features, primary, bins)
        bad = primary.iloc[1:]
        with pytest.raises(ValueError, match="share an index"):
            meta.predict_proba_take(features, bad)

    def test_predict_when_no_primary_fires(self) -> None:
        features, primary, bins = _make_features()
        meta = MetaLabeler(LogisticRegression(max_iter=200))
        meta.fit(features, primary, bins)
        # New panel where primary never fires
        idx = pd.date_range("2025-01-01", periods=5, freq="D")
        zero_primary = pd.Series(0, index=idx, dtype=int)
        zero_features = pd.DataFrame({"x": 0.0, "x2": 0.0}, index=idx)
        proba = meta.predict_proba_take(zero_features, zero_primary)
        # No fired primaries → all probabilities are NaN
        assert proba.isna().all()
        # And full predict() returns an all-zero gated series
        preds = meta.predict(zero_features, zero_primary)
        assert (preds == 0).all()

    def test_secondary_returns_unexpected_proba_shape(self) -> None:
        features, primary, bins = _make_features()

        class BadSecondary:
            classes_: np.ndarray = np.array([0, 1])

            def fit(self, X: Any, y: Any, sample_weight: Any | None = None) -> BadSecondary:
                return self

            def predict_proba(self, X: Any) -> np.ndarray:
                return np.zeros((len(X),))  # 1-D, invalid

        meta = MetaLabeler(BadSecondary())
        meta.fit(features, primary, bins)
        with pytest.raises(ValueError, match="predict_proba"):
            meta.predict(features, primary)


def test_module_exports() -> None:
    assert "MetaLabeler" in ml.__all__
    assert "build_meta_labels" in ml.__all__
