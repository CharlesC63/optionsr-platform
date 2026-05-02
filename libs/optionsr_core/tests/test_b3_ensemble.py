"""Tests for B3-Ensemble indicator."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import (
    B3_DEFAULT_LOOKBACKS,
    DEFAULT_ENSEMBLE_THRESHOLD,
    DEFAULT_IV_RANK_CEILING,
    DEFAULT_SECTOR_BREADTH_FLOOR,
    B3Ensemble,
    B3Score,
)


@pytest.fixture
def trend_down_bars() -> pd.DataFrame:
    """200 bars of monotonically declining price + rising volume.

    This is the textbook B3 capitulation setup: price falling, volume
    surging — should produce a strong ensemble score.
    """
    n = 200
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    # Linear decline from 100 to 60 with small noise.
    rng = np.random.default_rng(42)
    price = np.linspace(100.0, 60.0, n) + rng.normal(0, 0.3, n)
    # Volume rising from 1000 to 5000 (capitulation pattern).
    vol = np.linspace(1000, 5000, n) + rng.normal(0, 100, n)
    return pd.DataFrame(
        {
            "open": price,
            "high": price * 1.005,
            "low": price * 0.995,
            "close": price,
            "volume": vol.clip(min=100),
        },
        index=idx,
    )


@pytest.fixture
def trend_up_bars() -> pd.DataFrame:
    """200 bars rising — should NOT fire B3."""
    n = 200
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    rng = np.random.default_rng(7)
    price = np.linspace(60.0, 100.0, n) + rng.normal(0, 0.3, n)
    vol = np.full(n, 1500.0) + rng.normal(0, 100, n)
    return pd.DataFrame(
        {
            "open": price,
            "high": price * 1.005,
            "low": price * 0.995,
            "close": price,
            "volume": vol.clip(min=100),
        },
        index=idx,
    )


def test_defaults_match_locks() -> None:
    """Locks 7, 8, 10 — verify the locked threshold values are wired."""
    assert DEFAULT_IV_RANK_CEILING == 0.85
    assert DEFAULT_SECTOR_BREADTH_FLOOR == 0.50
    assert DEFAULT_ENSEMBLE_THRESHOLD == 12.0


def test_default_lookbacks_match_lock_2() -> None:
    """Lock 2 (committed 915235d) — `b3_capitulation` ensemble lookbacks."""
    assert B3_DEFAULT_LOOKBACKS == (10, 20, 40, 60, 120)


def test_compute_returns_per_bar_score(trend_down_bars: pd.DataFrame) -> None:
    """compute() returns a B3Score for every input bar."""
    ind = B3Ensemble()
    out = ind.compute(trend_down_bars)
    assert len(out) == len(trend_down_bars)
    assert all(isinstance(s, B3Score) for s in out.values())


def test_score_higher_on_capitulation_than_uptrend(
    trend_down_bars: pd.DataFrame, trend_up_bars: pd.DataFrame
) -> None:
    """B3 should score MUCH higher on declining + high-volume tape."""
    ind = B3Ensemble()
    down_scores = list(ind.compute(trend_down_bars).values())
    up_scores = list(ind.compute(trend_up_bars).values())

    # Compare the last-bar ensemble scores (after warmup).
    down_final = down_scores[-1].ensemble_score
    up_final = up_scores[-1].ensemble_score

    assert down_final > up_final, (
        f"B3 score should be higher on capitulation than uptrend; "
        f"got down={down_final:.2f}, up={up_final:.2f}"
    )


def test_missing_columns_raises(trend_down_bars: pd.DataFrame) -> None:
    """compute() must reject DataFrames missing required columns."""
    bars = trend_down_bars.drop(columns=["volume"])
    ind = B3Ensemble()
    with pytest.raises(ValueError, match="missing columns"):
        ind.compute(bars)


def test_fires_requires_all_three_gates() -> None:
    """fires() returns True iff score >= threshold AND IV <= ceiling AND breadth >= floor."""
    ind = B3Ensemble()

    # All gates pass.
    s_pass = B3Score(
        ensemble_score=15.0,
        components_by_lookback={},
        gate_iv_rank=0.50,
        gate_sector_breadth=0.70,
    )
    assert ind.fires(s_pass) is True

    # Score too low.
    s_low_score = B3Score(
        ensemble_score=11.0,
        components_by_lookback={},
        gate_iv_rank=0.50,
        gate_sector_breadth=0.70,
    )
    assert ind.fires(s_low_score) is False

    # IV too high.
    s_iv_high = B3Score(
        ensemble_score=15.0,
        components_by_lookback={},
        gate_iv_rank=0.95,
        gate_sector_breadth=0.70,
    )
    assert ind.fires(s_iv_high) is False

    # Breadth too low.
    s_breadth_low = B3Score(
        ensemble_score=15.0,
        components_by_lookback={},
        gate_iv_rank=0.50,
        gate_sector_breadth=0.40,
    )
    assert ind.fires(s_breadth_low) is False


def test_components_present_per_lookback(trend_down_bars: pd.DataFrame) -> None:
    """Every lookback should have all 5 per-lookback components recorded."""
    ind = B3Ensemble()
    out = ind.compute(trend_down_bars)
    last = list(out.values())[-1]
    expected_components = {
        "trend_zscore",
        "persistence_count",
        "drawdown_depth",
        "volume_confirmation",
        "sector_breadth",
    }
    for lb in B3_DEFAULT_LOOKBACKS:
        assert lb in last.components_by_lookback
        assert set(last.components_by_lookback[lb].keys()) == expected_components


def test_iv_rank_neutral_when_iv_missing(trend_down_bars: pd.DataFrame) -> None:
    """When iv_atm not provided, gate_iv_rank should default to neutral 0.5."""
    ind = B3Ensemble()
    out = ind.compute(trend_down_bars)
    for s in out.values():
        assert s.gate_iv_rank == pytest.approx(0.5)


def test_custom_threshold_respected() -> None:
    """Custom ensemble_threshold should override default."""
    ind = B3Ensemble(ensemble_threshold=20.0)
    s = B3Score(
        ensemble_score=15.0,
        components_by_lookback={},
        gate_iv_rank=0.5,
        gate_sector_breadth=0.7,
    )
    assert ind.fires(s) is False  # 15 < 20

    ind2 = B3Ensemble(ensemble_threshold=10.0)
    assert ind2.fires(s) is True  # 15 >= 10
