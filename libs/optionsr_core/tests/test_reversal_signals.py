"""Tests for the Reversal Signals indicator."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import ReversalSignals
from optionsr_core.indicators.reversal_signals import ReversalSignalsParams

FIXTURE = Path(__file__).parent / "test_fixtures" / "spy_daily_reversal_signals.csv"


class TestReversalSignalsBasic:
    def test_returns_indicator_result(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = ReversalSignals().compute(synthetic_uptrend_ohlcv)
        assert result.name == "Reversal Signals"
        assert isinstance(result.values, pd.Series)
        assert result.values.dtype.name == "int8"
        assert set(result.values.unique()).issubset({-1, 0, 1})

    def test_values_aligned_to_input_index(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = ReversalSignals().compute(synthetic_uptrend_ohlcv)
        pd.testing.assert_index_equal(result.values.index, synthetic_uptrend_ohlcv.index)

    def test_metadata_present(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = ReversalSignals().compute(synthetic_uptrend_ohlcv)
        assert "extreme_high_21" in result.metadata
        assert "extreme_low_21" in result.metadata
        assert isinstance(result.metadata["extreme_high_21"], pd.Series)

    def test_validates_required_columns(self) -> None:
        bad = pd.DataFrame({"open": [1.0], "high": [1.0]})
        with pytest.raises(ValueError, match="missing required OHLCV columns"):
            ReversalSignals().compute(bad)

    def test_warmup_bars_are_zero(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        # Before lookback bars, extreme_high/low are NaN so no signal can fire.
        result = ReversalSignals().compute(synthetic_uptrend_ohlcv)
        n = ReversalSignalsParams().lookback
        assert (result.values.iloc[: n - 1] == 0).all()

    def test_holb_short_signal_engineered(self) -> None:
        """Engineer a clean HOLB short reversal at bar 25."""
        n = 40
        # Slow drift up so bar 25's high will be the 21-bar max.
        close = np.linspace(100.0, 120.0, n)
        high = close + 0.2
        low = close - 0.2
        open_ = close - 0.05
        # On bar 25 force the HOLB pattern:
        #   high == 21-bar max (already true since uptrend monotone)
        #   open  > prev close
        #   close < open
        #   close <= prev high
        bar = 25
        prev_close = close[bar - 1]
        prev_high = high[bar - 1]
        # Open gaps up above prev close.
        open_[bar] = prev_close + 0.5
        # Bar prints the highest high so far.
        high[bar] = high[bar - 1] + 1.0
        # Closes below the open (red body) AND below prev high.
        close[bar] = prev_high - 0.1
        low[bar] = close[bar] - 0.05
        volume = np.full(n, 1_000_000.0)
        idx = pd.date_range("2024-01-01", periods=n, freq="B")
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
            index=idx,
        )
        result = ReversalSignals().compute(df)
        assert result.values.iloc[bar] == -1

    def test_lohb_long_signal_engineered(self) -> None:
        """Engineer a clean LOHB long reversal at bar 25."""
        n = 40
        close = np.linspace(120.0, 100.0, n)
        high = close + 0.2
        low = close - 0.2
        open_ = close + 0.05
        bar = 25
        prev_close = close[bar - 1]
        prev_low = low[bar - 1]
        # Open gaps down below prev close.
        open_[bar] = prev_close - 0.5
        # Bar prints the lowest low so far.
        low[bar] = low[bar - 1] - 1.0
        # Closes above the open (green body) AND above prev low.
        close[bar] = prev_low + 0.1
        high[bar] = close[bar] + 0.05
        volume = np.full(n, 1_000_000.0)
        idx = pd.date_range("2024-01-01", periods=n, freq="B")
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
            index=idx,
        )
        result = ReversalSignals().compute(df)
        assert result.values.iloc[bar] == 1

    def test_no_signal_when_not_at_extreme(self) -> None:
        """A red-body bar with gap-up open in the *middle* of a range is not a HOLB."""
        n = 40
        rng = np.random.default_rng(seed=7)
        # Sideways range.
        close = 100.0 + rng.normal(0.0, 0.3, size=n)
        high = close + 0.3
        low = close - 0.3
        open_ = close + rng.normal(0.0, 0.1, size=n)
        # Engineer a red-body gap-up on bar 25 but NOT at a 21-bar high.
        bar = 25
        # Set surrounding bars to have higher highs so bar 25 high is not the max.
        high[bar - 5] = 105.0
        open_[bar] = close[bar - 1] + 0.2
        high[bar] = open_[bar] + 0.1  # below 105
        close[bar] = open_[bar] - 0.5
        low[bar] = close[bar] - 0.05
        volume = np.full(n, 1_000_000.0)
        idx = pd.date_range("2024-01-01", periods=n, freq="B")
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
            index=idx,
        )
        result = ReversalSignals().compute(df)
        assert result.values.iloc[bar] == 0

    def test_custom_lookback_propagates(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        custom = ReversalSignalsParams(lookback=10)
        result = ReversalSignals(custom).compute(synthetic_uptrend_ohlcv)
        assert result.params["lookback"] == 10

    def test_long_and_short_are_mutually_exclusive(
        self, synthetic_chop_ohlcv: pd.DataFrame
    ) -> None:
        result = ReversalSignals().compute(synthetic_chop_ohlcv)
        # By construction np.select gives one value; just sanity check.
        assert set(result.values.unique()).issubset({-1, 0, 1})


class TestParityVsTOS:
    """Bar-by-bar parity test against TOS CSV export.

    Charles must export from ThinkOrSwim:
        Symbol: SPY
        Aggregation: Day
        Range: 2 years
        Columns: date, open, high, low, close, volume,
                 reversal_signal (1 / -1 / 0)

    Save as ``libs/optionsr_core/tests/test_fixtures/spy_daily_reversal_signals.csv``.

    Locked acceptance threshold: >99% bar-by-bar match on the signal column.
    """

    @pytest.mark.parity(
        indicator="reversal_signals",
        source="libs/optionsr_core/src/optionsr_core/indicators/reversal_signals.py",
        fixture="libs/optionsr_core/tests/test_fixtures/spy_daily_reversal_signals.csv",
    )
    @pytest.mark.skipif(
        not FIXTURE.exists(),
        reason=f"TOS export fixture not present at {FIXTURE}",
    )
    def test_signal_matches_tos_export(self, request: pytest.FixtureRequest) -> None:
        df = pd.read_csv(FIXTURE, parse_dates=["date"]).set_index("date")
        result = ReversalSignals().compute(df)
        warmup = 25
        ours = result.values.iloc[warmup:].astype(int)
        theirs = df["reversal_signal"].iloc[warmup:].astype(int)
        match_rate = float((ours.values == theirs.values).mean())
        request.node._parity_rate = match_rate
        assert match_rate >= 0.99, (
            f"Reversal Signals TOS parity below 99%: got {match_rate:.4f}. "
            f"Mismatches at indices: "
            f"{np.where(ours.values != theirs.values)[0][:10]}"
        )
