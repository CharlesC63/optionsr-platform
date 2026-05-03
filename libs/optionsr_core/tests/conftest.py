"""Shared pytest fixtures for optionsr-core tests."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

FIXTURE_DIR = Path(__file__).parent / "test_fixtures"


@pytest.fixture
def synthetic_uptrend_ohlcv() -> pd.DataFrame:
    """100 bars of a clean uptrend — should produce DI+ > DI- with high ADX."""
    rng = np.random.default_rng(seed=42)
    n = 100
    base = np.linspace(100.0, 130.0, n)
    noise = rng.normal(0.0, 0.3, size=n)
    close = base + noise
    high = close + rng.uniform(0.2, 0.8, size=n)
    low = close - rng.uniform(0.2, 0.8, size=n)
    open_ = close - rng.normal(0.0, 0.2, size=n)
    volume = rng.integers(1_000_000, 2_000_000, size=n).astype(float)
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )


@pytest.fixture
def synthetic_downtrend_ohlcv() -> pd.DataFrame:
    """100 bars of a clean downtrend — should produce DI- > DI+ with high ADX."""
    rng = np.random.default_rng(seed=43)
    n = 100
    base = np.linspace(130.0, 100.0, n)
    noise = rng.normal(0.0, 0.3, size=n)
    close = base + noise
    high = close + rng.uniform(0.2, 0.8, size=n)
    low = close - rng.uniform(0.2, 0.8, size=n)
    open_ = close + rng.normal(0.0, 0.2, size=n)
    volume = rng.integers(1_000_000, 2_000_000, size=n).astype(float)
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )


@pytest.fixture
def synthetic_chop_ohlcv() -> pd.DataFrame:
    """100 bars of choppy sideways action — ADX should stay below 20."""
    rng = np.random.default_rng(seed=44)
    n = 100
    close = 100.0 + rng.normal(0.0, 0.5, size=n).cumsum() * 0.1
    high = close + rng.uniform(0.1, 0.4, size=n)
    low = close - rng.uniform(0.1, 0.4, size=n)
    open_ = close + rng.normal(0.0, 0.1, size=n)
    volume = rng.integers(800_000, 1_200_000, size=n).astype(float)
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )
