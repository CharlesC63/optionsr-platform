"""Tests for the triple-barrier method and sample uniqueness weights."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from optionsr_alpha import triple_barrier as tb


class TestApplyTripleBarrier:
    def test_upper_barrier_hit(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        # +5% on day 3 → upper hit when pt=1.0 with target=0.04
        prices = pd.Series([100, 100, 100, 105, 102, 101, 100, 99, 98, 97], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04]}, index=[idx[0]])
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=5)
        assert out.labels.loc[idx[0], "bin"] == 1
        assert out.labels.loc[idx[0], "t1"] == idx[3]
        assert out.labels.loc[idx[0], "ret"] > 0

    def test_lower_barrier_hit(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        prices = pd.Series([100, 100, 100, 95, 95, 95, 95, 95, 95, 95], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04]}, index=[idx[0]])
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=5)
        assert out.labels.loc[idx[0], "bin"] == -1
        assert out.labels.loc[idx[0], "ret"] < 0

    def test_vertical_barrier_only(self) -> None:
        # Tiny moves so neither pt nor sl is touched
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        prices = pd.Series(np.linspace(100, 100.5, 10), index=idx)
        events = pd.DataFrame({"trgt": [0.05]}, index=[idx[0]])
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=5)
        assert out.labels.loc[idx[0], "bin"] in (-1, 0, 1)
        # Vertical-barrier termination ⇒ t1 == price_index[t0_loc + 5]
        assert out.labels.loc[idx[0], "t1"] == idx[5]

    def test_short_side(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        prices = pd.Series([100, 100, 100, 95, 95, 95, 95, 95, 95, 95], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04], "side": [-1]}, index=[idx[0]])
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=5)
        # Side = -1 ⇒ price drop is the profit-take direction
        assert out.labels.loc[idx[0], "bin"] == 1

    def test_disabled_barriers(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        prices = pd.Series([100, 110, 90, 105, 95, 110, 90, 100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.05]}, index=[idx[0]])
        # Both barriers disabled → fall through to vertical
        out = tb.apply_triple_barrier(prices, events, pt_sl=(0.0, 0.0), vertical_barrier=3)
        assert out.labels.loc[idx[0], "t1"] == idx[3]
        assert pd.isna(out.pt_levels.loc[idx[0]])
        assert pd.isna(out.sl_levels.loc[idx[0]])

    def test_vertical_barrier_as_series(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        prices = pd.Series(np.linspace(100, 100.2, 10), index=idx)
        t1_series = pd.Series([idx[4]], index=[idx[0]])
        events = pd.DataFrame({"trgt": [0.05]}, index=[idx[0]])
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=t1_series)
        assert out.labels.loc[idx[0], "t1"] == idx[4]

    def test_vertical_barrier_as_datetimeindex(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        prices = pd.Series(np.linspace(100, 100.2, 10), index=idx)
        events = pd.DataFrame({"trgt": [0.05]}, index=[idx[0]])
        out = tb.apply_triple_barrier(
            prices,
            events,
            pt_sl=(1.0, 1.0),
            vertical_barrier=pd.DatetimeIndex([idx[4]]),
        )
        assert out.labels.loc[idx[0], "t1"] == idx[4]

    def test_vertical_barrier_int_off_end(self) -> None:
        idx = pd.date_range("2024-01-01", periods=5, freq="D")
        prices = pd.Series([100, 100, 100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.05]}, index=[idx[0]])
        # +10 lands past the end of the price series → t1 NaN, falls through
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=10)
        # Either the function uses last bar or returns NaN; in either case bin in {-1,0,1}
        assert out.labels.loc[idx[0], "bin"] in (-1, 0, 1)

    def test_vertical_barrier_none_disabled(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        prices = pd.Series(
            [100, 100, 105, 105, 105, 105, 105, 105, 105, 105], index=idx, dtype=float
        )
        events = pd.DataFrame({"trgt": [0.04]}, index=[idx[0]])
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=None)
        # Upper barrier hit on day 2 (5% > 4%)
        assert out.labels.loc[idx[0], "bin"] == 1

    def test_zero_target_returns_nan_label(self) -> None:
        idx = pd.date_range("2024-01-01", periods=5, freq="D")
        prices = pd.Series([100, 101, 102, 103, 104], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.0]}, index=[idx[0]])
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=3)
        assert pd.isna(out.labels.loc[idx[0], "ret"])
        assert out.labels.loc[idx[0], "bin"] == 0

    def test_uses_vol_target_when_no_trgt_column(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        prices = pd.Series(
            [100, 105, 105, 105, 105, 105, 105, 105, 105, 105], index=idx, dtype=float
        )
        events = pd.DataFrame(index=[idx[0]])
        vol = pd.Series(0.04, index=idx)
        out = tb.apply_triple_barrier(
            prices, events, pt_sl=(1.0, 1.0), vertical_barrier=5, vol_target=vol
        )
        assert out.labels.loc[idx[0], "bin"] == 1

    def test_no_target_no_vol_uses_unit(self) -> None:
        idx = pd.date_range("2024-01-01", periods=5, freq="D")
        prices = pd.Series([100, 100, 100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame(index=[idx[0]])
        # pt=1.0, target=1.0 → barrier at e^1 ≈ 2.7x, never hit
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=3)
        assert out.labels.loc[idx[0], "bin"] == 0

    def test_rejects_bad_pt_sl_length(self) -> None:
        idx = pd.date_range("2024-01-01", periods=3, freq="D")
        prices = pd.Series([100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04]}, index=[idx[0]])
        with pytest.raises(ValueError, match="length 2"):
            tb.apply_triple_barrier(prices, events, pt_sl=(1.0,), vertical_barrier=2)

    def test_rejects_negative_multipliers(self) -> None:
        idx = pd.date_range("2024-01-01", periods=3, freq="D")
        prices = pd.Series([100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04]}, index=[idx[0]])
        with pytest.raises(ValueError, match="non-negative"):
            tb.apply_triple_barrier(prices, events, pt_sl=(-1.0, 1.0), vertical_barrier=2)

    def test_rejects_duplicated_events_index(self) -> None:
        idx = pd.date_range("2024-01-01", periods=3, freq="D")
        prices = pd.Series([100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04, 0.04]}, index=[idx[0], idx[0]])
        with pytest.raises(ValueError, match="unique"):
            tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=2)

    def test_rejects_unsorted_price(self) -> None:
        idx = pd.DatetimeIndex(["2024-01-03", "2024-01-01", "2024-01-02"])
        prices = pd.Series([100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04]}, index=[idx[1]])
        with pytest.raises(ValueError, match="monotonically increasing"):
            tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=1)

    def test_rejects_unsupported_vertical_barrier_type(self) -> None:
        idx = pd.date_range("2024-01-01", periods=3, freq="D")
        prices = pd.Series([100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04]}, index=[idx[0]])
        with pytest.raises(TypeError):
            tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier="bad")  # type: ignore[arg-type]

    def test_rejects_zero_vertical_barrier(self) -> None:
        idx = pd.date_range("2024-01-01", periods=3, freq="D")
        prices = pd.Series([100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04]}, index=[idx[0]])
        with pytest.raises(ValueError, match="must be > 0"):
            tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=0)

    def test_event_outside_price_index_returns_nan(self) -> None:
        idx = pd.date_range("2024-01-01", periods=3, freq="D")
        prices = pd.Series([100, 100, 100], index=idx, dtype=float)
        out_of_range = pd.Timestamp("2025-01-01")
        events = pd.DataFrame({"trgt": [0.04]}, index=[out_of_range])
        out = tb.apply_triple_barrier(prices, events, pt_sl=(1.0, 1.0), vertical_barrier=1)
        assert pd.isna(out.labels.loc[out_of_range, "t1"])

    def test_vertical_mismatched_datetimeindex_length(self) -> None:
        idx = pd.date_range("2024-01-01", periods=3, freq="D")
        prices = pd.Series([100, 100, 100], index=idx, dtype=float)
        events = pd.DataFrame({"trgt": [0.04, 0.04]}, index=[idx[0], idx[1]])
        with pytest.raises(ValueError, match="length"):
            tb.apply_triple_barrier(
                prices, events, pt_sl=(1.0, 1.0), vertical_barrier=pd.DatetimeIndex([idx[2]])
            )


class TestUniqueness:
    def test_num_concurrent_events_overlap(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        t1 = pd.Series([idx[3], idx[5]], index=[idx[0], idx[2]])
        counts = tb.num_concurrent_events(idx, t1)
        # idx[2] and idx[3] are covered by both events
        assert counts.loc[idx[0]] == 1
        assert counts.loc[idx[2]] == 2
        assert counts.loc[idx[3]] == 2
        assert counts.loc[idx[4]] == 1
        assert counts.loc[idx[6]] == 0

    def test_num_concurrent_skips_nat(self) -> None:
        idx = pd.date_range("2024-01-01", periods=5, freq="D")
        t1 = pd.Series([idx[2], pd.NaT], index=[idx[0], idx[1]])
        counts = tb.num_concurrent_events(idx, t1)
        assert counts.sum() == 3  # idx[0..2]

    def test_num_concurrent_rejects_unsorted(self) -> None:
        idx = pd.DatetimeIndex(["2024-01-03", "2024-01-01", "2024-01-02"])
        t1 = pd.Series([idx[1]], index=[idx[1]])
        with pytest.raises(ValueError):
            tb.num_concurrent_events(idx, t1)

    def test_average_uniqueness_unit_when_no_overlap(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        t1 = pd.Series([idx[2], idx[6]], index=[idx[0], idx[4]])
        avg = tb.average_uniqueness(t1, idx)
        assert pytest.approx(avg.loc[idx[0]], rel=1e-9) == 1.0
        assert pytest.approx(avg.loc[idx[4]], rel=1e-9) == 1.0

    def test_average_uniqueness_below_one_with_overlap(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        t1 = pd.Series([idx[3], idx[5]], index=[idx[0], idx[2]])
        avg = tb.average_uniqueness(t1, idx)
        assert avg.loc[idx[0]] < 1.0
        assert avg.loc[idx[2]] < 1.0

    def test_average_uniqueness_skips_nat(self) -> None:
        idx = pd.date_range("2024-01-01", periods=5, freq="D")
        t1 = pd.Series([idx[2], pd.NaT], index=[idx[0], idx[1]])
        avg = tb.average_uniqueness(t1, idx)
        assert pd.isna(avg.loc[idx[1]])

    def test_sample_weights_normalize_to_n(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        t1 = pd.Series([idx[3], idx[5], idx[7]], index=[idx[0], idx[2], idx[6]])
        w = tb.sample_weights(t1, idx)
        assert pytest.approx(w.sum(), rel=1e-9) == len(t1)

    def test_sample_weights_with_returns(self) -> None:
        idx = pd.date_range("2024-01-01", periods=10, freq="D")
        t1 = pd.Series([idx[3], idx[5]], index=[idx[0], idx[2]])
        ret = pd.Series([0.05, 0.01], index=[idx[0], idx[2]])
        w = tb.sample_weights(t1, idx, returns=ret)
        assert pytest.approx(w.sum(), rel=1e-9) == len(t1)

    def test_sample_weights_zero_when_all_invalid(self) -> None:
        idx = pd.date_range("2024-01-01", periods=5, freq="D")
        t1 = pd.Series([pd.NaT, pd.NaT], index=[idx[0], idx[2]])
        w = tb.sample_weights(t1, idx)
        assert (w == 0.0).all()
