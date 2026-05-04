# ruff: noqa: N803
"""SHAP feature attribution for sleeve and meta-labeler models.

Wraps the upstream :mod:`shap` package with a small typed surface used
by sleeves and the meta-labeler to explain individual decisions and
summarise feature importance over a batch of samples.

The wrapper supports three explainer families:

- ``"tree"``     — :class:`shap.TreeExplainer` for gradient-boosted trees,
  random forests, and any model exposing ``feature_importances_``.
- ``"linear"``   — :class:`shap.LinearExplainer` for linear models
  (logistic regression, ridge, lasso, etc.).
- ``"deep"``     — :class:`shap.KernelExplainer` as a model-agnostic
  fallback. The name is kept for parity with the deliverable spec; the
  kernel explainer is the right tool for sleeve / meta-labeler models
  that do not expose a tree or linear structure.

Expensive computations can be cached on disk via :mod:`joblib`, keyed on
the model identity (``id(model)`` + an optional explicit cache key) and
the SHA-256 of the input matrix.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import joblib
import numpy as np
import pandas as pd
import shap

logger = logging.getLogger(__name__)

ModelType = Literal["tree", "linear", "deep"]

_VALID_MODEL_TYPES: tuple[ModelType, ...] = ("tree", "linear", "deep")


@dataclass(frozen=True)
class ShapResult:
    """Container for the output of :func:`compute_shap_values`.

    ``values`` is a 2D ``(n_samples, n_features)`` array of SHAP values.
    ``base_value`` is the model's expected output over the background
    distribution. ``feature_names`` mirrors the column ordering of the
    input matrix (or synthetic ``f0..fN`` when none were supplied).
    """

    values: np.ndarray
    base_value: float
    feature_names: list[str] = field(default_factory=list)
    model_type: ModelType = "tree"

    def as_dict(self) -> dict[str, Any]:
        return {
            "values": self.values.tolist(),
            "base_value": float(self.base_value),
            "feature_names": list(self.feature_names),
            "model_type": self.model_type,
        }


def _coerce_matrix(X: pd.DataFrame | np.ndarray) -> tuple[np.ndarray, list[str]]:
    if isinstance(X, pd.DataFrame):
        names = [str(c) for c in X.columns]
        arr = X.to_numpy(dtype=float, copy=False)
    else:
        arr = np.asarray(X, dtype=float)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        names = [f"f{i}" for i in range(arr.shape[1])]
    if arr.ndim != 2:
        raise ValueError(f"X must be 2D; got shape {arr.shape}")
    if arr.shape[0] == 0:
        raise ValueError("X must contain at least one row")
    return arr, names


def _cache_key(arr: np.ndarray, model_type: ModelType, extra: str) -> str:
    h = hashlib.sha256()
    h.update(arr.tobytes())
    h.update(str(arr.shape).encode())
    h.update(model_type.encode())
    h.update(extra.encode())
    return h.hexdigest()


def _select_for_class(values: np.ndarray) -> np.ndarray:
    """Reduce a multi-output SHAP result to a single 2D matrix.

    Tree explainers return ``(n_samples, n_features, n_classes)`` for
    multi-class classifiers; the kernel/linear explainers can return a
    list of arrays. We always pick the positive-class column so a
    binary classifier collapses to ``(n_samples, n_features)``.
    """

    if isinstance(values, list):
        return np.asarray(values[-1], dtype=float)
    arr = np.asarray(values, dtype=float)
    if arr.ndim == 3:
        return arr[..., -1]
    return arr


def _select_base_value(raw: Any) -> float:
    if isinstance(raw, list | tuple):
        raw = raw[-1]
    arr = np.asarray(raw, dtype=float).ravel()
    if arr.size == 0:
        return 0.0
    return float(arr[-1])


def _build_tree_explainer(model: Any, background: np.ndarray) -> Any:
    try:
        return shap.TreeExplainer(model, data=background, feature_perturbation="interventional")
    except Exception:  # pragma: no cover - fall back when tree isn't supported
        logger.warning(
            "shap_attribution.tree_explainer_fallback", extra={"model": type(model).__name__}
        )
        return shap.TreeExplainer(model)


def _build_linear_explainer(model: Any, background: np.ndarray) -> Any:
    return shap.LinearExplainer(model, background)


def _build_kernel_explainer(model: Any, background: np.ndarray) -> Any:
    if hasattr(model, "predict_proba"):

        def _predict(data: np.ndarray) -> np.ndarray:
            proba = np.asarray(model.predict_proba(data), dtype=float)
            return proba[:, -1] if proba.ndim == 2 else proba

        fn: Any = _predict
    else:
        fn = model.predict
    return shap.KernelExplainer(fn, background)


def _build_explainer(model: Any, model_type: ModelType, background: np.ndarray) -> Any:
    if model_type == "tree":
        return _build_tree_explainer(model, background)
    if model_type == "linear":
        return _build_linear_explainer(model, background)
    if model_type == "deep":
        return _build_kernel_explainer(model, background)
    raise ValueError(f"Unsupported model_type: {model_type!r}")


def _shap_values(explainer: Any, X: np.ndarray, model_type: ModelType) -> tuple[np.ndarray, float]:
    if model_type == "deep":
        raw = explainer.shap_values(X, nsamples="auto", silent=True)
    else:
        raw = explainer.shap_values(X)
    values = _select_for_class(raw)
    if values.ndim == 1:
        values = values.reshape(1, -1)
    base = _select_base_value(getattr(explainer, "expected_value", 0.0))
    return values, base


def compute_shap_values(
    model: Any,
    X: pd.DataFrame | np.ndarray,
    model_type: ModelType = "tree",
    *,
    background: pd.DataFrame | np.ndarray | None = None,
    cache_dir: str | Path | None = None,
    cache_key: str | None = None,
) -> ShapResult:
    """Compute SHAP values for ``X`` under ``model``.

    Parameters
    ----------
    model
        Fitted estimator. For ``"tree"`` and ``"linear"`` the model must
        be in the corresponding family; ``"deep"`` accepts any object
        exposing ``predict`` or ``predict_proba``.
    X
        2D matrix of feature values. ``DataFrame`` columns are used as
        feature names; ``ndarray`` inputs receive ``f0, f1, ...`` names.
    model_type
        One of ``"tree" | "linear" | "deep"``.
    background
        Optional background sample for interventional / kernel
        explainers. Defaults to ``X`` itself for tree models and a
        median row for linear / kernel.
    cache_dir
        When provided, the (values, base_value) tuple is memoised on
        disk via :mod:`joblib`. The cache key is the SHA-256 of the
        input matrix combined with the model type and the optional
        ``cache_key``.
    cache_key
        Optional namespace appended to the cache filename — use to
        distinguish the same matrix evaluated under different fitted
        models.
    """

    if model_type not in _VALID_MODEL_TYPES:
        raise ValueError(f"model_type must be one of {_VALID_MODEL_TYPES}; got {model_type!r}")
    if model is None:
        raise ValueError("model must not be None")

    arr, names = _coerce_matrix(X)
    bg_arr: np.ndarray
    if background is None:
        bg_arr = arr if model_type == "tree" else np.median(arr, axis=0, keepdims=True)
    else:
        bg_arr, _ = _coerce_matrix(background)

    cache_path: Path | None = None
    if cache_dir is not None:
        cache_root = Path(cache_dir)
        cache_root.mkdir(parents=True, exist_ok=True)
        key = _cache_key(arr, model_type, cache_key or str(id(model)))
        cache_path = cache_root / f"shap_{key}.joblib"
        if cache_path.exists():
            try:
                payload = joblib.load(cache_path)
                values_cached = np.asarray(payload["values"], dtype=float)
                base_cached = float(payload["base_value"])
                logger.info("shap_attribution.cache_hit", extra={"path": str(cache_path)})
                return ShapResult(
                    values=values_cached,
                    base_value=base_cached,
                    feature_names=names,
                    model_type=model_type,
                )
            except Exception:
                logger.warning(
                    "shap_attribution.cache_corrupt",
                    extra={"path": str(cache_path)},
                )

    explainer = _build_explainer(model, model_type, bg_arr)
    values, base = _shap_values(explainer, arr, model_type)

    if values.shape != arr.shape:
        raise RuntimeError(
            f"SHAP value shape {values.shape} does not match input shape {arr.shape}"
        )

    if cache_path is not None:
        joblib.dump({"values": values, "base_value": base}, cache_path)
        logger.info("shap_attribution.cache_write", extra={"path": str(cache_path)})

    return ShapResult(
        values=values,
        base_value=base,
        feature_names=names,
        model_type=model_type,
    )


def top_k_features(
    shap_values: ShapResult | np.ndarray,
    feature_names: list[str] | None = None,
    k: int = 10,
) -> list[tuple[str, float]]:
    """Return the top-``k`` features ranked by mean absolute SHAP value.

    When a :class:`ShapResult` is passed its ``feature_names`` are used.
    Raw arrays require ``feature_names`` to be supplied explicitly.
    """

    if k <= 0:
        raise ValueError(f"k must be positive; got {k}")

    if isinstance(shap_values, ShapResult):
        values = shap_values.values
        names = list(shap_values.feature_names)
    else:
        values = np.asarray(shap_values, dtype=float)
        if values.ndim == 1:
            values = values.reshape(1, -1)
        if feature_names is None:
            raise ValueError("feature_names must be provided when shap_values is an ndarray")
        names = list(feature_names)

    if values.shape[1] != len(names):
        raise ValueError(
            f"feature count mismatch: SHAP has {values.shape[1]} cols, names has {len(names)}"
        )

    mean_abs = np.mean(np.abs(values), axis=0)
    order = np.argsort(mean_abs)[::-1]
    top = order[: min(k, len(names))]
    return [(names[int(i)], float(mean_abs[int(i)])) for i in top]


def feature_importance_summary(
    shap_values: ShapResult | np.ndarray,
    feature_names: list[str] | None = None,
) -> dict[str, float]:
    """Return ``{feature_name: mean_abs_shap}`` over all input rows."""

    if isinstance(shap_values, ShapResult):
        values = shap_values.values
        names = list(shap_values.feature_names)
    else:
        values = np.asarray(shap_values, dtype=float)
        if values.ndim == 1:
            values = values.reshape(1, -1)
        if feature_names is None:
            raise ValueError("feature_names must be provided when shap_values is an ndarray")
        names = list(feature_names)

    if values.shape[1] != len(names):
        raise ValueError(
            f"feature count mismatch: SHAP has {values.shape[1]} cols, names has {len(names)}"
        )

    mean_abs = np.mean(np.abs(values), axis=0)
    return {name: float(mean_abs[i]) for i, name in enumerate(names)}


def per_sample_top_features(
    shap_values: ShapResult | np.ndarray,
    feature_names: list[str] | None = None,
    k: int = 5,
) -> list[list[tuple[str, float]]]:
    """Per-row top-``k`` features by absolute SHAP value.

    The integration point sleeves use to log a top-5 attribution snapshot
    next to each trade decision.
    """

    if k <= 0:
        raise ValueError(f"k must be positive; got {k}")

    if isinstance(shap_values, ShapResult):
        values = shap_values.values
        names = list(shap_values.feature_names)
    else:
        values = np.asarray(shap_values, dtype=float)
        if values.ndim == 1:
            values = values.reshape(1, -1)
        if feature_names is None:
            raise ValueError("feature_names must be provided when shap_values is an ndarray")
        names = list(feature_names)

    if values.shape[1] != len(names):
        raise ValueError(
            f"feature count mismatch: SHAP has {values.shape[1]} cols, names has {len(names)}"
        )

    rows: list[list[tuple[str, float]]] = []
    for row in values:
        order = np.argsort(np.abs(row))[::-1][: min(k, len(names))]
        rows.append([(names[int(i)], float(row[int(i)])) for i in order])
    return rows


def attribution_for_decision(
    model: Any,
    sample: pd.DataFrame | np.ndarray,
    *,
    model_type: ModelType = "tree",
    background: pd.DataFrame | np.ndarray | None = None,
    k: int = 5,
) -> dict[str, Any]:
    """One-shot helper used by sleeves at trade-decision time.

    Returns a small JSON-serialisable dict carrying the base value,
    per-feature contributions for the single sample, and the top-``k``
    drivers. Sleeves embed this into the structured trade-log payload
    to make decisions auditable.
    """

    arr, names = _coerce_matrix(sample)
    if arr.shape[0] != 1:
        raise ValueError(
            f"attribution_for_decision expects a single-row sample; got {arr.shape[0]}"
        )

    bg = background if background is not None else arr
    result = compute_shap_values(model, arr, model_type=model_type, background=bg)
    contributions = {names[i]: float(result.values[0, i]) for i in range(len(names))}
    top = per_sample_top_features(result, k=k)[0]
    return {
        "base_value": result.base_value,
        "prediction_contribution": float(np.sum(result.values[0])),
        "contributions": contributions,
        "top_features": [{"feature": name, "shap": value} for name, value in top],
        "model_type": model_type,
    }


__all__ = [
    "ModelType",
    "ShapResult",
    "attribution_for_decision",
    "compute_shap_values",
    "feature_importance_summary",
    "per_sample_top_features",
    "top_k_features",
]
