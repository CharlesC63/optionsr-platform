"""HMM-backed classifier wrapper for the Regime Agent.

Mirrors the rules-based classifier interface (``classify_regime_label``)
so the agent can dispatch on a single ``classifier`` setting without any
other code path noticing which backend is live.

The HMM emits one of the canonical HMM regime labels
(``trend_up`` / ``trend_down`` / ``range`` / ``crash``); this wrapper
maps that into the agent's :class:`~regime.policies.RegimeLabel` four-band
schema.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from optionsr_ml.hmm_regime import (
    HMMRegimeModel,
    classify_regime,
)

from regime.classifiers import RegimeFeatures
from regime.policies import RegimeLabel

HMM_TO_REGIME_LABEL: dict[str, RegimeLabel] = {
    "trend_up": RegimeLabel.risk_on_low_vol,
    "range": RegimeLabel.risk_on_high_vol,
    "trend_down": RegimeLabel.risk_off,
    "crash": RegimeLabel.crisis,
}
"""Map HMM canonical labels to the agent's four-band :class:`RegimeLabel`."""


DEFAULT_FEATURE_MAP: dict[str, str] = {
    "spx_1min_return": "daily_return",
    "rv_20d": "rv_20d",
    "vix_spot": "vix_spot",
    "vix_term_slope": "vix_term_slope",
    "breadth_ratio": "breadth_ratio",
    "vvix_spot": "iv_rank_proxy",
}


@dataclass
class HMMClassifier:
    """Strategy-pattern wrapper exposing the rules classifier's interface."""

    model: HMMRegimeModel
    feature_map: dict[str, str] | None = None
    feature_means: dict[str, float] | None = None

    def _row_from_features(self, features: RegimeFeatures) -> pd.DataFrame:
        """Project a :class:`RegimeFeatures` snapshot into a one-row frame."""
        feature_map = self.feature_map or DEFAULT_FEATURE_MAP
        means = self.feature_means or {}
        row: dict[str, float] = {}
        col_to_attr = {col: attr for attr, col in feature_map.items()}

        for col in self.model.feature_columns:
            attr = col_to_attr.get(col)
            value: float | None = None
            if attr is not None:
                snapshot_value = getattr(features, attr, None)
                if snapshot_value is not None:
                    value = float(snapshot_value)
            if value is None:
                value = means.get(col, 0.0)
            row[col] = value

        return pd.DataFrame([row], columns=self.model.feature_columns)

    def classify(self, features: RegimeFeatures) -> RegimeLabel:
        """Return the four-band :class:`RegimeLabel` for *features*."""
        row = self._row_from_features(features)
        labels = classify_regime(self.model, row)
        if labels.empty:  # pragma: no cover - empty input prevented by construction
            return RegimeLabel.risk_on_high_vol
        hmm_label = str(labels.iloc[0])
        return HMM_TO_REGIME_LABEL.get(hmm_label, RegimeLabel.risk_on_high_vol)


def classify_regime_label_hmm(
    features: RegimeFeatures,
    classifier: HMMClassifier,
) -> RegimeLabel:
    """Free-function counterpart of :meth:`HMMClassifier.classify`."""
    return classifier.classify(features)


__all__ = [
    "DEFAULT_FEATURE_MAP",
    "HMM_TO_REGIME_LABEL",
    "HMMClassifier",
    "classify_regime_label_hmm",
]
