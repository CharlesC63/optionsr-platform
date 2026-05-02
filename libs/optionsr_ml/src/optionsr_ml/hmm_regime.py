"""HMM regime classifier — Regime Agent backend. Phase 2 implementation."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class HMMRegimeConfig:
    """HMM regime classifier config."""

    n_states: int = 4
    covariance_type: str = "full"
    n_iter: int = 200
    seed: int = 42


def fit_regime_model(features: pd.DataFrame, config: HMMRegimeConfig) -> object:
    """Fit a Gaussian HMM on a features DataFrame. Phase 2 implementation."""
    raise NotImplementedError("hmm_regime.fit_regime_model — Phase 2")


def classify_regime(model: object, features: pd.DataFrame) -> pd.Series:
    """Return per-bar regime classification."""
    raise NotImplementedError("hmm_regime.classify_regime — Phase 2")
