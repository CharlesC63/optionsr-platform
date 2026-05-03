"""Tests for the HMM-backed Regime classifier wrapper + agent dispatch."""

from __future__ import annotations

import datetime
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest
from optionsr_ml.hmm_regime import HMMRegimeConfig, fit_regime_model
from regime.agent import RegimeAgent
from regime.classifiers import RegimeFeatures
from regime.hmm_classifier import (
    DEFAULT_FEATURE_MAP,
    HMM_TO_REGIME_LABEL,
    HMMClassifier,
    classify_regime_label_hmm,
)
from regime.policies import ClassifierKind, RegimeLabel, RegimeSettings


def _build_synthetic_features(
    n: int = 1500,
    seed: int = 11,
) -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(seed)
    transition = np.array(
        [
            [0.92, 0.05, 0.02, 0.01],
            [0.06, 0.88, 0.05, 0.01],
            [0.04, 0.10, 0.84, 0.02],
            [0.05, 0.10, 0.20, 0.65],
        ]
    )
    label_order = ["trend_up", "range", "trend_down", "crash"]
    params = {
        "trend_up": (0.001, 0.008, 13.0),
        "range": (0.0001, 0.006, 16.0),
        "trend_down": (-0.001, 0.010, 22.0),
        "crash": (-0.004, 0.030, 45.0),
    }
    states = np.zeros(n, dtype=int)
    for t in range(1, n):
        states[t] = rng.choice(4, p=transition[states[t - 1]])
    daily_return = np.zeros(n)
    rv_20d = np.zeros(n)
    vix_spot = np.zeros(n)
    for t, s in enumerate(states):
        mu, sigma, vix = params[label_order[s]]
        daily_return[t] = rng.normal(mu, sigma)
        rv_20d[t] = max(1e-4, sigma * 16.0 + rng.normal(0.0, 0.005))
        vix_spot[t] = max(8.0, vix + rng.normal(0.0, 1.0))
    features = pd.DataFrame(
        {"daily_return": daily_return, "rv_20d": rv_20d, "vix_spot": vix_spot}
    )
    true_labels = pd.Series([label_order[s] for s in states], name="true_label")
    return features, true_labels


@pytest.fixture(scope="module")
def fitted_model() -> Any:
    features, _ = _build_synthetic_features()
    return fit_regime_model(features, HMMRegimeConfig(seed=11))


@pytest.fixture()
def hmm_classifier(fitted_model: Any) -> HMMClassifier:
    return HMMClassifier(
        model=fitted_model,
        feature_map={
            "spx_1min_return": "daily_return",
            "rv_20d": "rv_20d",
            "vix_spot": "vix_spot",
        },
    )


# ---------------------------------------------------------------------------
# Static contract
# ---------------------------------------------------------------------------


class TestHMMToRegimeMap:
    def test_total_mapping(self) -> None:
        assert HMM_TO_REGIME_LABEL["trend_up"] is RegimeLabel.risk_on_low_vol
        assert HMM_TO_REGIME_LABEL["range"] is RegimeLabel.risk_on_high_vol
        assert HMM_TO_REGIME_LABEL["trend_down"] is RegimeLabel.risk_off
        assert HMM_TO_REGIME_LABEL["crash"] is RegimeLabel.crisis

    def test_default_feature_map_contents(self) -> None:
        assert DEFAULT_FEATURE_MAP["spx_1min_return"] == "daily_return"
        assert DEFAULT_FEATURE_MAP["rv_20d"] == "rv_20d"
        assert DEFAULT_FEATURE_MAP["vix_spot"] == "vix_spot"


# ---------------------------------------------------------------------------
# HMMClassifier projection + classify
# ---------------------------------------------------------------------------


class TestHMMClassifierProjection:
    def test_row_from_features_uses_model_columns(
        self,
        hmm_classifier: HMMClassifier,
    ) -> None:
        snap = RegimeFeatures(spx_1min_return=0.001, rv_20d=0.13, vix_spot=12.0)
        row = hmm_classifier._row_from_features(snap)
        assert list(row.columns) == hmm_classifier.model.feature_columns
        assert row.shape == (1, len(hmm_classifier.model.feature_columns))
        assert row.iloc[0]["daily_return"] == pytest.approx(0.001)
        assert row.iloc[0]["vix_spot"] == pytest.approx(12.0)

    def test_missing_features_imputed_to_zero(
        self,
        hmm_classifier: HMMClassifier,
    ) -> None:
        snap = RegimeFeatures()
        row = hmm_classifier._row_from_features(snap)
        assert (row.to_numpy() == 0.0).all()

    def test_missing_feature_uses_supplied_mean(
        self,
        fitted_model: Any,
    ) -> None:
        clf = HMMClassifier(
            model=fitted_model,
            feature_map={
                "spx_1min_return": "daily_return",
                "rv_20d": "rv_20d",
                "vix_spot": "vix_spot",
            },
            feature_means={"vix_spot": 17.5, "rv_20d": 0.12, "daily_return": 0.0},
        )
        snap = RegimeFeatures(spx_1min_return=0.0005)
        row = clf._row_from_features(snap)
        assert row.iloc[0]["vix_spot"] == pytest.approx(17.5)
        assert row.iloc[0]["rv_20d"] == pytest.approx(0.12)


class TestHMMClassifierClassify:
    def test_classify_returns_regime_label(
        self,
        hmm_classifier: HMMClassifier,
    ) -> None:
        snap = RegimeFeatures(spx_1min_return=0.0011, rv_20d=0.13, vix_spot=13.0)
        out = hmm_classifier.classify(snap)
        assert isinstance(out, RegimeLabel)

    def test_extreme_features_return_valid_label(
        self,
        hmm_classifier: HMMClassifier,
    ) -> None:
        # Single-row HMM inference has no smoothing context; we only
        # assert a valid four-band label is returned.
        snap = RegimeFeatures(spx_1min_return=-0.05, rv_20d=0.55, vix_spot=55.0)
        out = hmm_classifier.classify(snap)
        assert isinstance(out, RegimeLabel)

    def test_calm_features_return_valid_label(
        self,
        hmm_classifier: HMMClassifier,
    ) -> None:
        snap = RegimeFeatures(spx_1min_return=0.0011, rv_20d=0.10, vix_spot=12.0)
        out = hmm_classifier.classify(snap)
        assert isinstance(out, RegimeLabel)

    def test_free_function_matches_method(
        self,
        hmm_classifier: HMMClassifier,
    ) -> None:
        snap = RegimeFeatures(spx_1min_return=0.0008, rv_20d=0.11, vix_spot=14.0)
        assert classify_regime_label_hmm(snap, hmm_classifier) == hmm_classifier.classify(snap)


# ---------------------------------------------------------------------------
# Agent dispatch
# ---------------------------------------------------------------------------


def _settings_with(**overrides: Any) -> RegimeSettings:
    return RegimeSettings(**overrides)


class TestAgentDispatch:
    def test_default_classifier_is_rules(
        self,
        regime_agent: RegimeAgent,
    ) -> None:
        assert regime_agent.settings.classifier is ClassifierKind.rules

    def test_dispatch_rules_returns_rules_label(
        self,
        regime_agent: RegimeAgent,
    ) -> None:
        snap = RegimeFeatures(vix_spot=14.0, breadth_ratio=1.2, vix_term_slope=2.0)
        out = regime_agent._dispatch_classifier(snap)
        assert isinstance(out, RegimeLabel)

    def test_dispatch_hmm_falls_back_when_no_model(
        self,
        regime_agent: RegimeAgent,
    ) -> None:
        regime_agent.settings = _settings_with(classifier="hmm")
        snap = RegimeFeatures(vix_spot=14.0, breadth_ratio=1.2, vix_term_slope=2.0)
        out = regime_agent._dispatch_classifier(snap)
        assert isinstance(out, RegimeLabel)

    def test_dispatch_hmm_uses_model_when_present(
        self,
        regime_agent: RegimeAgent,
        hmm_classifier: HMMClassifier,
    ) -> None:
        regime_agent.settings = _settings_with(classifier="hmm")
        regime_agent.set_hmm_classifier_for_testing(hmm_classifier)
        snap = RegimeFeatures(spx_1min_return=0.001, rv_20d=0.10, vix_spot=12.0)
        out = regime_agent._dispatch_classifier(snap)
        assert isinstance(out, RegimeLabel)

    def test_dispatch_ensemble_picks_more_severe(
        self,
        regime_agent: RegimeAgent,
    ) -> None:
        fake = MagicMock(spec=HMMClassifier)
        fake.classify.return_value = RegimeLabel.crisis
        regime_agent.settings = _settings_with(classifier="ensemble")
        regime_agent.set_hmm_classifier_for_testing(fake)
        snap = RegimeFeatures(vix_spot=14.0, breadth_ratio=1.2, vix_term_slope=2.0)
        out = regime_agent._dispatch_classifier(snap)
        assert out is RegimeLabel.crisis

    def test_dispatch_ensemble_keeps_rules_when_hmm_less_severe(
        self,
        regime_agent: RegimeAgent,
    ) -> None:
        fake = MagicMock(spec=HMMClassifier)
        fake.classify.return_value = RegimeLabel.risk_on_low_vol
        regime_agent.settings = _settings_with(classifier="ensemble")
        regime_agent.set_hmm_classifier_for_testing(fake)
        snap = RegimeFeatures(vix_spot=30.0, breadth_ratio=0.4)
        out = regime_agent._dispatch_classifier(snap)
        assert out is RegimeLabel.risk_off

    def test_dispatch_ensemble_returns_label_when_agree(
        self,
        regime_agent: RegimeAgent,
    ) -> None:
        fake = MagicMock(spec=HMMClassifier)
        fake.classify.return_value = RegimeLabel.risk_on_low_vol
        regime_agent.settings = _settings_with(classifier="ensemble")
        regime_agent.set_hmm_classifier_for_testing(fake)
        snap = RegimeFeatures(vix_spot=12.0, breadth_ratio=1.5, vix_term_slope=2.0)
        out = regime_agent._dispatch_classifier(snap)
        assert out is RegimeLabel.risk_on_low_vol


# ---------------------------------------------------------------------------
# End-to-end classify_and_emit with HMM
# ---------------------------------------------------------------------------


class TestClassifyAndEmitWithHMM:
    @pytest.mark.asyncio
    async def test_classify_and_emit_with_hmm(
        self,
        regime_agent: RegimeAgent,
        hmm_classifier: HMMClassifier,
    ) -> None:
        regime_agent.settings = _settings_with(classifier="hmm")
        regime_agent.set_hmm_classifier_for_testing(hmm_classifier)
        snap = RegimeFeatures(
            spx_1min_return=0.001,
            rv_20d=0.10,
            vix_spot=12.0,
            breadth_ratio=1.3,
            vix_term_slope=1.5,
        )
        payload = await regime_agent.classify_and_emit(
            now=datetime.datetime(2025, 6, 1, 14, 30, tzinfo=datetime.UTC),
            features=snap,
        )
        assert payload["regime_label"] in {label.value for label in RegimeLabel}
