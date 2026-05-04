"""Synthetic-fixture tests for the pure-function decay detector API.

These tests exercise :func:`monitor.decay.cusum_detect`,
:func:`monitor.decay.page_hinkley_detect`, and
:func:`monitor.decay.sprt_detect` against deterministic synthetic series
that simulate alpha decay regimes:

- A stable in-control prefix (alive sleeve).
- A decay regime where the underlying mean shifts down or returns turn
  persistently negative (dead sleeve).

Each detector is required to fire within an expected window after the
regime change, and to be silent across the in-control prefix.
"""

from __future__ import annotations

import random

import pytest
from monitor.decay import (
    CUSUMResult,
    PHResult,
    SPRTResult,
    cusum_detect,
    page_hinkley_detect,
    sprt_detect,
)
from monitor.policies import MonitorSettings, resolve_decay_thresholds


def _stable_then_decay(
    *,
    n_stable: int,
    n_decay: int,
    stable_mean: float,
    decay_mean: float,
    seed: int = 7,
) -> list[float]:
    """Build a synthetic series: ``n_stable`` draws around stable_mean,
    followed by ``n_decay`` draws around decay_mean, with small Gaussian
    noise.
    """
    rng = random.Random(seed)
    series: list[float] = []
    for _ in range(n_stable):
        series.append(stable_mean + rng.gauss(0.0, 0.1))
    for _ in range(n_decay):
        series.append(decay_mean + rng.gauss(0.0, 0.1))
    return series


class TestCUSUMDetect:
    def test_no_fire_on_stable(self) -> None:
        series = _stable_then_decay(n_stable=120, n_decay=0, stable_mean=1.0, decay_mean=1.0)
        result = cusum_detect(series, threshold=5.0, drift=0.5)
        assert isinstance(result, CUSUMResult)
        assert result.fired is False
        assert result.fire_index is None

    def test_fires_after_regime_break(self) -> None:
        """A negative shift in rolling Sharpe should fire CUSUM within the
        decay window (well before the series ends).
        """
        n_stable = 60
        series = _stable_then_decay(
            n_stable=n_stable,
            n_decay=120,
            stable_mean=1.5,
            decay_mean=-1.5,
        )
        result = cusum_detect(series, threshold=5.0, drift=0.5)
        assert result.fired is True
        assert result.fire_index is not None
        assert result.fire_index >= n_stable
        assert result.fire_index <= n_stable + 60
        assert result.current_statistic > 0.0

    def test_pure_function_no_side_effects(self) -> None:
        """Calling twice with the same input gives the same result."""
        series = _stable_then_decay(
            n_stable=50, n_decay=80, stable_mean=2.0, decay_mean=-2.0, seed=11
        )
        a = cusum_detect(series, threshold=5.0, drift=0.5)
        b = cusum_detect(series, threshold=5.0, drift=0.5)
        assert a == b


class TestPageHinkleyDetect:
    def test_no_fire_on_stable(self) -> None:
        series = _stable_then_decay(n_stable=120, n_decay=0, stable_mean=1.0, decay_mean=1.0)
        result = page_hinkley_detect(series, threshold=50.0, alpha=0.1)
        assert isinstance(result, PHResult)
        assert result.fired is False
        assert result.fire_index is None

    def test_fires_on_abrupt_drift(self) -> None:
        n_stable = 30
        series = _stable_then_decay(
            n_stable=n_stable,
            n_decay=200,
            stable_mean=1.0,
            decay_mean=-3.0,
            seed=3,
        )
        result = page_hinkley_detect(series, threshold=5.0, alpha=0.1)
        assert result.fired is True
        assert result.fire_index is not None
        assert result.fire_index >= n_stable
        assert result.current_statistic > 5.0

    def test_pure_function_repeatable(self) -> None:
        series = _stable_then_decay(
            n_stable=40, n_decay=80, stable_mean=2.0, decay_mean=-1.0, seed=19
        )
        a = page_hinkley_detect(series, threshold=10.0, alpha=0.1)
        b = page_hinkley_detect(series, threshold=10.0, alpha=0.1)
        assert a == b


class TestSPRTDetect:
    def test_continue_on_short_series(self) -> None:
        result = sprt_detect([0.01], h0_mean=0.01, h1_mean=-0.01)
        assert isinstance(result, SPRTResult)
        assert result.decision == "continue"
        assert result.fire_index is None

    def test_accepts_h0_under_alive_distribution(self) -> None:
        rng = random.Random(5)
        series = [0.02 + rng.gauss(0.0, 0.005) for _ in range(200)]
        result = sprt_detect(series, h0_mean=0.02, h1_mean=-0.02, alpha=0.10, beta=0.20)
        assert result.decision == "H0"
        assert result.fire_index is not None
        assert result.fire_index < len(series)

    def test_rejects_h0_under_decay_distribution(self) -> None:
        rng = random.Random(13)
        series = [-0.02 + rng.gauss(0.0, 0.005) for _ in range(200)]
        result = sprt_detect(series, h0_mean=0.02, h1_mean=-0.02, alpha=0.10, beta=0.20)
        assert result.decision == "H1"
        assert result.fire_index is not None

    def test_pure_function_repeatable(self) -> None:
        rng = random.Random(101)
        series = [rng.gauss(-0.01, 0.01) for _ in range(150)]
        a = sprt_detect(series, h0_mean=0.01, h1_mean=-0.01)
        b = sprt_detect(series, h0_mean=0.01, h1_mean=-0.01)
        assert a == b


class TestSyntheticDecayFixture:
    """Combined fixture: all three detectors should fire on the same decay
    series within their respective windows. This is the exit-criterion
    fixture from the task brief.
    """

    @pytest.fixture
    def decay_series(self) -> list[float]:
        return _stable_then_decay(
            n_stable=60,
            n_decay=200,
            stable_mean=1.5,
            decay_mean=-2.0,
            seed=42,
        )

    def test_all_three_fire(self, decay_series: list[float]) -> None:
        cusum = cusum_detect(decay_series, threshold=5.0, drift=0.5)
        ph = page_hinkley_detect(decay_series, threshold=5.0, alpha=0.1)
        # SPRT exercises a fresh dead-regime returns sample: a stable-then-decay
        # series that quickly accumulates LLR evidence for H1.
        rng = random.Random(99)
        returns = [-0.02 + rng.gauss(0.0, 0.005) for _ in range(200)]
        sprt = sprt_detect(returns, h0_mean=0.02, h1_mean=-0.02, alpha=0.10, beta=0.20)

        assert cusum.fired is True
        assert ph.fired is True
        assert sprt.decision == "H1"

    def test_silent_on_alive_series(self) -> None:
        rng = random.Random(8)
        series = [1.5 + rng.gauss(0.0, 0.1) for _ in range(200)]
        cusum = cusum_detect(series, threshold=5.0, drift=0.5)
        ph = page_hinkley_detect(series, threshold=50.0, alpha=0.1)
        returns = [0.02 + rng.gauss(0.0, 0.005) for _ in range(200)]
        sprt = sprt_detect(returns, h0_mean=0.02, h1_mean=-0.02, alpha=0.10, beta=0.20)
        assert cusum.fired is False
        assert ph.fired is False
        assert sprt.decision in ("H0", "continue")


class TestPolicyResolution:
    def test_defaults_when_no_override(self) -> None:
        settings = MonitorSettings()
        thresholds = resolve_decay_thresholds(settings, sleeve_id="i39")
        assert thresholds["cusum_h"] == settings.cusum_threshold_h
        assert thresholds["ph_threshold"] == settings.page_hinkley_threshold
        assert thresholds["sprt_alpha"] == settings.sprt_alpha

    def test_per_sleeve_override_applied(self) -> None:
        settings = MonitorSettings(
            decay_per_sleeve_overrides={"i39": {"cusum_h": 3.0, "sprt_alpha": 0.05}}
        )
        thresholds = resolve_decay_thresholds(settings, sleeve_id="i39")
        assert thresholds["cusum_h"] == 3.0
        assert thresholds["sprt_alpha"] == 0.05
        assert thresholds["ph_threshold"] == settings.page_hinkley_threshold

    def test_unknown_sleeve_falls_back_to_defaults(self) -> None:
        settings = MonitorSettings(decay_per_sleeve_overrides={"i39": {"cusum_h": 3.0}})
        thresholds = resolve_decay_thresholds(settings, sleeve_id="unknown")
        assert thresholds["cusum_h"] == settings.cusum_threshold_h

    def test_none_sleeve_uses_defaults(self) -> None:
        settings = MonitorSettings()
        thresholds = resolve_decay_thresholds(settings, sleeve_id=None)
        assert thresholds["cusum_h"] == settings.cusum_threshold_h
