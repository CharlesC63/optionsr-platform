"""Shared fixtures for the alpha-mining test suite."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


@pytest.fixture()
def daily_index() -> pd.DatetimeIndex:
    return pd.bdate_range("2024-01-02", periods=300, freq="B")


@pytest.fixture()
def ohlcv(daily_index: pd.DatetimeIndex) -> pd.DataFrame:
    rng = np.random.default_rng(42)
    n = len(daily_index)
    log_returns = rng.normal(0.0005, 0.012, size=n)
    close = 100.0 * np.exp(np.cumsum(log_returns))
    open_ = close * (1.0 + rng.normal(0.0, 0.002, size=n))
    high = np.maximum(open_, close) * (1.0 + np.abs(rng.normal(0.0, 0.004, size=n)))
    low = np.minimum(open_, close) * (1.0 - np.abs(rng.normal(0.0, 0.004, size=n)))
    volume = rng.integers(1_000_000, 5_000_000, size=n).astype(float)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=daily_index,
    )
