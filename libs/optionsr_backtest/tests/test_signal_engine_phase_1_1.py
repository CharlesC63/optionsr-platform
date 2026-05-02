"""Smoke tests for Phase 1.1 wiring in SignalEngine.

Verifies that EMA Fib Stack and B3-Ensemble fields are populated on
:class:`SignalState` per bar, with sensible defaults when input is too
short for the lookbacks.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from optionsr_backtest.signal_engine import SignalEngine, SignalState


def _make_bars(n: int, seed: int = 0) -> pd.DataFrame:
    """Generate n daily bars with a mild uptrend + noise."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-02", periods=n, freq="B")
    close = 100.0 + np.cumsum(rng.normal(0.05, 0.8, n))
    high = close + np.abs(rng.normal(0.5, 0.3, n))
    low = close - np.abs(rng.normal(0.5, 0.3, n))
    open_ = close + rng.normal(0.0, 0.3, n)
    vol = rng.integers(1_000_000, 5_000_000, n)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
        index=idx,
    )


def test_signal_state_has_phase_1_1_fields() -> None:
    """Every emitted SignalState carries the new Phase 1.1 fields."""
    df = _make_bars(300)
    eng = SignalEngine()
    states = eng.compute(df, symbol="TEST")
    assert len(states) == 300
    s: SignalState = states[-1]

    # Fib stack
    assert s.fib_stack_direction in {"bullish", "bearish", "neutral"}
    assert isinstance(s.fib_stack_aligned, bool)
    assert s.stack_timeframe == "1d"

    # B3-Ensemble
    assert s.b3_ensemble_score >= 0.0  # scored at this point
    assert 0.0 <= s.b3_iv_rank <= 1.0
    assert s.b3_sector_breadth >= 0.0
    assert isinstance(s.b3_signal_fired, bool)


def test_b3_disabled_returns_sentinel() -> None:
    """compute_b3=False suppresses B3 computation."""
    df = _make_bars(300)
    eng = SignalEngine(compute_b3=False)
    states = eng.compute(df, symbol="TEST")
    s = states[-1]
    assert s.b3_ensemble_score == -1.0
    assert s.b3_signal_fired is False


def test_custom_stack_timeframe() -> None:
    """stack_timeframe constructor arg propagates to every bar."""
    df = _make_bars(150)
    eng = SignalEngine(stack_timeframe="4h")
    states = eng.compute(df, symbol="TEST")
    assert all(s.stack_timeframe == "4h" for s in states)


def test_short_history_does_not_crash() -> None:
    """With < lookback bars, fib stack still emits a valid label.

    EMA-based stacks compute on partial data, so an early bar may report
    aligned == True. The engine must still emit valid label values.
    """
    df = _make_bars(20)  # too few for ema89
    eng = SignalEngine()
    states = eng.compute(df, symbol="TEST")
    early = states[5]
    assert early.fib_stack_direction in {"bullish", "bearish", "neutral"}
    assert isinstance(early.fib_stack_aligned, bool)


def test_phase_1_1_does_not_break_legacy_fields() -> None:
    """Existing fields remain populated alongside Phase 1.1 additions."""
    df = _make_bars(280)
    eng = SignalEngine()
    s = eng.compute(df, symbol="TEST")[-1]
    assert 0.0 <= s.confluence_score <= 1.0
    assert s.regime in {"trend_up", "trend_down", "chop", "vol_expansion"}
    assert isinstance(s.ema_stack_aligned, bool)
    assert "atr14" in s.extras
