"""Tests for the Ready Aim Fire indicator.

Two layers of validation:

1. Synthetic-data sanity tests (run in CI). Construct OHLCV series that
   produce known SC accumulator transitions and Fisher trigger events.
2. Parity test against the TOS CSV export. Skipped when fixture absent.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from optionsr_core.indicators import ReadyAimFire
from optionsr_core.indicators.ready_aim_fire import (
    STATE_AIM_LONG,
    STATE_AIM_SHORT,
    STATE_FIRE_LONG,
    STATE_FIRE_SHORT,
    STATE_LABELS,
    STATE_NONE,
    STATE_READY_LONG,
    STATE_READY_SHORT,
    ReadyAimFireParams,
    compute_major_signals,
    compute_sc,
    fisher_transform,
    tema,
)

FIXTURE = Path(__file__).parent / "test_fixtures" / "spy_daily_ready_aim_fire.csv"


class TestReadyAimFireBasic:
    def test_returns_indicator_result(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = ReadyAimFire().compute(synthetic_uptrend_ohlcv)
        assert result.name == "Ready Aim Fire"
        assert isinstance(result.values, pd.Series)
        assert result.values.dtype.name == "int8"
        # Values must be in the legal state code set.
        legal = {
            STATE_NONE,
            STATE_READY_LONG,
            STATE_AIM_LONG,
            STATE_FIRE_LONG,
            STATE_READY_SHORT,
            STATE_AIM_SHORT,
            STATE_FIRE_SHORT,
        }
        assert set(result.values.unique()).issubset(legal)

    def test_values_aligned_to_input_index(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = ReadyAimFire().compute(synthetic_uptrend_ohlcv)
        pd.testing.assert_index_equal(result.values.index, synthetic_uptrend_ohlcv.index)

    def test_metadata_keys_present(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = ReadyAimFire().compute(synthetic_uptrend_ohlcv)
        for key in (
            "stoch_fast",
            "stoch_med",
            "stoch_slow",
            "tema",
            "savg",
            "matr",
            "tema_state",
            "adx",
            "plus_di",
            "minus_di",
            "sc",
            "fisher",
            "major_buy",
            "major_sell",
            "state_str",
        ):
            assert key in result.metadata, f"missing metadata key: {key}"

    def test_state_str_consistent(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        result = ReadyAimFire().compute(synthetic_uptrend_ohlcv)
        s = result.metadata["state_str"]
        for code in result.values.unique():
            label = STATE_LABELS[int(code)]
            assert (s.loc[result.values == code] == label).all()

    def test_oscillating_uptrend_engages_state_machine(self) -> None:
        # A trending market with periodic pullbacks produces k1/k2 crosses
        # and therefore exercises the SC accumulator.
        rng = np.random.default_rng(seed=11)
        n = 250
        trend = np.linspace(100.0, 140.0, n)
        # Add a sinusoidal pullback pattern so k1 oscillates around k2.
        cycle = 4.0 * np.sin(np.linspace(0, 8 * np.pi, n))
        noise = rng.normal(0.0, 0.4, size=n)
        close = trend + cycle + noise
        high = close + rng.uniform(0.2, 0.8, size=n)
        low = close - rng.uniform(0.2, 0.8, size=n)
        open_ = close - rng.normal(0.0, 0.2, size=n)
        volume = rng.integers(1_000_000, 2_000_000, size=n).astype(float)
        idx = pd.date_range("2024-01-01", periods=n, freq="B")
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
            index=idx,
        )
        result = ReadyAimFire().compute(df)
        # The accumulator must move off zero at some point.
        assert (result.metadata["sc"].abs() > 0).any(), "expected SC accumulator to engage"
        # And we should see at least one READY or AIM state somewhere.
        non_zero = result.values != 0
        assert non_zero.any(), "expected non-NONE state on oscillating uptrend"

    def test_clean_uptrend_does_not_fire_short(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        # A clean monotonic uptrend without pullbacks should not trigger
        # short-direction signals. (It may also not trigger longs because
        # there are no k1/k2 crosses; we test the safety side.)
        result = ReadyAimFire().compute(synthetic_uptrend_ohlcv)
        assert not (result.values < 0).any(), "clean uptrend should not produce short states"

    def test_clean_downtrend_does_not_fire_long(
        self, synthetic_downtrend_ohlcv: pd.DataFrame
    ) -> None:
        result = ReadyAimFire().compute(synthetic_downtrend_ohlcv)
        assert not (result.values > 0).any(), "clean downtrend should not produce long states"

    def test_validates_required_columns(self) -> None:
        bad = pd.DataFrame({"open": [1.0], "high": [1.0]})
        with pytest.raises(ValueError, match="missing required OHLCV columns"):
            ReadyAimFire().compute(bad)

    def test_custom_params_propagate(self, synthetic_uptrend_ohlcv: pd.DataFrame) -> None:
        custom = ReadyAimFireParams(fisher_threshold=2.0, k1_period=7)
        result = ReadyAimFire(custom).compute(synthetic_uptrend_ohlcv)
        assert result.params["fisher_threshold"] == 2.0
        assert result.params["k1_period"] == 7

    def test_fire_implies_corresponding_aim_direction(
        self, synthetic_uptrend_ohlcv: pd.DataFrame
    ) -> None:
        result = ReadyAimFire().compute(synthetic_uptrend_ohlcv)
        sc = result.metadata["sc"]
        major_buy = result.metadata["major_buy"]
        major_sell = result.metadata["major_sell"]
        # Every FIRE_LONG bar must satisfy SC>1 and major_buy.
        fire_long_idx = result.values == STATE_FIRE_LONG
        if fire_long_idx.any():
            assert (sc[fire_long_idx] > 1).all()
            assert major_buy[fire_long_idx].all()
        fire_short_idx = result.values == STATE_FIRE_SHORT
        if fire_short_idx.any():
            assert (sc[fire_short_idx] < -1).all()
            assert major_sell[fire_short_idx].all()


class TestComputeSC:
    def test_sc_zero_when_no_crosses(self) -> None:
        # k1 always above k2, no crosses.
        idx = pd.RangeIndex(20)
        k1 = pd.Series(np.full(20, 0.5), index=idx)
        k2 = pd.Series(np.full(20, 0.2), index=idx)
        sc = compute_sc(k1, k2)
        # No crosses occurred — SC should be all zeros.
        assert (sc == 0).all()

    def test_sc_accumulates_on_sell_crosses_in_bullish_regime(self) -> None:
        # k2 stays positive; k1 zigzags below and above k2 multiple times.
        # Each crossing-below event in bullish regime should decrement SC.
        idx = pd.RangeIndex(10)
        k2 = pd.Series([0.5] * 10, index=idx)
        # k1 pattern: above, above, below, above, below, above, below, above, above, above
        k1_vals = [0.8, 0.7, 0.3, 0.6, 0.2, 0.6, 0.1, 0.6, 0.7, 0.8]
        k1 = pd.Series(k1_vals, index=idx)
        sc = compute_sc(k1, k2)
        # Three sell-crosses occur at bars 2, 4, 6.
        # SC sequence within the single bullish regime block:
        # bar 0: 0; bar 1: 0; bar 2: -1; bar 3: -1; bar 4: -2; bar 5: -2; bar 6: -3; ...
        assert sc.iloc[0] == 0
        assert sc.iloc[1] == 0
        assert sc.iloc[2] == -1
        assert sc.iloc[3] == -1
        assert sc.iloc[4] == -2
        assert sc.iloc[5] == -2
        assert sc.iloc[6] == -3
        assert sc.iloc[-1] == -3

    def test_sc_resets_on_regime_flip(self) -> None:
        # k2 starts positive then flips negative; SC should start fresh in
        # the new regime (no negative carry-over into the bearish block).
        idx = pd.RangeIndex(10)
        k2_vals = [0.5, 0.5, 0.5, 0.5, -0.5, -0.5, -0.5, -0.5, -0.5, -0.5]
        k2 = pd.Series(k2_vals, index=idx)
        # k1 pattern engineered for one sell-cross at bar 2 (in bullish
        # regime) and then a buy-cross at bar 6 (in bearish regime, k2[5]<0
        # and k1 transitions from below to above k2).
        k1_vals = [0.8, 0.7, 0.2, 0.2, -0.7, -0.7, 0.1, 0.1, 0.1, 0.1]
        k1 = pd.Series(k1_vals, index=idx)
        sc = compute_sc(k1, k2)
        assert sc.iloc[2] == -1  # sell cross in bullish regime
        assert sc.iloc[3] == -1
        # After regime flip, SC should reset (zero) until a buy cross fires.
        assert sc.iloc[4] == 0
        assert sc.iloc[5] == 0
        assert sc.iloc[6] == 1
        assert sc.iloc[-1] == 1


class TestFisherAndMajorSignals:
    def test_fisher_finite_for_clipped_inputs(self) -> None:
        x = pd.Series([-0.999, -0.5, 0.0, 0.5, 0.999, 1.5, -1.5])
        f = fisher_transform(x)
        assert np.isfinite(f.values).all()

    def test_major_buy_fires_on_turnup_below_threshold(self) -> None:
        idx = pd.RangeIndex(5)
        # Build a series whose Fisher value crosses through the trigger:
        # below the -1.2 threshold, makes a single turn-up, then exits.
        # Bar 0: prev NaN → False.
        # Bar 1: prev=-1.5 (<-1.2), curr=-1.6 (going down) → False.
        # Bar 2: prev=-1.6 (<-1.2), curr=-1.4 (turn up) → True.
        # Bar 3: prev=-1.4 (still <-1.2), curr=-1.0 → True.
        # Bar 4: prev=-1.0 (NOT <-1.2) → False.
        f3 = pd.Series([-1.5, -1.6, -1.4, -1.0, -0.5], index=idx)
        major_buy, major_sell = compute_major_signals(f3, threshold=1.2)
        assert not major_buy.iloc[0]
        assert not major_buy.iloc[1]
        assert bool(major_buy.iloc[2]) is True
        assert bool(major_buy.iloc[3]) is True
        assert not major_buy.iloc[4]
        assert (~major_sell).all()

    def test_major_sell_fires_on_turndown_above_threshold(self) -> None:
        idx = pd.RangeIndex(5)
        f3 = pd.Series([1.5, 1.6, 1.4, 1.0, 0.5], index=idx)
        major_buy, major_sell = compute_major_signals(f3, threshold=1.2)
        assert not major_sell.iloc[0]
        assert not major_sell.iloc[1]
        assert bool(major_sell.iloc[2]) is True
        assert bool(major_sell.iloc[3]) is True
        assert not major_sell.iloc[4]
        assert (~major_buy).all()


class TestTEMA:
    def test_tema_matches_definition(self) -> None:
        # On a constant series TEMA equals the constant once warmed up.
        s = pd.Series([10.0] * 100)
        result = tema(s, length=10)
        assert np.isclose(result.iloc[-1], 10.0)


class TestParityVsTOS:
    """Bar-by-bar parity test against TOS CSV export.

    Charles must export from ThinkOrSwim:
        Symbol: SPY
        Aggregation: Day
        Range: 2 years
        Columns: date, open, high, low, close, volume,
                 ready_aim_fire_state (-3..+3)

    Save as ``libs/optionsr_core/tests/test_fixtures/spy_daily_ready_aim_fire.csv``.

    Locked acceptance threshold: >99% bar-by-bar match on the state column.
    """

    @pytest.mark.parity(
        indicator="ready_aim_fire",
        source="libs/optionsr_core/src/optionsr_core/indicators/ready_aim_fire.py",
        fixture="libs/optionsr_core/tests/test_fixtures/spy_daily_ready_aim_fire.csv",
    )
    @pytest.mark.skipif(
        not FIXTURE.exists(),
        reason=f"TOS export fixture not present at {FIXTURE}",
    )
    def test_state_matches_tos_export(self, request: pytest.FixtureRequest) -> None:
        df = pd.read_csv(FIXTURE, parse_dates=["date"]).set_index("date")
        result = ReadyAimFire().compute(df)
        warmup = 60
        ours = result.values.iloc[warmup:].astype(int)
        theirs = df["ready_aim_fire_state"].iloc[warmup:].astype(int)
        match_rate = float((ours.values == theirs.values).mean())
        request.node._parity_rate = match_rate
        assert match_rate >= 0.99, (
            f"Ready Aim Fire TOS parity below 99%: got {match_rate:.4f}. "
            f"Mismatches at indices: "
            f"{np.where(ours.values != theirs.values)[0][:10]}"
        )
