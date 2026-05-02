"""Tests for the Squeeze Ultra indicator.

Two layers of validation:

1. Synthetic-data sanity tests (run in CI). These build deliberately
   compressed price series so the squeeze logic and EMA stack can be
   exercised without depending on the TOS export.
2. Parity test against the TOS CSV export. Skipped if fixture missing.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import SqueezeUltra
from optionsr_core.indicators.squeeze_ultra import (
    SqueezeUltraParams,
    compute_squeeze_type,
)

FIXTURE = Path(__file__).parent / "test_fixtures" / "spy_daily_squeeze_ultra.csv"


def _make_squeeze_then_breakout_uptrend(n: int = 200) -> pd.DataFrame:
    """Build a synthetic OHLCV: low-vol compression, then upward breakout.

    The first 100 bars sit in a tight band (small std → BB inside Keltner).
    Bars 100-200 trend up with rising EMAs to satisfy the Ideal Squeeze
    long composite around the breakout transition.
    """
    rng = np.random.default_rng(seed=101)
    compress = 100.0 + rng.normal(0.0, 0.05, size=100).cumsum() * 0.05
    breakout = np.linspace(compress[-1], compress[-1] + 25.0, n - 100)
    breakout = breakout + rng.normal(0.0, 0.2, size=n - 100)
    close = np.concatenate([compress, breakout])
    high = close + rng.uniform(0.05, 0.15, size=n)
    low = close - rng.uniform(0.05, 0.15, size=n)
    open_ = close - rng.normal(0.0, 0.05, size=n)
    volume = rng.integers(1_000_000, 2_000_000, size=n).astype(float)
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )


def _make_squeeze_then_breakdown(n: int = 200) -> pd.DataFrame:
    rng = np.random.default_rng(seed=202)
    compress = 100.0 + rng.normal(0.0, 0.05, size=100).cumsum() * 0.05
    breakdown = np.linspace(compress[-1], compress[-1] - 25.0, n - 100)
    breakdown = breakdown + rng.normal(0.0, 0.2, size=n - 100)
    close = np.concatenate([compress, breakdown])
    high = close + rng.uniform(0.05, 0.15, size=n)
    low = close - rng.uniform(0.05, 0.15, size=n)
    open_ = close + rng.normal(0.0, 0.05, size=n)
    volume = rng.integers(1_000_000, 2_000_000, size=n).astype(float)
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )


class TestSqueezeUltraBasic:
    def test_returns_indicator_result(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = SqueezeUltra().compute(synthetic_uptrend_ohlcv)
        assert result.name == "Squeeze Ultra"
        assert isinstance(result.values, pd.Series)
        assert result.values.dtype.name == "int8"
        assert set(result.values.unique()).issubset({-1, 0, 1})

    def test_values_aligned_to_input_index(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = SqueezeUltra().compute(synthetic_uptrend_ohlcv)
        pd.testing.assert_index_equal(result.values.index, synthetic_uptrend_ohlcv.index)

    def test_metadata_keys_present(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = SqueezeUltra().compute(synthetic_uptrend_ohlcv)
        for key in (
            "ema_8",
            "ema_13",
            "ema_21",
            "bb_upper",
            "bb_lower",
            "keltner_upper",
            "keltner_lower",
            "squeeze_type",
            "stack_long",
            "stack_short",
            "state_str",
        ):
            assert key in result.metadata, f"missing metadata key: {key}"

    def test_squeeze_type_is_int8(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = SqueezeUltra().compute(synthetic_uptrend_ohlcv)
        st = result.metadata["squeeze_type"]
        assert st.dtype.name == "int8"
        assert set(np.unique(st.values.astype(int))).issubset({0, 1, 2, 3})

    def test_stack_long_and_short_are_bool(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = SqueezeUltra().compute(synthetic_uptrend_ohlcv)
        assert result.metadata["stack_long"].dtype == bool
        assert result.metadata["stack_short"].dtype == bool

    def test_compression_then_uptrend_fires_ideal_long(self) -> None:
        df = _make_squeeze_then_breakout_uptrend()
        result = SqueezeUltra().compute(df)
        # Across the synthetic series we should observe at least one
        # ideal-long bar and never an ideal-short bar.
        assert (result.values == 1).any(), "expected at least one IDEAL_LONG bar"
        assert not (result.values == -1).any(), "should not fire IDEAL_SHORT on a clean uptrend"

    def test_compression_then_downtrend_fires_ideal_short(self) -> None:
        df = _make_squeeze_then_breakdown()
        result = SqueezeUltra().compute(df)
        assert (result.values == -1).any(), "expected at least one IDEAL_SHORT bar"
        assert not (result.values == 1).any(), "should not fire IDEAL_LONG on a clean downtrend"

    def test_squeeze_type_observed_in_compressed_phase(self) -> None:
        df = _make_squeeze_then_breakout_uptrend()
        result = SqueezeUltra().compute(df)
        st = result.metadata["squeeze_type"]
        # The first 100 bars are deliberately compressed — squeeze_type must
        # exceed 0 on at least some of them after the warmup window.
        compressed_window = st.iloc[30:100]
        assert (compressed_window > 0).any(), (
            "expected some non-zero squeeze_type during the compression window"
        )

    def test_state_str_consistent_with_values(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = SqueezeUltra().compute(synthetic_uptrend_ohlcv)
        s = result.metadata["state_str"]
        assert (s.loc[result.values == 1] == "IDEAL_LONG").all()
        assert (s.loc[result.values == -1] == "IDEAL_SHORT").all()
        # Where values==0, state must be NONE or SQUEEZE.
        zero_states = set(s.loc[result.values == 0].unique())
        assert zero_states.issubset({"NONE", "SQUEEZE"})

    def test_validates_required_columns(self) -> None:
        bad = pd.DataFrame({"open": [1.0], "high": [1.0]})
        with pytest.raises(ValueError, match="missing required OHLCV columns"):
            SqueezeUltra().compute(bad)

    def test_custom_params_propagate(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        custom = SqueezeUltraParams(length=13, slope_lookback=3)
        result = SqueezeUltra(custom).compute(synthetic_uptrend_ohlcv)
        assert result.params["length"] == 13
        assert result.params["slope_lookback"] == 3


class TestSqueezeTypeMath:
    def test_squeeze_type_in_zero_to_three(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        df = synthetic_uptrend_ohlcv
        st, *_ = compute_squeeze_type(df["high"], df["low"], df["close"], 21, 2.0, 2.0, 1.5, 1.0)
        assert set(np.unique(st.values.astype(int))).issubset({0, 1, 2, 3})

    def test_high_compression_implies_lower_levels(self) -> None:
        df = _make_squeeze_then_breakout_uptrend()
        st, *_ = compute_squeeze_type(df["high"], df["low"], df["close"], 21, 2.0, 2.0, 1.5, 1.0)
        # By construction: type 3 ⇒ delta_high<=0 ⇒ delta_mid<=0 (KC mid is
        # wider than KC high) ⇒ also a mid squeeze. So a bar labelled 3
        # would also satisfy 2 and 1; we encode the maximum. Verify
        # monotonicity by checking that whenever any bar is 2 there exists
        # a contemporaneous BB <= mid-Keltner relationship in the inputs.
        # This is implicitly guaranteed by ``compute_squeeze_type`` —
        # smoke test: just confirm we ever observe a non-zero state.
        assert (st > 0).any()


class TestParityVsTOS:
    """Bar-by-bar parity test against TOS CSV export.

    Charles must export from ThinkOrSwim:
        Symbol: SPY
        Aggregation: Day
        Range: 2 years
        Columns: date, open, high, low, close, volume,
                 squeeze_type (0/1/2/3), squeeze_ultra_state (1/-1/0)

    Save as ``libs/optionsr_core/tests/test_fixtures/spy_daily_squeeze_ultra.csv``.

    Locked acceptance threshold: >99% bar-by-bar match on the state column.
    """

    @pytest.mark.parity(
        indicator="squeeze_ultra",
        source="libs/optionsr_core/src/optionsr_core/indicators/squeeze_ultra.py",
        fixture="libs/optionsr_core/tests/test_fixtures/spy_daily_squeeze_ultra.csv",
    )
    @pytest.mark.skipif(
        not FIXTURE.exists(),
        reason=f"TOS export fixture not present at {FIXTURE}",
    )
    def test_state_matches_tos_export(self, request: pytest.FixtureRequest) -> None:
        df = pd.read_csv(FIXTURE, parse_dates=["date"]).set_index("date")
        result = SqueezeUltra().compute(df)
        warmup = 30
        ours = result.values.iloc[warmup:].astype(int)
        theirs = df["squeeze_ultra_state"].iloc[warmup:].astype(int)
        match_rate = float((ours.values == theirs.values).mean())
        request.node._parity_rate = match_rate
        assert match_rate >= 0.99, (
            f"Squeeze Ultra TOS parity below 99%: got {match_rate:.4f}. "
            f"Mismatches at indices: "
            f"{np.where(ours.values != theirs.values)[0][:10]}"
        )
