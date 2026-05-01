"""Tests for the Quant Pivots indicator.

Two layers of validation:

1. Synthetic-data sanity tests (run in CI). Verifies level ordering,
   shape, NaN handling, and parameter propagation.
2. Parity test against the TOS CSV export. Skipped when fixture is absent.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import QuantPivots
from optionsr_core.indicators.quant_pivots import QuantPivotsParams

FIXTURE = Path(__file__).parent / "test_fixtures" / "spy_daily_quant_pivots.csv"


class TestQuantPivotsBasic:
    def test_returns_indicator_result(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = QuantPivots().compute(synthetic_uptrend_ohlcv)
        assert result.name == "Quant Pivots"
        assert isinstance(result.values, pd.Series)

    def test_values_aligned_to_input_index(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = QuantPivots().compute(synthetic_uptrend_ohlcv)
        pd.testing.assert_index_equal(result.values.index, synthetic_uptrend_ohlcv.index)

    def test_metadata_contains_pivot_levels(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = QuantPivots().compute(synthetic_uptrend_ohlcv)
        for key in (
            "h1",
            "h2",
            "l1",
            "l2",
            "period_open",
            "ave_up",
            "up_sd",
            "ave_down",
            "down_sd",
        ):
            assert key in result.metadata, f"missing metadata key: {key}"
            assert isinstance(result.metadata[key], pd.Series)

    def test_level_ordering_l2_below_l1_below_open_below_h1_below_h2(
        self, synthetic_uptrend_ohlcv: pd.DataFrame
    ) -> None:
        result = QuantPivots().compute(synthetic_uptrend_ohlcv)
        h1 = result.metadata["h1"].dropna()
        h2 = result.metadata["h2"].dropna()
        l1 = result.metadata["l1"].dropna()
        l2 = result.metadata["l2"].dropna()
        po = result.metadata["period_open"].loc[h2.index]
        # H2 >= H1 >= period_open >= L1 >= L2 by construction (positive
        # SDs, non-negative average moves on a clean uptrend).
        assert (h2 >= h1).all()
        assert (h1 >= po).all()
        assert (po >= l1).all()
        assert (l1 >= l2).all()

    def test_warmup_window_is_nan(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = QuantPivots().compute(synthetic_uptrend_ohlcv)
        # First (calculation_period) bars cannot have a rolling stat —
        # the [1] lookback shifts the source by one, so the first valid
        # bar is at index calculation_period (30) inclusive.
        period = QuantPivotsParams().calculation_period
        assert result.metadata["h1"].iloc[:period].isna().all()

    def test_validates_required_columns(self) -> None:
        bad = pd.DataFrame({"open": [1.0], "high": [1.0]})
        with pytest.raises(ValueError, match="missing required OHLCV columns"):
            QuantPivots().compute(bad)

    def test_custom_params_propagate(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        custom = QuantPivotsParams(calculation_period=10, h2_l2_sd=2.0)
        result = QuantPivots(custom).compute(synthetic_uptrend_ohlcv)
        assert result.params["calculation_period"] == 10
        assert result.params["h2_l2_sd"] == 2.0
        # With sd_mult=2.0, H2 should sit further from H1 than at default.
        result_default = QuantPivots().compute(synthetic_uptrend_ohlcv)
        gap_default = (result_default.metadata["h2"] - result_default.metadata["h1"]).dropna()
        # Recompute with same calculation_period to isolate sd effect.
        result_sd = QuantPivots(QuantPivotsParams(h2_l2_sd=2.0)).compute(synthetic_uptrend_ohlcv)
        gap_sd = (result_sd.metadata["h2"] - result_sd.metadata["h1"]).dropna()
        assert gap_sd.mean() > gap_default.mean()

    def test_zero_sd_collapses_h2_to_h1(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        custom = QuantPivotsParams(h2_l2_sd=0.0)
        result = QuantPivots(custom).compute(synthetic_uptrend_ohlcv)
        h1 = result.metadata["h1"].dropna()
        h2 = result.metadata["h2"].dropna()
        common = h1.index.intersection(h2.index)
        # h2_l2_sd only scales the upper-side SD; the lower-side L2/L1
        # gap is independent. So with sd=0 we expect H2 == H1.
        np.testing.assert_allclose(h2.loc[common].values, h1.loc[common].values)

    def test_period_open_equals_current_open(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = QuantPivots().compute(synthetic_uptrend_ohlcv)
        np.testing.assert_array_equal(
            result.metadata["period_open"].values,
            synthetic_uptrend_ohlcv["open"].values,
        )

    def test_no_lookahead_bias(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        # Perturbing today's high/low/close MUST NOT change today's H1/H2/L1/L2,
        # because the rolling stats use only PRIOR bars.
        df = synthetic_uptrend_ohlcv.copy()
        result_a = QuantPivots().compute(df)

        df_perturbed = df.copy()
        last_idx = df_perturbed.index[-1]
        df_perturbed.loc[last_idx, "high"] = df.loc[last_idx, "high"] * 5.0
        df_perturbed.loc[last_idx, "low"] = df.loc[last_idx, "low"] * 0.2
        df_perturbed.loc[last_idx, "close"] = df.loc[last_idx, "close"] * 2.0
        result_b = QuantPivots().compute(df_perturbed)

        # Last bar's pivots should be unchanged (period_open uses today's
        # open which was not perturbed; rolling stats use only prior bars).
        for key in ("h1", "h2", "l1", "l2"):
            a = result_a.metadata[key].iloc[-1]
            b = result_b.metadata[key].iloc[-1]
            np.testing.assert_allclose(a, b)


class TestParityVsTOS:
    """Bar-by-bar parity test against TOS CSV export.

    Charles must export from ThinkOrSwim:
        Symbol: SPY
        Aggregation: Day
        Range: 2 years (must include >=30 prior bars for warmup)
        Columns: date, open, high, low, close, volume,
                 quant_h1, quant_h2, quant_l1, quant_l2

    Save as ``libs/optionsr_core/tests/test_fixtures/spy_daily_quant_pivots.csv``.

    Locked acceptance threshold: max relative error <0.5% across all four
    levels (excluding the calculation_period warmup window).
    """

    @pytest.mark.parity(
        indicator="quant_pivots",
        source="libs/optionsr_core/src/optionsr_core/indicators/quant_pivots.py",
        fixture="libs/optionsr_core/tests/test_fixtures/spy_daily_quant_pivots.csv",
    )
    @pytest.mark.skipif(
        not FIXTURE.exists(),
        reason=f"TOS export fixture not present at {FIXTURE}",
    )
    def test_quant_pivots_match_tos_export(self, request: pytest.FixtureRequest) -> None:
        df = pd.read_csv(FIXTURE, parse_dates=["date"]).set_index("date")
        result = QuantPivots().compute(df)
        warmup = 35
        max_rel_err = 0.0
        for key in ("h1", "h2", "l1", "l2"):
            ours = result.metadata[key].iloc[warmup:].astype(float)
            theirs = df[f"quant_{key}"].iloc[warmup:].astype(float)
            rel_err = ((ours.values - theirs.values) / theirs.values).__abs__()
            max_rel_err = max(max_rel_err, float(np.nanmax(rel_err)))
        # Treat as a "match rate": 1.0 - max_rel_err clipped to [0, 1].
        match_rate = max(0.0, 1.0 - max_rel_err)
        request.node._parity_rate = match_rate
        assert (
            max_rel_err < 0.005
        ), f"Quant Pivots TOS parity exceeded 0.5% relative error: {max_rel_err:.6f}"
