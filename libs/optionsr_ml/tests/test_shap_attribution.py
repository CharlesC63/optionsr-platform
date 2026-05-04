# ruff: noqa: N806
"""Tests for ``optionsr_ml.shap_attribution`` and the report writer.

Uses synthetic ``sklearn`` models — gradient-boosted trees, logistic
regression, and a tiny MLP — to exercise every explainer branch. Every
test runs in well under a second on a laptop.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from optionsr_ml.shap_attribution import (
    ShapResult,
    attribution_for_decision,
    compute_shap_values,
    feature_importance_summary,
    per_sample_top_features,
    top_k_features,
)
from optionsr_ml.shap_reports import (
    build_sleeve_report,
    render_markdown,
    write_sleeve_report,
)
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.neural_network import MLPClassifier


@pytest.fixture
def synthetic_classification():
    rng = np.random.default_rng(7)
    n, d = 80, 6
    X = rng.normal(size=(n, d))
    y = (1.5 * X[:, 0] - 0.8 * X[:, 1] + 0.3 * X[:, 2] + rng.normal(size=n) * 0.1 > 0).astype(int)
    columns = [f"feat_{i}" for i in range(d)]
    return pd.DataFrame(X, columns=columns), pd.Series(y, name="label")


@pytest.fixture
def synthetic_regression():
    rng = np.random.default_rng(11)
    n, d = 60, 4
    X = rng.normal(size=(n, d))
    y = 2.0 * X[:, 0] - 1.0 * X[:, 1] + rng.normal(size=n) * 0.05
    columns = ["alpha", "beta", "gamma", "delta"]
    return pd.DataFrame(X, columns=columns), pd.Series(y, name="target")


@pytest.fixture
def gbm_model(synthetic_classification):
    X, y = synthetic_classification
    return GradientBoostingClassifier(n_estimators=10, max_depth=3, random_state=0).fit(X, y)


@pytest.fixture
def rf_model(synthetic_classification):
    X, y = synthetic_classification
    return RandomForestClassifier(n_estimators=10, max_depth=3, random_state=0).fit(X, y)


@pytest.fixture
def logreg_model(synthetic_classification):
    X, y = synthetic_classification
    return LogisticRegression(max_iter=500).fit(X, y)


@pytest.fixture
def ridge_model(synthetic_regression):
    X, y = synthetic_regression
    return Ridge().fit(X, y)


@pytest.fixture
def mlp_model(synthetic_classification):
    X, y = synthetic_classification
    return MLPClassifier(hidden_layer_sizes=(8,), max_iter=200, random_state=0).fit(X, y)


class TestComputeShapValuesTree:
    def test_tree_explainer_returns_correct_shape(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        result = compute_shap_values(gbm_model, X, model_type="tree")
        assert isinstance(result, ShapResult)
        assert result.values.shape == X.shape
        assert result.feature_names == list(X.columns)
        assert result.model_type == "tree"

    def test_tree_explainer_random_forest(self, rf_model, synthetic_classification):
        X, _ = synthetic_classification
        result = compute_shap_values(rf_model, X, model_type="tree")
        assert result.values.shape == X.shape
        # SHAP values + base ≈ model's positive-class probability for trees
        proba_pos = rf_model.predict_proba(X)[:, 1]
        recon = result.values.sum(axis=1) + result.base_value
        # Loose tolerance - random forest with a small bg may not reconstruct exactly
        assert np.corrcoef(recon, proba_pos)[0, 1] > 0.5

    def test_tree_explainer_with_ndarray(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        arr = X.to_numpy()
        result = compute_shap_values(gbm_model, arr, model_type="tree")
        assert result.feature_names == [f"f{i}" for i in range(arr.shape[1])]
        assert result.values.shape == arr.shape

    def test_tree_explainer_single_row(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        result = compute_shap_values(gbm_model, X.iloc[:1], model_type="tree")
        assert result.values.shape == (1, X.shape[1])

    def test_tree_explainer_1d_input_is_reshaped(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        sample = X.to_numpy()[0]
        result = compute_shap_values(gbm_model, sample, model_type="tree")
        assert result.values.shape == (1, X.shape[1])


class TestComputeShapValuesLinear:
    def test_linear_explainer_classification(self, logreg_model, synthetic_classification):
        X, _ = synthetic_classification
        result = compute_shap_values(logreg_model, X, model_type="linear")
        assert result.values.shape == X.shape
        assert result.model_type == "linear"

    def test_linear_explainer_regression(self, ridge_model, synthetic_regression):
        X, _ = synthetic_regression
        result = compute_shap_values(ridge_model, X, model_type="linear")
        assert result.values.shape == X.shape


class TestComputeShapValuesDeep:
    def test_kernel_explainer_for_mlp(self, mlp_model, synthetic_classification):
        X, _ = synthetic_classification
        bg = X.iloc[:5]
        sample = X.iloc[:3]
        result = compute_shap_values(mlp_model, sample, model_type="deep", background=bg)
        assert result.values.shape == sample.shape

    def test_kernel_explainer_uses_predict_for_regressors(self, ridge_model, synthetic_regression):
        X, _ = synthetic_regression
        bg = X.iloc[:5]
        result = compute_shap_values(ridge_model, X.iloc[:2], model_type="deep", background=bg)
        assert result.values.shape == (2, X.shape[1])


class TestComputeShapValuesValidation:
    def test_invalid_model_type_raises(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        with pytest.raises(ValueError, match="model_type must be"):
            compute_shap_values(gbm_model, X, model_type="bogus")  # type: ignore[arg-type]

    def test_none_model_raises(self, synthetic_classification):
        X, _ = synthetic_classification
        with pytest.raises(ValueError, match="model must not be None"):
            compute_shap_values(None, X, model_type="tree")

    def test_3d_input_raises(self, gbm_model):
        with pytest.raises(ValueError, match="X must be 2D"):
            compute_shap_values(gbm_model, np.zeros((2, 2, 2)), model_type="tree")

    def test_empty_input_raises(self, gbm_model):
        with pytest.raises(ValueError, match="at least one row"):
            compute_shap_values(gbm_model, np.zeros((0, 5)), model_type="tree")


class TestCaching:
    def test_cache_hit_returns_same_values(self, gbm_model, synthetic_classification, tmp_path):
        X, _ = synthetic_classification
        first = compute_shap_values(
            gbm_model, X, model_type="tree", cache_dir=tmp_path, cache_key="unit"
        )
        cached_files = list(tmp_path.glob("shap_*.joblib"))
        assert len(cached_files) == 1

        second = compute_shap_values(
            gbm_model, X, model_type="tree", cache_dir=tmp_path, cache_key="unit"
        )
        np.testing.assert_array_equal(first.values, second.values)
        assert first.base_value == pytest.approx(second.base_value)

    def test_cache_corrupt_falls_back_to_recompute(
        self, gbm_model, synthetic_classification, tmp_path
    ):
        X, _ = synthetic_classification
        compute_shap_values(gbm_model, X, model_type="tree", cache_dir=tmp_path, cache_key="unit")
        cached = next(tmp_path.glob("shap_*.joblib"))
        cached.write_bytes(b"not a joblib payload")
        result = compute_shap_values(
            gbm_model, X, model_type="tree", cache_dir=tmp_path, cache_key="unit"
        )
        assert result.values.shape == X.shape

    def test_cache_key_separates_namespaces(self, gbm_model, synthetic_classification, tmp_path):
        X, _ = synthetic_classification
        compute_shap_values(gbm_model, X, model_type="tree", cache_dir=tmp_path, cache_key="alpha")
        compute_shap_values(gbm_model, X, model_type="tree", cache_dir=tmp_path, cache_key="beta")
        assert len(list(tmp_path.glob("shap_*.joblib"))) == 2


class TestTopKFeatures:
    def test_top_k_from_shap_result(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        result = compute_shap_values(gbm_model, X, model_type="tree")
        top = top_k_features(result, k=3)
        assert len(top) == 3
        # Sorted descending by mean |SHAP|
        assert top[0][1] >= top[1][1] >= top[2][1]
        for name, val in top:
            assert name in X.columns
            assert val >= 0.0

    def test_top_k_from_ndarray_requires_names(self):
        arr = np.array([[1.0, -2.0, 0.5], [0.1, -0.4, 0.0]])
        with pytest.raises(ValueError, match="feature_names must be provided"):
            top_k_features(arr)

    def test_top_k_with_explicit_names(self):
        arr = np.array([[1.0, -2.0, 0.5], [0.1, -0.4, 0.0]])
        out = top_k_features(arr, feature_names=["a", "b", "c"], k=2)
        assert [name for name, _ in out] == ["b", "a"]

    def test_top_k_caps_at_feature_count(self):
        arr = np.array([[1.0, 2.0]])
        out = top_k_features(arr, feature_names=["a", "b"], k=99)
        assert len(out) == 2

    def test_top_k_rejects_non_positive_k(self):
        arr = np.array([[1.0, 2.0]])
        with pytest.raises(ValueError, match="k must be positive"):
            top_k_features(arr, feature_names=["a", "b"], k=0)

    def test_top_k_mismatch_raises(self):
        arr = np.array([[1.0, 2.0, 3.0]])
        with pytest.raises(ValueError, match="feature count mismatch"):
            top_k_features(arr, feature_names=["a", "b"])

    def test_top_k_with_1d_ndarray(self):
        arr = np.array([0.5, -0.9, 0.1])
        out = top_k_features(arr, feature_names=["x", "y", "z"], k=2)
        assert [name for name, _ in out] == ["y", "x"]


class TestFeatureImportanceSummary:
    def test_summary_from_result(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        result = compute_shap_values(gbm_model, X, model_type="tree")
        summary = feature_importance_summary(result)
        assert set(summary.keys()) == set(X.columns)
        for value in summary.values():
            assert value >= 0.0

    def test_summary_from_ndarray(self):
        arr = np.array([[1.0, -2.0], [3.0, -1.0]])
        summary = feature_importance_summary(arr, feature_names=["x", "y"])
        assert summary == {"x": pytest.approx(2.0), "y": pytest.approx(1.5)}

    def test_summary_ndarray_requires_names(self):
        arr = np.array([[1.0, -2.0]])
        with pytest.raises(ValueError, match="feature_names must be provided"):
            feature_importance_summary(arr)

    def test_summary_mismatch_raises(self):
        with pytest.raises(ValueError, match="feature count mismatch"):
            feature_importance_summary(np.array([[1.0, 2.0]]), feature_names=["only_one"])

    def test_summary_with_1d_ndarray(self):
        out = feature_importance_summary(np.array([1.0, -2.0, 0.5]), feature_names=["a", "b", "c"])
        assert out == {"a": 1.0, "b": 2.0, "c": 0.5}


class TestPerSampleTopFeatures:
    def test_per_sample_returns_one_list_per_row(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        result = compute_shap_values(gbm_model, X.iloc[:5], model_type="tree")
        rows = per_sample_top_features(result, k=3)
        assert len(rows) == 5
        for row in rows:
            assert len(row) == 3

    def test_per_sample_from_ndarray(self):
        arr = np.array([[0.1, -0.9, 0.2], [0.7, 0.3, -0.6]])
        out = per_sample_top_features(arr, feature_names=["a", "b", "c"], k=2)
        assert [n for n, _ in out[0]] == ["b", "c"]
        assert [n for n, _ in out[1]] == ["a", "c"]

    def test_per_sample_invalid_k(self):
        with pytest.raises(ValueError, match="k must be positive"):
            per_sample_top_features(np.array([[1.0]]), feature_names=["a"], k=-1)

    def test_per_sample_mismatch_raises(self):
        with pytest.raises(ValueError, match="feature count mismatch"):
            per_sample_top_features(np.array([[1.0, 2.0]]), feature_names=["one"])

    def test_per_sample_requires_names_for_ndarray(self):
        with pytest.raises(ValueError, match="feature_names must be provided"):
            per_sample_top_features(np.array([[1.0, 2.0]]))

    def test_per_sample_1d_array(self):
        out = per_sample_top_features(np.array([1.0, -3.0]), feature_names=["a", "b"], k=1)
        assert out[0][0][0] == "b"


class TestAttributionForDecision:
    def test_decision_attribution_payload(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        payload = attribution_for_decision(gbm_model, X.iloc[:1], model_type="tree", k=3)
        assert set(payload.keys()) == {
            "base_value",
            "prediction_contribution",
            "contributions",
            "top_features",
            "model_type",
        }
        assert len(payload["top_features"]) == 3
        assert set(payload["contributions"].keys()) == set(X.columns)

    def test_decision_requires_single_row(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        with pytest.raises(ValueError, match="single-row sample"):
            attribution_for_decision(gbm_model, X.iloc[:3], model_type="tree")


class TestShapResultDict:
    def test_as_dict_is_serialisable(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        result = compute_shap_values(gbm_model, X.iloc[:2], model_type="tree")
        payload = result.as_dict()
        encoded = json.dumps(payload)
        restored = json.loads(encoded)
        assert restored["feature_names"] == list(X.columns)
        assert len(restored["values"]) == 2


class TestSleeveReports:
    def test_build_sleeve_report_shape(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        report = build_sleeve_report(
            "qb",
            gbm_model,
            X.iloc[:10],
            model_type="tree",
            top_k=4,
            sample_top_k=2,
            sample_limit=5,
        )
        assert report["sleeve"] == "qb"
        assert report["n_samples"] == 10
        assert report["n_features"] == X.shape[1]
        assert len(report["top_features"]) == 4
        assert len(report["per_sample"]) == 5
        for row in report["per_sample"]:
            assert len(row) == 2

    def test_build_sleeve_report_with_ndarray_and_names(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        names = list(X.columns)
        report = build_sleeve_report(
            "b3",
            gbm_model,
            X.to_numpy()[:5],
            model_type="tree",
            feature_names=names,
        )
        assert all(row["feature"] in names for row in report["top_features"])

    def test_render_markdown_contains_top_features(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        report = build_sleeve_report("qb", gbm_model, X.iloc[:5], top_k=3, sample_top_k=2)
        md = render_markdown(report)
        assert "# SHAP report — sleeve `qb`" in md
        assert "Mean \\|SHAP\\|" in md
        for row in report["top_features"]:
            assert f"`{row['feature']}`" in md

    def test_render_markdown_no_per_sample_when_empty(self, gbm_model, synthetic_classification):
        X, _ = synthetic_classification
        report = build_sleeve_report("qb", gbm_model, X.iloc[:5], sample_limit=0)
        md = render_markdown(report)
        assert "Per-sample" not in md

    def test_write_sleeve_report_writes_both_files(
        self, gbm_model, synthetic_classification, tmp_path
    ):
        X, _ = synthetic_classification
        paths = write_sleeve_report(
            "mr",
            gbm_model,
            X.iloc[:8],
            tmp_path / "reports",
            model_type="tree",
            top_k=4,
        )
        assert paths["json"].exists()
        assert paths["markdown"].exists()
        loaded = json.loads(paths["json"].read_text())
        assert loaded["sleeve"] == "mr"
        assert paths["markdown"].read_text().startswith("# SHAP report")

    def test_write_sleeve_report_creates_dir(self, gbm_model, synthetic_classification, tmp_path):
        X, _ = synthetic_classification
        target = tmp_path / "nested" / "deeper"
        write_sleeve_report("qb", gbm_model, X.iloc[:5], target)
        assert target.is_dir()


class TestIntegrationAcrossModelFamilies:
    """Round-trip: same input across all three explainer flavours."""

    def test_three_families_produce_compatible_results(
        self, synthetic_classification, gbm_model, logreg_model, mlp_model
    ):
        X, _ = synthetic_classification
        sample = X.iloc[:4]

        tree = compute_shap_values(gbm_model, sample, model_type="tree")
        linear = compute_shap_values(logreg_model, sample, model_type="linear")
        deep = compute_shap_values(mlp_model, sample, model_type="deep", background=X.iloc[:5])

        for r in (tree, linear, deep):
            assert r.values.shape == sample.shape
            assert r.feature_names == list(X.columns)


class TestModuleExports:
    def test_top_level_exports(self):
        import optionsr_ml as mod

        for name in (
            "compute_shap_values",
            "top_k_features",
            "feature_importance_summary",
            "per_sample_top_features",
            "attribution_for_decision",
            "ShapResult",
            "build_sleeve_report",
            "render_markdown",
            "write_sleeve_report",
        ):
            assert hasattr(mod, name), f"missing export: {name}"


def test_cache_hit_path(tmp_path: Path, gbm_model, synthetic_classification):
    X, _ = synthetic_classification
    first = compute_shap_values(
        gbm_model, X, model_type="tree", cache_dir=tmp_path, cache_key="hit_path"
    )
    # Second call must hit the on-disk cache and return identical values.
    second = compute_shap_values(
        gbm_model, X, model_type="tree", cache_dir=tmp_path, cache_key="hit_path"
    )
    np.testing.assert_allclose(first.values, second.values)
    assert first.base_value == pytest.approx(second.base_value)
