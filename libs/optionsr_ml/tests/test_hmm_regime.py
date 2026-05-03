"""Unit tests for :mod:`optionsr_ml.hmm_regime`."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from optionsr_ml.hmm_regime import (
    REGIME_LABELS,
    HMMRegimeConfig,
    HMMRegimeModel,
    _is_s3_uri,
    _label_states_from_moments,
    _split_s3_uri,
    classify_regime,
    classify_regime_proba,
    fit_regime_model,
    load_model,
    save_model,
)

# ---------------------------------------------------------------------------
# Synthetic fixture: 4-state Markov chain
# ---------------------------------------------------------------------------


REGIME_PARAMS: dict[str, dict[str, float]] = {
    "trend_up": {"mu": 0.0010, "sigma": 0.008, "vix": 13.0},
    "range": {"mu": 0.0001, "sigma": 0.006, "vix": 16.0},
    "trend_down": {"mu": -0.0010, "sigma": 0.010, "vix": 22.0},
    "crash": {"mu": -0.0040, "sigma": 0.030, "vix": 45.0},
}

TRANSITION = np.array(
    [
        [0.92, 0.05, 0.02, 0.01],
        [0.06, 0.88, 0.05, 0.01],
        [0.04, 0.10, 0.84, 0.02],
        [0.05, 0.10, 0.20, 0.65],
    ]
)
LABEL_ORDER = ["trend_up", "range", "trend_down", "crash"]


def _make_synthetic_dataset(n: int = 4000, seed: int = 7) -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(seed)
    states = np.zeros(n, dtype=int)
    for t in range(1, n):
        states[t] = rng.choice(4, p=TRANSITION[states[t - 1]])

    true_labels = np.array([LABEL_ORDER[s] for s in states])

    daily_return = np.zeros(n)
    rv_20d = np.zeros(n)
    vix_spot = np.zeros(n)
    for t, s in enumerate(states):
        params = REGIME_PARAMS[LABEL_ORDER[s]]
        daily_return[t] = rng.normal(params["mu"], params["sigma"])
        rv_20d[t] = max(1e-4, params["sigma"] * 16.0 + rng.normal(0.0, 0.005))
        vix_spot[t] = max(8.0, params["vix"] + rng.normal(0.0, 1.0))

    features = pd.DataFrame(
        {"daily_return": daily_return, "rv_20d": rv_20d, "vix_spot": vix_spot}
    )
    return features, pd.Series(true_labels, name="true_label")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class TestHMMRegimeConfig:
    def test_defaults(self) -> None:
        cfg = HMMRegimeConfig()
        assert cfg.n_states == 4
        assert cfg.covariance_type == "diag"
        assert cfg.n_iter == 200
        assert cfg.seed == 42
        assert cfg.return_column == "daily_return"

    def test_frozen(self) -> None:
        cfg = HMMRegimeConfig()
        with pytest.raises((AttributeError, TypeError)):
            cfg.n_states = 3  # type: ignore[misc]


# ---------------------------------------------------------------------------
# fit_regime_model — input validation
# ---------------------------------------------------------------------------


class TestFitRegimeModelValidation:
    def test_empty_features_rejected(self) -> None:
        with pytest.raises(ValueError, match="empty"):
            fit_regime_model(pd.DataFrame(), HMMRegimeConfig())

    def test_n_states_must_be_4(self) -> None:
        features, _ = _make_synthetic_dataset(n=100)
        with pytest.raises(ValueError, match="n_states="):
            fit_regime_model(features, HMMRegimeConfig(n_states=3))

    def test_missing_return_column(self) -> None:
        features = pd.DataFrame({"a": [1.0, 2.0], "b": [3.0, 4.0]})
        with pytest.raises(ValueError, match="return_column"):
            fit_regime_model(features, HMMRegimeConfig())

    def test_nan_features_rejected(self) -> None:
        features, _ = _make_synthetic_dataset(n=200)
        features.iloc[5, 0] = np.nan
        with pytest.raises(ValueError, match="NaN"):
            fit_regime_model(features, HMMRegimeConfig())


# ---------------------------------------------------------------------------
# Label heuristic
# ---------------------------------------------------------------------------


class TestLabelStatesFromMoments:
    def test_trend_up_is_max_mean(self) -> None:
        moments = {
            0: (0.001, 0.0001),
            1: (0.0, 0.0001),
            2: (-0.001, 0.0002),
            3: (-0.004, 0.001),
        }
        out = _label_states_from_moments(moments)
        assert out[0] == "trend_up"
        assert out[3] == "crash"
        assert out[2] == "trend_down"
        assert out[1] == "range"

    def test_total_mapping(self) -> None:
        moments = {0: (0.01, 0.1), 1: (0.0, 0.1), 2: (-0.01, 0.1), 3: (-0.05, 1.0)}
        out = _label_states_from_moments(moments)
        assert set(out.keys()) == {0, 1, 2, 3}
        assert set(out.values()) == set(REGIME_LABELS)

    def test_empty_input(self) -> None:
        assert _label_states_from_moments({}) == {}

    def test_no_negative_means_falls_back_to_high_variance(self) -> None:
        moments = {0: (0.01, 0.1), 1: (0.005, 0.05), 2: (0.002, 1.0), 3: (0.003, 0.2)}
        out = _label_states_from_moments(moments)
        assert out[2] == "crash"
        assert out[0] == "trend_up"


# ---------------------------------------------------------------------------
# Fit + classify happy path
# ---------------------------------------------------------------------------


class TestFitAndClassify:
    def test_fit_returns_model(self) -> None:
        features, _ = _make_synthetic_dataset(n=1000)
        model = fit_regime_model(features, HMMRegimeConfig())
        assert isinstance(model, HMMRegimeModel)
        assert model.feature_columns == ["daily_return", "rv_20d", "vix_spot"]
        assert set(model.state_to_label.values()) == set(REGIME_LABELS)
        assert len(model.state_moments) == 4

    def test_classify_length_and_labels(self) -> None:
        features, _ = _make_synthetic_dataset(n=600)
        model = fit_regime_model(features, HMMRegimeConfig())
        labels = classify_regime(model, features)
        assert len(labels) == len(features)
        assert labels.name == "regime"
        assert set(labels.unique()).issubset(set(REGIME_LABELS))

    def test_classify_empty_input(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        empty = features.iloc[0:0]
        out = classify_regime(model, empty)
        assert out.empty

    def test_classify_missing_column(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        bad = features.drop(columns=["vix_spot"])
        with pytest.raises(ValueError, match="missing columns"):
            classify_regime(model, bad)

    def test_classify_nan_rejected(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        bad = features.copy()
        bad.iloc[3, 0] = np.nan
        with pytest.raises(ValueError, match="NaN"):
            classify_regime(model, bad)


# ---------------------------------------------------------------------------
# classify_regime_proba
# ---------------------------------------------------------------------------


class TestClassifyRegimeProba:
    def test_shape_and_columns(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        proba = classify_regime_proba(model, features)
        assert list(proba.columns) == list(REGIME_LABELS)
        assert proba.shape == (800, 4)

    def test_rows_sum_to_one(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        proba = classify_regime_proba(model, features)
        sums = proba.sum(axis=1).to_numpy()
        np.testing.assert_allclose(sums, np.ones_like(sums), atol=1e-6)

    def test_empty_input(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        out = classify_regime_proba(model, features.iloc[0:0])
        assert out.empty
        assert list(out.columns) == list(REGIME_LABELS)

    def test_nan_rejected(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        bad = features.copy()
        bad.iloc[2, 1] = np.nan
        with pytest.raises(ValueError, match="NaN"):
            classify_regime_proba(model, bad)


# ---------------------------------------------------------------------------
# 4-state synthetic recovery accuracy — acceptance gate
# ---------------------------------------------------------------------------


class TestSyntheticRecoveryAccuracy:
    def test_hmm_recovers_over_70_percent(self) -> None:
        """Acceptance: the HMM must recover >70% of synthetic states."""
        features, true_labels = _make_synthetic_dataset(n=4000, seed=7)
        model = fit_regime_model(features, HMMRegimeConfig(seed=7))
        predicted = classify_regime(model, features)

        accuracy = float((predicted.to_numpy() == true_labels.to_numpy()).mean())
        assert accuracy > 0.70, (
            f"HMM recovery accuracy {accuracy:.3f} below 0.70 threshold; "
            f"distribution: {predicted.value_counts(normalize=True).to_dict()}"
        )


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


class TestPersistence:
    def test_save_and_load_filesystem(self, tmp_path: Path) -> None:
        features, _ = _make_synthetic_dataset(n=500)
        model = fit_regime_model(features, HMMRegimeConfig())
        target = tmp_path / "nested" / "hmm_model.pkl"
        save_model(model, target)
        assert target.exists()

        restored = load_model(target)
        assert restored.feature_columns == model.feature_columns
        assert restored.state_to_label == model.state_to_label
        assert classify_regime(restored, features).equals(classify_regime(model, features))

    def test_save_and_load_filesystem_string_path(self, tmp_path: Path) -> None:
        features, _ = _make_synthetic_dataset(n=300)
        model = fit_regime_model(features, HMMRegimeConfig())
        target = str(tmp_path / "model.pkl")
        save_model(model, target)
        loaded = load_model(target)
        assert loaded.config == model.config

    def test_is_s3_uri(self) -> None:
        assert _is_s3_uri("s3://bucket/key")
        assert not _is_s3_uri("/tmp/foo")
        assert not _is_s3_uri("file:///tmp/foo")

    def test_split_s3_uri_ok(self) -> None:
        bucket, key = _split_s3_uri("s3://my-bucket/path/to/model.pkl")
        assert bucket == "my-bucket"
        assert key == "path/to/model.pkl"

    def test_split_s3_uri_rejects_missing_key(self) -> None:
        with pytest.raises(ValueError, match="key"):
            _split_s3_uri("s3://my-bucket/")

    def test_split_s3_uri_rejects_non_s3(self) -> None:
        with pytest.raises(ValueError, match="malformed"):
            _split_s3_uri("https://my-bucket/key")

    def test_save_to_s3_uses_boto3(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        fake_client = MagicMock()
        with patch("boto3.client", return_value=fake_client) as boto_factory:
            save_model(model, "s3://bucket/k/model.pkl")
        boto_factory.assert_called_once_with("s3")
        fake_client.put_object.assert_called_once()
        kwargs = fake_client.put_object.call_args.kwargs
        assert kwargs["Bucket"] == "bucket"
        assert kwargs["Key"] == "k/model.pkl"

    def test_load_from_s3_uses_boto3(self) -> None:
        features, _ = _make_synthetic_dataset(n=800)
        model = fit_regime_model(features, HMMRegimeConfig())
        import pickle

        body = pickle.dumps(model)
        body_obj = MagicMock()
        body_obj.read.return_value = body
        fake_client = MagicMock()
        fake_client.get_object.return_value = {"Body": body_obj}
        with patch("boto3.client", return_value=fake_client):
            restored = load_model("s3://bucket/k/model.pkl")
        assert restored.feature_columns == model.feature_columns


def test_regime_labels_constant() -> None:
    assert REGIME_LABELS == ("trend_up", "trend_down", "range", "crash")
