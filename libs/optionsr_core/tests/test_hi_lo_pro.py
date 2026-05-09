"""Tests for the Hi/Lo Pro indicator.

Two layers of validation:

1. Synthetic-data sanity tests (run in CI).
2. Parity test against the TOS CSV export. The fixture is a manual
   deliverable from Charles. The test is skipped when the fixture is
   absent so CI does not break before the export is provided.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import HiLoPro
from optionsr_core.indicators.hi_lo_pro import HiLoProParams, stochastic_full

FIXTURE = Path(__file__).parent / "test_fixtures" / "spy_daily_hi_lo_pro.csv"


class TestHiLoProBasic:
    def test_returns_indicator_result(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = HiLoPro().compute(synthetic_uptrend_ohlcv)
        assert result.name == "Hi/Lo Pro"
        assert isinstance(result.values, pd.Series)
        assert result.values.dtype.name == "int8"
        assert set(result.values.unique()).issubset({-2, -1, 0, 1, 2})

    def test_values_aligned_to_input_index(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = HiLoPro().compute(synthetic_uptrend_ohlcv)
        pd.testing.assert_index_equal(result.values.index, synthetic_uptrend_ohlcv.index)

    def test_metadata_keys_present(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = HiLoPro().compute(synthetic_uptrend_ohlcv)
        for key in (
            "stoch_full_14",
            "stoch_full_28",
            "stoch_k_fast",
            "stoch_k_slow",
            "band_str",
        ):
            assert key in result.metadata, f"missing metadata key: {key}"

    def test_band_str_values_match_int_codes(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = HiLoPro().compute(synthetic_uptrend_ohlcv)
        band_str = result.metadata["band_str"]
        # When %D is defined, the labels must match the integer codes.
        d = result.metadata["stoch_full_14"]
        defined = d.notna()
        expected_map = {2: "OB_EXTREME", 1: "OB", 0: "MIDDLE", -1: "OS", -2: "OS_EXTREME"}
        for idx in result.values.index[defined]:
            assert band_str.loc[idx] == expected_map[int(result.values.loc[idx])]

    def test_uptrend_visits_overbought(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = HiLoPro().compute(synthetic_uptrend_ohlcv)
        steady = result.values.iloc[40:]
        # A clean uptrend should spend a meaningful share in OB or higher.
        ob_share = (steady >= 1).mean()
        assert ob_share > 0.3, f"uptrend OB share too low: {ob_share}"
        # And essentially never visit deep oversold.
        assert (steady == -2).mean() < 0.05

    def test_downtrend_visits_oversold(self, synthetic_downtrend_ohlcv: pd.DataFrame) -> None:
        result = HiLoPro().compute(synthetic_downtrend_ohlcv)
        steady = result.values.iloc[40:]
        os_share = (steady <= -1).mean()
        assert os_share > 0.3, f"downtrend OS share too low: {os_share}"
        assert (steady == 2).mean() < 0.05

    def test_chop_visits_middle(self, synthetic_chop_ohlcv: pd.DataFrame) -> None:
        result = HiLoPro().compute(synthetic_chop_ohlcv)
        steady = result.values.iloc[40:]
        # Chop will straddle middle most of the time (no extreme persistence).
        middle_share = (steady == 0).mean()
        assert middle_share > 0.3, f"chop middle share too low: {middle_share}"

    def test_validates_required_columns(self) -> None:
        bad = pd.DataFrame({"open": [1.0], "high": [1.0]})
        with pytest.raises(ValueError, match="missing required OHLCV columns"):
            HiLoPro().compute(bad)

    def test_custom_params_propagate(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        custom = HiLoProParams(k_period_fast=21, ob_extreme=90.0)
        result = HiLoPro(custom).compute(synthetic_uptrend_ohlcv)
        assert result.params["k_period_fast"] == 21
        assert result.params["ob_extreme"] == 90.0


class TestStochasticFullMath:
    def test_d_in_zero_to_hundred(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        df = synthetic_uptrend_ohlcv
        k_slow, d = stochastic_full(df["high"], df["low"], df["close"], 14, 3, 3)
        for s in (k_slow, d):
            valid = s.dropna()
            assert (valid >= 0).all()
            assert (valid <= 100).all()

    def test_warmup_bars_are_nan(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        df = synthetic_uptrend_ohlcv
        _k_slow, d = stochastic_full(df["high"], df["low"], df["close"], 14, 3, 3)
        # The first (k_period - 1) bars of %K_fast must be NaN, so %K_slow
        # cannot be defined before that and %D extends warmup further.
        assert d.iloc[:13].isna().all()


class TestParityVsTOS:
    """Bar-by-bar parity test against TOS CSV export.

    Charles must export from ThinkOrSwim:
        Symbol: SPY
        Aggregation: Day
        Range: 2 years
        Columns: date, open, high, low, close, volume,
                 hi_lo_pro_band (-2/-1/0/1/2)

    Save as ``libs/optionsr_core/tests/test_fixtures/spy_daily_hi_lo_pro.csv``.

    Locked acceptance threshold: >99% bar-by-bar match on the band column.
    """

    @pytest.mark.parity(
        indicator="hi_lo_pro",
        source="libs/optionsr_core/src/optionsr_core/indicators/hi_lo_pro.py",
        fixture="libs/optionsr_core/tests/test_fixtures/spy_daily_hi_lo_pro.csv",
    )
    @pytest.mark.skipif(
        not FIXTURE.exists(),
        reason=f"TOS export fixture not present at {FIXTURE}",
    )
    def test_band_matches_tos_export(self, request: pytest.FixtureRequest) -> None:
        df = pd.read_csv(FIXTURE, parse_dates=["date"]).set_index("date")
        result = HiLoPro().compute(df)
        warmup = 40
        ours = result.values.iloc[warmup:].astype(int)
        theirs = df["hi_lo_pro_band"].iloc[warmup:].astype(int)
        match_rate = float((ours.values == theirs.values).mean())
        request.node._parity_rate = match_rate
        assert match_rate >= 0.99, (
            f"Hi/Lo Pro TOS parity below 99%: got {match_rate:.4f}. "
            f"Mismatches at indices: "
            f"{np.where(ours.values != theirs.values)[0][:10]}"
        )
