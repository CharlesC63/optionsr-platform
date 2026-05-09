"""Tests for the strict EMA Fibonacci Stack indicator."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import FIB_LOOKBACKS, EmaFibStack


def test_lookbacks_match_fibonacci() -> None:
    """The Fib stack must use the canonical 8/13/21/34/55/89 set."""
    assert FIB_LOOKBACKS == (8, 13, 21, 34, 55, 89)


def test_bull_aligned_on_strong_uptrend() -> None:
    """Long uptrend should produce bull stack at the latest bar."""
    n = 300
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    price = np.linspace(50.0, 150.0, n)
    bars = pd.DataFrame({"close": price}, index=idx)

    ind = EmaFibStack()
    stacks = ind.compute(bars)
    last = list(stacks.values())[-1]

    assert last.bull_aligned is True
    assert last.all_rising is True
    assert last.state == "bull"


def test_bear_aligned_on_strong_downtrend() -> None:
    """Long downtrend should produce bear stack at the latest bar."""
    n = 300
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    price = np.linspace(150.0, 50.0, n)
    bars = pd.DataFrame({"close": price}, index=idx)

    ind = EmaFibStack()
    stacks = ind.compute(bars)
    last = list(stacks.values())[-1]

    assert last.bear_aligned is True
    assert last.all_falling is True
    assert last.state == "bear"


def test_chop_produces_mixed_or_none() -> None:
    """Random chop should not produce clean bull or bear states."""
    rng = np.random.default_rng(42)
    n = 300
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    # Mean-reverting random walk.
    price = 100.0 + rng.normal(0, 1, n).cumsum() * 0.1
    bars = pd.DataFrame({"close": price}, index=idx)

    ind = EmaFibStack()
    stacks = ind.compute(bars)
    states = [s.state for s in stacks.values()]
    # Random chop: most bars should NOT be cleanly bull or bear.
    bull_pct = states.count("bull") / len(states)
    bear_pct = states.count("bear") / len(states)
    assert bull_pct < 0.30
    assert bear_pct < 0.30


def test_missing_close_raises() -> None:
    """compute() must reject DataFrames missing the close column."""
    bars = pd.DataFrame({"high": [1, 2, 3], "low": [0.5, 1.5, 2.5]})
    ind = EmaFibStack()
    with pytest.raises(ValueError, match="missing 'close'"):
        ind.compute(bars)


def test_emas_all_present() -> None:
    """Every output FibStack must include all 6 EMAs."""
    n = 200
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    bars = pd.DataFrame({"close": np.linspace(50.0, 100.0, n)}, index=idx)
    ind = EmaFibStack()
    stacks = ind.compute(bars)
    last = list(stacks.values())[-1]
    assert set(last.emas.keys()) == set(FIB_LOOKBACKS)
    assert all(isinstance(v, float) for v in last.emas.values())


def test_state_literal_values() -> None:
    """State must always be one of the four literal values."""
    n = 300
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    rng = np.random.default_rng(7)
    price = 100.0 + rng.normal(0, 1, n).cumsum() * 0.5
    bars = pd.DataFrame({"close": price}, index=idx)

    ind = EmaFibStack()
    stacks = ind.compute(bars)
    valid_states = {"bull", "bear", "mixed", "none"}
    for s in stacks.values():
        assert s.state in valid_states


def test_custom_lookbacks_respected() -> None:
    """Non-Fib lookbacks should work too (general API)."""
    n = 100
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    bars = pd.DataFrame({"close": np.linspace(50.0, 100.0, n)}, index=idx)
    ind = EmaFibStack(lookbacks=(5, 10, 20))
    stacks = ind.compute(bars)
    last = list(stacks.values())[-1]
    assert set(last.emas.keys()) == {5, 10, 20}
