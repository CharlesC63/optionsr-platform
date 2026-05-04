"""HMM regime classifier — Regime Agent backend.

Fits a Gaussian HMM on a feature DataFrame, maps latent states to the
canonical four-band labels (``trend_up``, ``trend_down``, ``range``,
``crash``) via state-conditional return moments, and exposes
:func:`classify_regime` and :func:`classify_regime_proba` for inference.
"""

from __future__ import annotations

import io
import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np
import pandas as pd

REGIME_LABELS: tuple[str, ...] = ("trend_up", "trend_down", "range", "crash")


@dataclass(frozen=True)
class HMMRegimeConfig:
    """HMM regime classifier configuration."""

    n_states: int = 4
    covariance_type: str = "diag"
    n_iter: int = 200
    seed: int = 42
    tol: float = 1e-3
    return_column: str = "daily_return"
    min_covar: float = 1e-3


@dataclass
class HMMRegimeModel:
    """Fitted HMM with the column schema and learned state-to-label map."""

    hmm: Any
    feature_columns: list[str]
    state_to_label: dict[int, str]
    config: HMMRegimeConfig
    state_moments: dict[int, tuple[float, float]] = field(default_factory=dict)


def _label_states_from_moments(
    moments: dict[int, tuple[float, float]],
) -> dict[int, str]:
    if not moments:
        return {}

    states = list(moments.keys())
    means = {s: moments[s][0] for s in states}
    variances = {s: moments[s][1] for s in states}

    out: dict[int, str] = {}
    remaining = set(states)

    trend_up = max(remaining, key=lambda s: means[s])
    out[trend_up] = "trend_up"
    remaining.discard(trend_up)

    non_positive = [s for s in remaining if means[s] <= 0.0]
    if non_positive:
        crash = max(non_positive, key=lambda s: variances[s])
    else:
        crash = max(remaining, key=lambda s: variances[s])
    out[crash] = "crash"
    remaining.discard(crash)

    if remaining:
        trend_down = min(remaining, key=lambda s: means[s])
        out[trend_down] = "trend_down"
        remaining.discard(trend_down)

    for s in remaining:
        out[s] = "range"

    return out


def _compute_state_moments(
    states: np.ndarray,
    returns: np.ndarray,
    n_states: int,
) -> dict[int, tuple[float, float]]:
    moments: dict[int, tuple[float, float]] = {}
    for s in range(n_states):
        mask = states == s
        if mask.any():
            r = returns[mask]
            moments[s] = (float(np.mean(r)), float(np.var(r)))
        else:
            moments[s] = (0.0, 0.0)
    return moments


def _validate_features(features: pd.DataFrame, return_column: str) -> None:
    if features.empty:
        raise ValueError("features DataFrame is empty")
    if return_column not in features.columns:
        raise ValueError(
            f"features missing return_column={return_column!r}; "
            f"have {list(features.columns)!r}"
        )
    if features.isna().any().any():
        raise ValueError("features contain NaN values")


def fit_regime_model(
    features: pd.DataFrame,
    config: HMMRegimeConfig,
) -> HMMRegimeModel:
    """Fit a Gaussian HMM on *features* and learn the state-to-label map."""
    if config.n_states != 4:
        raise ValueError(
            f"n_states={config.n_states} unsupported; HMM regime classifier "
            "requires exactly 4 states"
        )
    _validate_features(features, config.return_column)

    from hmmlearn.hmm import GaussianHMM

    feature_columns = list(features.columns)
    x = features.to_numpy(dtype=float)

    hmm = GaussianHMM(
        n_components=config.n_states,
        covariance_type=config.covariance_type,
        n_iter=config.n_iter,
        tol=config.tol,
        random_state=config.seed,
        min_covar=config.min_covar,
    )
    hmm.fit(x)

    states = hmm.predict(x)
    returns = features[config.return_column].to_numpy(dtype=float)
    moments = _compute_state_moments(states, returns, config.n_states)
    state_to_label = _label_states_from_moments(moments)

    return HMMRegimeModel(
        hmm=hmm,
        feature_columns=feature_columns,
        state_to_label=state_to_label,
        config=config,
        state_moments=moments,
    )


def _check_inference_frame(model: HMMRegimeModel, features: pd.DataFrame) -> None:
    missing = [c for c in model.feature_columns if c not in features.columns]
    if missing:
        raise ValueError(f"features missing columns: {missing!r}")
    if features.isna().any().any():
        raise ValueError("features contain NaN values")


def classify_regime(model: HMMRegimeModel, features: pd.DataFrame) -> pd.Series:
    """Per-row regime label for *features* using the fitted *model*."""
    if features.empty:
        return pd.Series([], name="regime", dtype=object, index=features.index)
    _check_inference_frame(model, features)

    x = features[model.feature_columns].to_numpy(dtype=float)
    states = model.hmm.predict(x)
    labels = [model.state_to_label[int(s)] for s in states]
    return pd.Series(labels, index=features.index, name="regime", dtype=object)


def classify_regime_proba(
    model: HMMRegimeModel,
    features: pd.DataFrame,
) -> pd.DataFrame:
    """Per-row posterior probability over canonical regime labels."""
    if features.empty:
        return pd.DataFrame(
            {label: pd.Series([], dtype=float) for label in REGIME_LABELS},
            index=features.index,
        )
    _check_inference_frame(model, features)

    x = features[model.feature_columns].to_numpy(dtype=float)
    posteriors = model.hmm.predict_proba(x)

    n_rows = posteriors.shape[0]
    label_to_col = {label: idx for idx, label in enumerate(REGIME_LABELS)}
    out = np.zeros((n_rows, len(REGIME_LABELS)), dtype=float)
    for state_id, label in model.state_to_label.items():
        out[:, label_to_col[label]] += posteriors[:, state_id]

    return pd.DataFrame(out, index=features.index, columns=list(REGIME_LABELS))


def _is_s3_uri(uri: str) -> bool:
    return uri.startswith("s3://")


def _split_s3_uri(uri: str) -> tuple[str, str]:
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc:
        raise ValueError(f"malformed s3 uri: {uri!r}")
    bucket = parsed.netloc
    key = parsed.path.lstrip("/")
    if not key:
        raise ValueError(f"s3 uri {uri!r} missing key")
    return bucket, key


def save_model(model: HMMRegimeModel, target: str | Path) -> None:
    """Pickle *model* to a filesystem path or ``s3://`` URI."""
    target_str = str(target)
    if _is_s3_uri(target_str):
        import boto3

        bucket, key = _split_s3_uri(target_str)
        body = pickle.dumps(model)
        client = boto3.client("s3")
        client.put_object(Bucket=bucket, Key=key, Body=body)
        return

    path = Path(target_str)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        pickle.dump(model, fh)


def load_model(source: str | Path) -> HMMRegimeModel:
    """Load a pickled :class:`HMMRegimeModel` from filesystem or S3."""
    source_str = str(source)
    if _is_s3_uri(source_str):
        import boto3

        bucket, key = _split_s3_uri(source_str)
        client = boto3.client("s3")
        response = client.get_object(Bucket=bucket, Key=key)
        body = response["Body"].read()
        loaded_s3: HMMRegimeModel = pickle.loads(
            io.BytesIO(body).read() if isinstance(body, bytes) else body
        )
        return loaded_s3

    with Path(source_str).open("rb") as fh:
        loaded_local: HMMRegimeModel = pickle.load(fh)
        return loaded_local


__all__ = [
    "REGIME_LABELS",
    "HMMRegimeConfig",
    "HMMRegimeModel",
    "_is_s3_uri",
    "_label_states_from_moments",
    "_split_s3_uri",
    "classify_regime",
    "classify_regime_proba",
    "fit_regime_model",
    "load_model",
    "save_model",
]
