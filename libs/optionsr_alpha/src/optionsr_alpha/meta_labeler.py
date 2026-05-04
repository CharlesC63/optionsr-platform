"""Meta-labeling per AFML §3.6.

A meta-labeler is a *secondary* binary classifier that decides "trade or
skip" once the *primary* signal has already fired. The primary model
contributes the side; the meta-labeler contributes the size — a sample
the primary calls a long is either taken (1) or skipped (0).

The labels for the meta-classifier are derived from the triple-barrier
outcomes:

* If primary side aligns with the realized barrier label → 1 (take).
* Otherwise → 0 (skip).

Design notes
------------
* The meta-labeler intentionally only sees rows where the primary model
  fired (``primary_signal != 0``). We never train it on the rows the
  primary skipped.
* Sample weights from ``triple_barrier.sample_weights`` should be
  forwarded into ``fit`` — that is what gives meta-labeling its known
  edge over a single-stage model on overlapping label paths.
* The wrapped classifier is duck-typed: anything that exposes
  ``fit(X, y, sample_weight=...)`` and ``predict_proba(X)`` works
  (sklearn, xgboost via the sklearn API, lightgbm, etc.).
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

import numpy as np
import pandas as pd

__all__ = ["MetaLabeler", "build_meta_labels"]


@runtime_checkable
class _ProbaClassifier(Protocol):
    # sklearn classifier convention uses uppercase X
    def fit(self, X: Any, y: Any, sample_weight: Any | None = ...) -> Any: ...  # noqa: N803

    def predict_proba(self, X: Any) -> Any: ...  # noqa: N803


def build_meta_labels(
    primary_signal: pd.Series,
    bins: pd.Series,
) -> pd.Series:
    """Convert primary side + triple-barrier ``bin`` → meta-label (0/1).

    A meta-label of ``1`` means the primary signal's side agreed with
    the realized barrier label. A meta-label of ``0`` means the primary
    signal would have been a loser — the meta-labeler should learn to
    skip these.

    Rows where the primary signal is ``0`` are dropped (the meta-labeler
    never sees them).
    """
    if not primary_signal.index.equals(bins.index):
        primary_signal, bins = primary_signal.align(bins, join="inner")
    fired = primary_signal != 0
    primary = primary_signal[fired].astype(int)
    bins_fired = bins[fired].astype(int)
    agree = (np.sign(primary) == np.sign(bins_fired)) & (bins_fired != 0)
    return agree.astype(int)


class MetaLabeler:
    """AFML §3.6 meta-labeling wrapper.

    The class composes a *primary* signal with a *secondary* probability
    classifier. ``fit`` trains the secondary classifier on the rows
    where the primary fired, with optional triple-barrier sample
    weights. ``predict`` returns the primary side, gated by the
    secondary probability and a configurable threshold.

    Parameters
    ----------
    secondary
        Any classifier with sklearn-style ``fit(X, y, sample_weight=...)``
        and ``predict_proba(X)``.
    threshold
        Probability threshold for taking the trade. Below the
        threshold, ``predict`` returns 0.
    """

    def __init__(self, secondary: _ProbaClassifier, threshold: float = 0.5) -> None:
        if not 0.0 <= threshold <= 1.0:
            raise ValueError(f"threshold must be in [0, 1], got {threshold}")
        if not isinstance(secondary, _ProbaClassifier):
            raise TypeError(
                "secondary must implement fit(X, y, sample_weight=...) and predict_proba(X)"
            )
        self._secondary = secondary
        self._threshold = float(threshold)
        self._fitted = False

    @property
    def secondary(self) -> _ProbaClassifier:
        return self._secondary

    @property
    def threshold(self) -> float:
        return self._threshold

    @property
    def is_fitted(self) -> bool:
        return self._fitted

    def fit(
        self,
        features: pd.DataFrame,
        primary_signal: pd.Series,
        bins: pd.Series,
        sample_weight: pd.Series | None = None,
    ) -> MetaLabeler:
        """Train the secondary classifier on the rows where the primary fired."""
        if features.empty:
            raise ValueError("features must be non-empty")
        if not features.index.equals(primary_signal.index):
            raise ValueError("features and primary_signal must share an index")
        if not features.index.equals(bins.index):
            raise ValueError("features and bins must share an index")

        meta_labels = build_meta_labels(primary_signal, bins)
        if meta_labels.empty:
            raise ValueError("primary_signal never fired — nothing to train on")
        if meta_labels.nunique() < 2:
            raise ValueError(
                "meta labels are constant — secondary classifier needs at least one positive "
                "and one negative sample"
            )

        x_train = features.loc[meta_labels.index]
        y_train = meta_labels.to_numpy()

        weights: np.ndarray | None
        if sample_weight is not None:
            weights = sample_weight.reindex(meta_labels.index).fillna(0.0).to_numpy()
        else:
            weights = None

        self._secondary.fit(x_train, y_train, sample_weight=weights)
        self._fitted = True
        return self

    def _proba_take(self, features: pd.DataFrame) -> np.ndarray:
        proba = np.asarray(self._secondary.predict_proba(features))
        if proba.ndim != 2 or proba.shape[1] < 2:
            raise ValueError(f"unexpected predict_proba shape: {proba.shape}")
        classes = getattr(self._secondary, "classes_", np.array([0, 1]))
        try:
            pos_idx = int(np.where(classes == 1)[0][0])
        except IndexError as e:  # pragma: no cover — defensive
            raise ValueError("secondary classifier has no positive class (1)") from e
        return proba[:, pos_idx]

    def predict_proba_take(
        self,
        features: pd.DataFrame,
        primary_signal: pd.Series,
    ) -> pd.Series:
        """Probability that the meta-labeler would *take* each fired primary signal."""
        if not self._fitted:
            raise RuntimeError("MetaLabeler is not fitted")
        if not features.index.equals(primary_signal.index):
            raise ValueError("features and primary_signal must share an index")
        fired_idx = primary_signal[primary_signal != 0].index
        if len(fired_idx) == 0:
            return pd.Series(dtype=float, index=primary_signal.index)
        x = features.loc[fired_idx]
        p = self._proba_take(x)
        return pd.Series(p, index=fired_idx, name="proba_take")

    def predict(
        self,
        features: pd.DataFrame,
        primary_signal: pd.Series,
    ) -> pd.Series:
        """Return primary side gated by the secondary classifier.

        The output is the primary side (-1, 0, +1) where the meta-labeler
        predicts a take, and 0 elsewhere.
        """
        if not self._fitted:
            raise RuntimeError("MetaLabeler is not fitted")
        proba = self.predict_proba_take(features, primary_signal)
        out = pd.Series(0, index=primary_signal.index, dtype=int)
        take = proba >= self._threshold
        idx = take[take].index
        out.loc[idx] = primary_signal.loc[idx].astype(int)
        return out
