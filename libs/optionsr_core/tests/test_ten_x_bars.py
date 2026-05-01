"""Tests for the 10x Bars indicator.

Two layers of validation:

1. Synthetic-data sanity tests (run in CI). Uptrend should classify long,
   downtrend should classify short, chop should classify neutral.
2. Parity test against the TOS CSV export. Fixture is a manual deliverable
   from Charles. The test is skipped when the fixture is absent so CI does
   not break before the export is provided.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import TenXBars
from optionsr_core.indicators.ten_x_bars import TenXBarsParams, compute_dmi_adx

FIXTURE = Path(__file__).parent / "test_fixtures" / "spy_daily_2years.csv"


class TestTenXBarsBasic:
    def test_returns_indicator_result(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = TenXBars().compute(synthetic_uptrend_ohlcv)
        assert result.name == "10x Bars"
        assert isinstance(result.values, pd.Series)
        assert result.values.dtype.name == "int8"
        assert set(result.values.unique()).issubset({-1, 0, 1})

    def test_values_aligned_to_input_index(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = TenXBars().compute(synthetic_uptrend_ohlcv)
        pd.testing.assert_index_equal(result.values.index, synthetic_uptrend_ohlcv.index)

    def test_metadata_contains_dmi_series(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = TenXBars().compute(synthetic_uptrend_ohlcv)
        for key in ("adx", "plus_di", "minus_di", "volume_strength", "p_vol"):
            assert key in result.metadata, f"missing metadata key: {key}"

    def test_uptrend_classifies_mostly_long(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = TenXBars().compute(synthetic_uptrend_ohlcv)
        # Skip the warmup window where ADX is undefined.
        steady = result.values.iloc[40:]
        long_share = (steady == 1).mean()
        short_share = (steady == -1).mean()
        assert long_share > 0.5, f"uptrend long share too low: {long_share}"
        assert short_share < 0.05, f"uptrend should not classify short: {short_share}"

    def test_downtrend_classifies_mostly_short(
        self, synthetic_downtrend_ohlcv: pd.DataFrame
    ) -> None:
        result = TenXBars().compute(synthetic_downtrend_ohlcv)
        steady = result.values.iloc[40:]
        short_share = (steady == -1).mean()
        long_share = (steady == 1).mean()
        assert short_share > 0.5, f"downtrend short share too low: {short_share}"
        assert long_share < 0.05, f"downtrend should not classify long: {long_share}"

    def test_chop_classifies_mostly_neutral(self, synthetic_chop_ohlcv: pd.DataFrame) -> None:
        result = TenXBars().compute(synthetic_chop_ohlcv)
        steady = result.values.iloc[40:]
        neutral_share = (steady == 0).mean()
        assert neutral_share > 0.5, f"chop neutral share too low: {neutral_share}"

    def test_validates_required_columns(self) -> None:
        bad = pd.DataFrame({"open": [1.0], "high": [1.0]})
        with pytest.raises(ValueError, match="missing required OHLCV columns"):
            TenXBars().compute(bad)

    def test_volume_strength_threshold(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        df = synthetic_uptrend_ohlcv.copy()
        # Force a clear volume spike on bar 50 (after the SMA window).
        df.loc[df.index[50], "volume"] = df["volume"].iloc[:50].mean() * 3.0
        result = TenXBars().compute(df)
        vol = result.metadata["volume_strength"]
        assert isinstance(vol, pd.Series)
        assert vol.dtype == bool
        assert bool(vol.iloc[50]) is True

    def test_custom_params_propagate(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        custom = TenXBarsParams(adx_period=7, adx_threshold=15.0)
        result = TenXBars(custom).compute(synthetic_uptrend_ohlcv)
        assert result.params["adx_period"] == 7
        assert result.params["adx_threshold"] == 15.0


class TestDMIAdxMath:
    def test_di_in_zero_to_one_hundred(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        plus_di, minus_di, adx = compute_dmi_adx(synthetic_uptrend_ohlcv, period=14)
        for s in (plus_di, minus_di, adx):
            valid = s.dropna()
            assert (valid >= 0).all()
            assert (valid <= 100).all()

    def test_uptrend_plus_di_dominates(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        plus_di, minus_di, _ = compute_dmi_adx(synthetic_uptrend_ohlcv, period=14)
        plus_mean = plus_di.iloc[40:].mean()
        minus_mean = minus_di.iloc[40:].mean()
        assert plus_mean > minus_mean


class TestParityVsTOS:
    """Bar-by-bar parity test against TOS CSV export.

    Charles must export from ThinkOrSwim:
        Symbol: SPY
        Aggregation: Day
        Range: 2 years
        Columns: date, open, high, low, close, volume,
                 ten_x_state (1/-1/0), ten_x_volume_strength (bool)

    Save as ``libs/optionsr_core/tests/test_fixtures/spy_daily_2years.csv``.

    Locked acceptance threshold: >99% bar-by-bar match on the state column.
    """

    @pytest.mark.parity(
        indicator="ten_x_bars",
        source="libs/optionsr_core/src/optionsr_core/indicators/ten_x_bars.py",
        fixture="libs/optionsr_core/tests/test_fixtures/spy_daily_2years.csv",
    )
    @pytest.mark.skipif(
        not FIXTURE.exists(),
        reason=f"TOS export fixture not present at {FIXTURE}",
    )
    def test_ten_x_state_matches_tos_export(self, request: pytest.FixtureRequest) -> None:
        df = pd.read_csv(FIXTURE, parse_dates=["date"]).set_index("date")
        result = TenXBars().compute(df)
        # Exclude the ADX warmup window.
        warmup = 30
        ours = result.values.iloc[warmup:].astype(int)
        theirs = df["ten_x_state"].iloc[warmup:].astype(int)
        match_rate = float((ours.values == theirs.values).mean())
        # Stash the parity rate so the conftest plugin can record it.
        request.node._parity_rate = match_rate
        assert match_rate >= 0.99, (
            f"10x Bars TOS parity below 99%: got {match_rate:.4f}. "
            f"Mismatches at indices: "
            f"{np.where(ours.values != theirs.values)[0][:10]}"
        )
