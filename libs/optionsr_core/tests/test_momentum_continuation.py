"""Tests for the Momentum Continuation indicator."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import MomentumContinuation
from optionsr_core.indicators.momentum_continuation import MomentumContinuationParams

FIXTURE = Path(__file__).parent / "test_fixtures" / "spy_daily_momentum_continuation.csv"


class TestMomentumContinuationBasic:
    def test_returns_indicator_result(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = MomentumContinuation().compute(synthetic_uptrend_ohlcv)
        assert result.name == "Momentum Continuation"
        assert isinstance(result.values, pd.Series)
        assert result.values.dtype.name == "int8"
        assert set(result.values.unique()).issubset({-1, 0, 1})

    def test_values_aligned_to_input_index(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = MomentumContinuation().compute(synthetic_uptrend_ohlcv)
        pd.testing.assert_index_equal(result.values.index, synthetic_uptrend_ohlcv.index)

    def test_metadata_present(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = MomentumContinuation().compute(synthetic_uptrend_ohlcv)
        for key in ("bb_upper", "bb_lower", "macd_hist", "volume_avg20"):
            assert key in result.metadata, f"missing metadata key: {key}"
            assert isinstance(result.metadata[key], pd.Series)

    def test_validates_required_columns(self) -> None:
        bad = pd.DataFrame({"open": [1.0], "high": [1.0]})
        with pytest.raises(ValueError, match="missing required OHLCV columns"):
            MomentumContinuation().compute(bad)

    def test_chop_produces_few_signals(self, synthetic_chop_ohlcv: pd.DataFrame) -> None:
        result = MomentumContinuation().compute(synthetic_chop_ohlcv)
        # In pure chop, breakouts should be rare (no clean BB-extreme + volume
        # + MACD-aligned bars). Allow some — but they should be a small minority.
        signal_share = (result.values != 0).mean()
        assert signal_share < 0.15, f"chop produced too many signals: {signal_share}"

    def test_long_signal_fires_on_engineered_breakout(self) -> None:
        """Construct a deterministic bar where all three long conditions hold."""
        rng = np.random.default_rng(seed=0)
        n = 80
        # Slow drift up so the BB upper is well-defined.
        close = 100.0 + np.arange(n) * 0.05 + rng.normal(0.0, 0.1, size=n)
        # Then a clean BB-busting up-move on bar 60 with a volume surge.
        close[60:] = close[60:] + 5.0
        high = close + 0.2
        low = close - 0.2
        open_ = close - 0.1
        volume = np.full(n, 1_000_000.0)
        volume[60] = 5_000_000.0  # 5x prior SMA
        idx = pd.date_range("2024-01-01", periods=n, freq="B")
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
            index=idx,
        )
        result = MomentumContinuation().compute(df)
        # The bar at index 60 (or shortly after) should fire long.
        assert (result.values.iloc[60:65] == 1).any()

    def test_short_signal_fires_on_engineered_breakdown(self) -> None:
        rng = np.random.default_rng(seed=1)
        n = 80
        close = 100.0 - np.arange(n) * 0.05 + rng.normal(0.0, 0.1, size=n)
        close[60:] = close[60:] - 5.0
        high = close + 0.2
        low = close - 0.2
        open_ = close + 0.1
        volume = np.full(n, 1_000_000.0)
        volume[60] = 5_000_000.0
        idx = pd.date_range("2024-01-01", periods=n, freq="B")
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
            index=idx,
        )
        result = MomentumContinuation().compute(df)
        assert (result.values.iloc[60:65] == -1).any()

    def test_low_volume_blocks_signal(self) -> None:
        """A BB breakout with weak volume must NOT fire."""
        rng = np.random.default_rng(seed=2)
        n = 80
        close = 100.0 + np.arange(n) * 0.05 + rng.normal(0.0, 0.1, size=n)
        close[60:] = close[60:] + 5.0
        high = close + 0.2
        low = close - 0.2
        open_ = close - 0.1
        # Volume held flat — never exceeds 1.3x average.
        volume = np.full(n, 1_000_000.0)
        idx = pd.date_range("2024-01-01", periods=n, freq="B")
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
            index=idx,
        )
        result = MomentumContinuation().compute(df)
        assert (result.values.iloc[60:65] == 1).sum() == 0

    def test_warmup_bars_are_zero(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        # Before MACD slow EMA + signal EMA stabilizes, signals can't fire because
        # macd_hist is NaN; np.select with NaN comparisons should yield 0.
        result = MomentumContinuation().compute(synthetic_uptrend_ohlcv)
        assert (result.values.iloc[:20] == 0).all()

    def test_custom_params_propagate(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        custom = MomentumContinuationParams(volume_multiplier=2.0, bb_std=2.5)
        result = MomentumContinuation(custom).compute(synthetic_uptrend_ohlcv)
        assert result.params["volume_multiplier"] == 2.0
        assert result.params["bb_std"] == 2.5


class TestParityVsTOS:
    """Bar-by-bar parity test against TOS CSV export.

    Charles must export from ThinkOrSwim:
        Symbol: SPY
        Aggregation: Day
        Range: 2 years
        Columns: date, open, high, low, close, volume,
                 mc_signal (1 / -1 / 0)

    Save as ``libs/optionsr_core/tests/test_fixtures/spy_daily_momentum_continuation.csv``.

    Locked acceptance threshold: >99% bar-by-bar match on the signal column.
    """

    @pytest.mark.parity(
        indicator="momentum_continuation",
        source="libs/optionsr_core/src/optionsr_core/indicators/momentum_continuation.py",
        fixture="libs/optionsr_core/tests/test_fixtures/spy_daily_momentum_continuation.csv",
    )
    @pytest.mark.skipif(
        not FIXTURE.exists(),
        reason=f"TOS export fixture not present at {FIXTURE}",
    )
    def test_signal_matches_tos_export(self, request: pytest.FixtureRequest) -> None:
        df = pd.read_csv(FIXTURE, parse_dates=["date"]).set_index("date")
        result = MomentumContinuation().compute(df)
        warmup = 35
        ours = result.values.iloc[warmup:].astype(int)
        theirs = df["mc_signal"].iloc[warmup:].astype(int)
        match_rate = float((ours.values == theirs.values).mean())
        request.node._parity_rate = match_rate
        assert match_rate >= 0.99, (
            f"Momentum Continuation TOS parity below 99%: got {match_rate:.4f}. "
            f"Mismatches at indices: "
            f"{np.where(ours.values != theirs.values)[0][:10]}"
        )
