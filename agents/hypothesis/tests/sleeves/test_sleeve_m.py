"""Tests for ``optionsr_hypothesis.sleeves.sleeve_m``.

Targets >=96% line coverage on the real-runner module. Mirrors the
class layout used by the B3 / MR test suites.

WIRING_PROVEN markers
---------------------
``TestKernelDispatch`` exercises the modal-runner resolver to assert it
returns ``sleeve_m.run_one_fold`` (and not ``_default_run_one_fold``)
for ``sleeve="m"``.
"""

from __future__ import annotations

import datetime
import json
import math
from typing import Any, ClassVar

import numpy as np
import pandas as pd
import pytest
from optionsr_hypothesis.sleeves import sleeve_m
from optionsr_hypothesis.sleeves.sleeve_m import (
    DEFAULT_BREADTH_THRESHOLD,
    DEFAULT_COMMISSION_PER_CONTRACT,
    DEFAULT_DECAY_BAR_COUNT,
    DEFAULT_LOWER_BARRIER_PCT,
    DEFAULT_MAX_HOLD_BARS,
    DEFAULT_UPPER_BARRIER_PCT,
    DEFAULT_VOL_LOOKBACK,
    DIRECTION_BEAR,
    DIRECTION_BULL,
    M_BEAR_DTE_RANGE,
    M_BREADTH_LOOKBACKS,
    M_BULL_DTE_RANGE,
    MACRO_COLUMNS,
    REAL_KERNEL_VERSION,
    SLEEVE_ID,
    STRATEGY_TOKENS,
    VOL_LOW_CEILING,
    VOL_NORMAL_CEILING,
    _breadth_score,
    _chains_at,
    _coerce_date,
    _decide_exit,
    _dte_band_for,
    _empty_result,
    _filter_dte,
    _lookup_quote,
    _macro_gate,
    _mark_to_market,
    _open_position,
    _quote_mid,
    _quote_spread,
    _realised_vol,
    _resolve_strategy_filter,
    _select_atm_leg,
    _strategy_matches_filter,
    _summarise,
    _Trade,
    _tsmom_signs,
    classify_bar,
    classify_vol,
    run_one_fold,
)

# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------


def _bdays(start: str, n: int) -> list[datetime.date]:
    out: list[datetime.date] = []
    cur = datetime.date.fromisoformat(start)
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur)
        cur = cur + datetime.timedelta(days=1)
    return out


def _bull_bars(n: int = 300, seed: int = 1) -> pd.DataFrame:
    """Build a synthetic series with a clear uptrend across all lookbacks."""

    dates = _bdays("2023-01-02", n)
    rng = np.random.default_rng(seed)
    closes = [100.0]
    for _ in range(1, n):
        # Steady uptrend with low noise so RV stays in 'low' / 'normal' range.
        step = 0.30 + rng.normal(0.0, 0.20)
        closes.append(max(1.0, closes[-1] + step))
    df = pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": [c + 0.4 for c in closes],
            "low": [c - 0.4 for c in closes],
            "close": closes,
            "volume": [1_000_000] * n,
        }
    )
    return df


def _bear_bars(n: int = 300, seed: int = 2) -> pd.DataFrame:
    dates = _bdays("2023-01-02", n)
    rng = np.random.default_rng(seed)
    closes = [200.0]
    for _ in range(1, n):
        # Steady downtrend with elevated noise to push annualised RV
        # into the 'normal' bucket (12% < rv <= 24%).
        step = -0.50 + rng.normal(0.0, 2.0)
        closes.append(max(1.0, closes[-1] + step))
    df = pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": [c + 0.4 for c in closes],
            "low": [c - 0.4 for c in closes],
            "close": closes,
            "volume": [1_000_000] * n,
        }
    )
    return df


def _flat_bars(n: int = 300, seed: int = 3) -> pd.DataFrame:
    dates = _bdays("2023-01-02", n)
    # Strict square wave around 100 so per-lookback signs alternate -> mean ~ 0.
    closes = [100.0 + (1.0 if i % 2 == 0 else -1.0) for i in range(n)]
    closes = [max(1.0, c) for c in closes]
    _ = seed
    df = pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": [c + 0.2 for c in closes],
            "low": [c - 0.2 for c in closes],
            "close": closes,
            "volume": [1_000_000] * n,
        }
    )
    return df


def _build_chains_for_dates(
    dates: list[datetime.date],
    closes: list[float],
    *,
    expiry_offset_days: int = 75,
    strikes_around: int = 8,
    include_strike_step: float = 5.0,
) -> pd.DataFrame:
    """Build EOD chain rows for each date.

    Each row carries one strike at one expiration. We populate strikes
    around the underlying so ATM selection is non-degenerate, and we
    generate both 'C' and 'P' rights. Premium pricing rises monotonically
    with proximity to the underlying so a long-call entry on a confirmed
    bull day produces a positive premium.
    """

    rows: list[dict[str, Any]] = []
    for d, ul in zip(dates, closes, strict=True):
        # We use a fixed forward-dated expiration so mark-to-market can
        # still find a quote on every subsequent bar. We choose an
        # expiry a fixed offset from the *first* date so the DTE
        # decreases day-by-day and the band check hits.
        expiration = d + datetime.timedelta(days=expiry_offset_days)
        for k in range(-strikes_around, strikes_around + 1):
            strike = round(float(ul) + k * include_strike_step, 2)
            if strike <= 0:
                continue
            # Long-call premium near ATM with a slight ITM bias for calls
            # below underlying and OTM decay for calls above.
            call_intrinsic = max(0.0, ul - strike)
            call_time_value = max(0.5, 4.0 - 0.05 * abs(strike - ul))
            call_mid = call_intrinsic + call_time_value
            put_intrinsic = max(0.0, strike - ul)
            put_time_value = max(0.5, 4.0 - 0.05 * abs(strike - ul))
            put_mid = put_intrinsic + put_time_value
            spread = 0.10
            rows.append(
                {
                    "asof_date": d,
                    "expiration": expiration,
                    "strike": strike,
                    "right": "C",
                    "bid": max(0.05, call_mid - spread / 2),
                    "ask": call_mid + spread / 2,
                    "last": call_mid,
                }
            )
            rows.append(
                {
                    "asof_date": d,
                    "expiration": expiration,
                    "strike": strike,
                    "right": "P",
                    "bid": max(0.05, put_mid - spread / 2),
                    "ask": put_mid + spread / 2,
                    "last": put_mid,
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def bull_bars() -> pd.DataFrame:
    return _bull_bars()


@pytest.fixture
def bear_bars() -> pd.DataFrame:
    return _bear_bars()


@pytest.fixture
def flat_bars() -> pd.DataFrame:
    return _flat_bars()


@pytest.fixture
def bull_chains(bull_bars: pd.DataFrame) -> pd.DataFrame:
    return _build_chains_for_dates(
        list(bull_bars["date"]), list(bull_bars["close"]), expiry_offset_days=75
    )


@pytest.fixture
def bear_chains(bear_bars: pd.DataFrame) -> pd.DataFrame:
    return _build_chains_for_dates(
        list(bear_bars["date"]), list(bear_bars["close"]), expiry_offset_days=50
    )


# ---------------------------------------------------------------------------
# Result-shape tests
# ---------------------------------------------------------------------------


class TestResultShape:
    REQUIRED_KEYS: ClassVar[set[str]] = {
        "symbol",
        "sleeve",
        "fold_start",
        "fold_end",
        "params",
        "n_trades",
        "sharpe",
        "hit_rate",
        "pnl",
        "max_dd",
        "profit_factor",
        "t_stat",
        "bid_ask_cost",
        "commission_cost",
        "total_fees",
        "kernel_version",
    }

    def test_empty_result_has_required_keys(self) -> None:
        result = _empty_result("SPY", "m", {"x": 1}, ("2024-01-02", "2024-03-29"))
        assert set(result.keys()) == self.REQUIRED_KEYS
        assert result["n_trades"] == 0
        assert math.isnan(result["sharpe"])
        assert math.isnan(result["profit_factor"])
        assert math.isnan(result["t_stat"])
        assert result["pnl"] == 0.0
        assert result["max_dd"] == 0.0
        assert result["hit_rate"] == 0.0
        assert result["bid_ask_cost"] == 0.0
        assert result["commission_cost"] == 0.0
        assert result["total_fees"] == 0.0
        assert result["kernel_version"] == REAL_KERNEL_VERSION
        # Params round-trip through json.
        assert json.loads(result["params"]) == {"x": 1}

    def test_run_one_fold_empty_bars(self) -> None:
        result = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert result["n_trades"] == 0
        assert result["kernel_version"] == REAL_KERNEL_VERSION

    def test_run_one_fold_no_close_column(self) -> None:
        df = pd.DataFrame({"date": [datetime.date(2024, 1, 2)]})
        result = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=df,
            chains=None,
        )
        assert result["n_trades"] == 0

    def test_run_one_fold_all_nat_dates(self) -> None:
        df = pd.DataFrame({"date": [None, None], "close": [100.0, 101.0]})
        result = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=df,
            chains=None,
        )
        assert result["n_trades"] == 0


# ---------------------------------------------------------------------------
# Indicator helpers
# ---------------------------------------------------------------------------


class TestIndicators:
    def test_tsmom_signs_shape(self) -> None:
        close = pd.Series([100.0 + i for i in range(20)])
        signs = _tsmom_signs(close, (5, 10))
        assert list(signs.columns) == ["tsmom_5", "tsmom_10"]
        assert len(signs) == 20
        # Up-trending series produces +1 signs for non-NaN diffs.
        assert (signs.iloc[10:].sum(axis=1) == 2.0).all()

    def test_tsmom_signs_all_negative_for_downtrend(self) -> None:
        close = pd.Series([200.0 - i for i in range(30)])
        signs = _tsmom_signs(close, (5,))
        # After the first 5 bars all signs should be -1.
        assert signs.iloc[10:]["tsmom_5"].unique().tolist() == [-1.0]

    def test_tsmom_signs_zero_for_flat(self) -> None:
        close = pd.Series([100.0] * 30)
        signs = _tsmom_signs(close, (5,))
        assert (signs.iloc[10:]["tsmom_5"] == 0.0).all()

    def test_breadth_score_mean(self) -> None:
        df = pd.DataFrame({"a": [1.0, 1.0, -1.0], "b": [-1.0, 1.0, -1.0]})
        s = _breadth_score(df)
        assert s.tolist() == [0.0, 1.0, -1.0]

    def test_breadth_score_empty(self) -> None:
        empty = pd.DataFrame(index=range(3))
        out = _breadth_score(empty)
        assert (out == 0.0).all()
        assert len(out) == 3

    def test_realised_vol_low_for_flat_series(self) -> None:
        close = pd.Series([100.0 + 0.01 * i for i in range(60)])
        rv = _realised_vol(close, window=20)
        assert rv.iloc[-1] < 0.05

    def test_realised_vol_high_for_volatile_series(self) -> None:
        rng = np.random.default_rng(42)
        ret = rng.normal(0.0, 0.04, size=60)
        close = pd.Series(100.0 * np.exp(np.cumsum(ret)))
        rv = _realised_vol(close, window=20)
        assert rv.iloc[-1] > 0.30

    def test_realised_vol_short_series_fills_zero(self) -> None:
        close = pd.Series([100.0])
        rv = _realised_vol(close, window=20)
        assert rv.iloc[-1] == 0.0


class TestClassifyVol:
    def test_low(self) -> None:
        assert classify_vol(0.05) == "low"
        assert classify_vol(VOL_LOW_CEILING) == "low"

    def test_normal(self) -> None:
        assert classify_vol(VOL_LOW_CEILING + 0.01) == "normal"
        assert classify_vol(VOL_NORMAL_CEILING) == "normal"

    def test_extreme(self) -> None:
        assert classify_vol(VOL_NORMAL_CEILING + 0.01) == "extreme"
        assert classify_vol(0.50) == "extreme"


class TestMacroGate:
    def test_bull_passes_when_all_columns_missing(self) -> None:
        row = pd.Series({"close": 100.0})
        assert _macro_gate(row, DIRECTION_BULL) is True

    def test_bull_passes_with_clean_signals(self) -> None:
        row = pd.Series(
            {"yield_10y_delta_5d": -0.05, "dxy_z": 0.5, "vix_term_slope": -0.02}
        )
        assert _macro_gate(row, DIRECTION_BULL) is True

    def test_bull_fails_when_yield_rising(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": 0.10, "dxy_z": 0.0, "vix_term_slope": 0.0})
        assert _macro_gate(row, DIRECTION_BULL) is False

    def test_bull_fails_when_dxy_extreme_strong(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": -0.01, "dxy_z": 1.5, "vix_term_slope": -0.01})
        assert _macro_gate(row, DIRECTION_BULL) is False

    def test_bull_fails_when_term_in_backwardation(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": -0.01, "dxy_z": 0.0, "vix_term_slope": 0.05})
        assert _macro_gate(row, DIRECTION_BULL) is False

    def test_bear_passes_with_clean_signals(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": 0.05, "dxy_z": 0.5, "vix_term_slope": 0.02})
        assert _macro_gate(row, DIRECTION_BEAR) is True

    def test_bear_fails_when_yield_falling(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": -0.05, "dxy_z": 0.0, "vix_term_slope": 0.0})
        assert _macro_gate(row, DIRECTION_BEAR) is False

    def test_bear_fails_when_dxy_extreme_weak(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": 0.01, "dxy_z": -1.5, "vix_term_slope": 0.01})
        assert _macro_gate(row, DIRECTION_BEAR) is False

    def test_bear_fails_when_term_in_contango(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": 0.01, "dxy_z": 0.0, "vix_term_slope": -0.05})
        assert _macro_gate(row, DIRECTION_BEAR) is False

    def test_unknown_direction_returns_false(self) -> None:
        row = pd.Series({"close": 100.0})
        assert _macro_gate(row, "sideways") is False

    def test_nan_columns_treated_as_neutral(self) -> None:
        row = pd.Series(
            {
                "yield_10y_delta_5d": float("nan"),
                "dxy_z": float("nan"),
                "vix_term_slope": float("nan"),
            }
        )
        assert _macro_gate(row, DIRECTION_BULL) is True
        assert _macro_gate(row, DIRECTION_BEAR) is True


class TestClassifyBar:
    def test_bull_signal(self) -> None:
        row = pd.Series({"close": 100.0})
        direction, strategy = classify_bar(
            breadth=0.8, rv_annualised=0.10, macro_row=row
        )
        assert direction == DIRECTION_BULL
        assert strategy == "long_call"

    def test_bear_signal(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": 0.02, "dxy_z": 0.5, "vix_term_slope": 0.02})
        direction, strategy = classify_bar(
            breadth=-0.8, rv_annualised=0.18, macro_row=row
        )
        assert direction == DIRECTION_BEAR
        assert strategy == "long_put"

    def test_no_signal_when_breadth_too_weak(self) -> None:
        row = pd.Series({"close": 100.0})
        direction, strategy = classify_bar(
            breadth=0.4, rv_annualised=0.10, macro_row=row
        )
        assert direction == "none"
        assert strategy == "none"

    def test_no_signal_in_extreme_vol(self) -> None:
        row = pd.Series({"close": 100.0})
        direction, _ = classify_bar(breadth=0.8, rv_annualised=0.40, macro_row=row)
        assert direction == "none"

    def test_no_bear_in_low_vol(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": 0.02, "dxy_z": 0.0, "vix_term_slope": 0.02})
        direction, _ = classify_bar(breadth=-0.8, rv_annualised=0.05, macro_row=row)
        assert direction == "none"

    def test_macro_blocks_bull(self) -> None:
        row = pd.Series({"yield_10y_delta_5d": 0.10, "dxy_z": 0.0, "vix_term_slope": 0.0})
        direction, _ = classify_bar(breadth=0.8, rv_annualised=0.10, macro_row=row)
        assert direction == "none"

    def test_custom_breadth_threshold(self) -> None:
        row = pd.Series({"close": 100.0})
        direction, _ = classify_bar(
            breadth=0.45, rv_annualised=0.10, macro_row=row, breadth_threshold=0.4
        )
        assert direction == DIRECTION_BULL


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


class TestParamResolution:
    def test_strategy_filter_default_is_auto(self) -> None:
        assert _resolve_strategy_filter({}) == "auto"

    def test_strategy_filter_passthrough(self) -> None:
        assert _resolve_strategy_filter({"strategy_filter": "long_call"}) == "long_call"
        assert _resolve_strategy_filter({"strategy": "long_put"}) == "long_put"

    def test_strategy_filter_unknown_token_falls_back_to_auto(self) -> None:
        assert _resolve_strategy_filter({"strategy_filter": "iron_condor"}) == "auto"

    def test_strategy_matches_filter_auto(self) -> None:
        assert _strategy_matches_filter("long_call", "auto") is True

    def test_strategy_matches_filter_exact(self) -> None:
        assert _strategy_matches_filter("long_call", "long_call") is True
        assert _strategy_matches_filter("long_call", "long_put") is False

    def test_dte_band_for_bull_default(self) -> None:
        assert _dte_band_for(DIRECTION_BULL, {}) == M_BULL_DTE_RANGE

    def test_dte_band_for_bear_default(self) -> None:
        assert _dte_band_for(DIRECTION_BEAR, {}) == M_BEAR_DTE_RANGE

    def test_dte_band_for_explicit_tuple(self) -> None:
        assert _dte_band_for(DIRECTION_BULL, {"dte_band": (30, 45)}) == (30, 45)

    def test_dte_band_for_explicit_list(self) -> None:
        assert _dte_band_for(DIRECTION_BEAR, {"dte_band": [20, 35]}) == (20, 35)


# ---------------------------------------------------------------------------
# Triple-barrier exit
# ---------------------------------------------------------------------------


class TestDecideExit:
    def test_upper_barrier(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=0.55,
            breadth_now=0.8,
            direction=DIRECTION_BULL,
            bars_against_trend=0,
        )
        assert out == "upper_barrier"

    def test_lower_barrier(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=-0.50,
            breadth_now=0.8,
            direction=DIRECTION_BULL,
            bars_against_trend=0,
        )
        assert out == "lower_barrier"

    def test_time_barrier(self) -> None:
        out = _decide_exit(
            bars_since_entry=DEFAULT_MAX_HOLD_BARS,
            pnl_pct=0.0,
            breadth_now=0.5,
            direction=DIRECTION_BULL,
            bars_against_trend=0,
        )
        assert out == "time_barrier"

    def test_trend_break_bull(self) -> None:
        out = _decide_exit(
            bars_since_entry=5,
            pnl_pct=0.0,
            breadth_now=-0.5,
            direction=DIRECTION_BULL,
            bars_against_trend=DEFAULT_DECAY_BAR_COUNT,
        )
        assert out == "trend_break"

    def test_trend_break_bear(self) -> None:
        out = _decide_exit(
            bars_since_entry=5,
            pnl_pct=0.0,
            breadth_now=0.5,
            direction=DIRECTION_BEAR,
            bars_against_trend=DEFAULT_DECAY_BAR_COUNT,
        )
        assert out == "trend_break"

    def test_no_trend_break_when_streak_short(self) -> None:
        out = _decide_exit(
            bars_since_entry=5,
            pnl_pct=0.0,
            breadth_now=-0.5,
            direction=DIRECTION_BULL,
            bars_against_trend=1,
        )
        assert out is None

    def test_no_trend_break_when_breadth_still_aligned(self) -> None:
        out = _decide_exit(
            bars_since_entry=5,
            pnl_pct=0.0,
            breadth_now=0.5,
            direction=DIRECTION_BULL,
            bars_against_trend=DEFAULT_DECAY_BAR_COUNT,
        )
        assert out is None

    def test_no_exit(self) -> None:
        out = _decide_exit(
            bars_since_entry=2,
            pnl_pct=0.10,
            breadth_now=0.5,
            direction=DIRECTION_BULL,
            bars_against_trend=0,
        )
        assert out is None


# ---------------------------------------------------------------------------
# Chain helpers
# ---------------------------------------------------------------------------


class TestChainHelpers:
    def test_coerce_date_from_str(self) -> None:
        assert _coerce_date("2024-01-02") == datetime.date(2024, 1, 2)

    def test_coerce_date_from_datetime(self) -> None:
        assert _coerce_date(datetime.datetime(2024, 1, 2, 9, 30)) == datetime.date(2024, 1, 2)

    def test_coerce_date_from_date(self) -> None:
        d = datetime.date(2024, 1, 2)
        assert _coerce_date(d) is d

    def test_coerce_date_from_timestamp(self) -> None:
        ts = pd.Timestamp("2024-01-02")
        assert _coerce_date(ts) == datetime.date(2024, 1, 2)

    def test_coerce_date_invalid(self) -> None:
        assert _coerce_date("not-a-date") is None

    def test_coerce_date_none(self) -> None:
        assert _coerce_date(None) is None

    def test_quote_mid_two_sided(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.2})
        assert _quote_mid(row) == pytest.approx(1.1)

    def test_quote_mid_only_ask(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.2})
        assert _quote_mid(row) == 1.2

    def test_quote_mid_only_bid(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 0.0})
        assert _quote_mid(row) == 1.0

    def test_quote_mid_zero_returns_last(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 0.0, "last": 0.5})
        assert _quote_mid(row) == 0.5

    def test_quote_spread_normal(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.2})
        assert _quote_spread(row) == pytest.approx(0.2)

    def test_quote_spread_zero_when_no_quote(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.2})
        assert _quote_spread(row) == 0.0

    def test_chains_at_filters_by_date(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)],
                "strike": [100, 101],
            }
        )
        out = _chains_at(df, datetime.date(2024, 1, 2))
        assert out is not None
        assert len(out) == 1
        assert out.iloc[0]["strike"] == 100

    def test_chains_at_returns_none_when_no_match(self) -> None:
        df = pd.DataFrame({"asof_date": [datetime.date(2024, 1, 3)], "strike": [100]})
        assert _chains_at(df, datetime.date(2024, 1, 2)) is None

    def test_chains_at_returns_none_for_empty(self) -> None:
        assert _chains_at(None, datetime.date(2024, 1, 2)) is None
        assert _chains_at(pd.DataFrame(), datetime.date(2024, 1, 2)) is None

    def test_chains_at_no_asof_column(self) -> None:
        df = pd.DataFrame({"strike": [100]})
        out = _chains_at(df, datetime.date(2024, 1, 2))
        assert out is df

    def test_filter_dte_includes_in_band(self) -> None:
        asof = datetime.date(2024, 1, 2)
        df = pd.DataFrame(
            {
                "expiration": [
                    asof + datetime.timedelta(days=20),
                    asof + datetime.timedelta(days=70),
                    asof + datetime.timedelta(days=100),
                ],
                "strike": [100, 100, 100],
            }
        )
        out = _filter_dte(df, asof=asof, dte_band=(60, 90))
        assert len(out) == 1
        assert out.iloc[0]["strike"] == 100

    def test_filter_dte_no_expiration_column(self) -> None:
        df = pd.DataFrame({"strike": [100]})
        out = _filter_dte(df, asof=datetime.date(2024, 1, 2), dte_band=(0, 100))
        assert out is df

    def test_select_atm_leg_picks_closest_strike(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["C", "C", "C"],
                "strike": [95.0, 100.0, 105.0],
                "bid": [5.0, 2.0, 0.5],
                "ask": [5.2, 2.1, 0.6],
            }
        )
        leg = _select_atm_leg(df, right="C", underlying=100.0)
        assert leg is not None
        assert leg["strike"] == 100.0

    def test_select_atm_leg_filters_by_right(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P", "C"],
                "strike": [100.0, 100.0],
                "bid": [1.0, 1.0],
                "ask": [1.2, 1.2],
            }
        )
        leg = _select_atm_leg(df, right="C", underlying=100.0)
        assert leg is not None
        assert leg["right"] == "C"

    def test_select_atm_leg_empty_returns_none(self) -> None:
        df = pd.DataFrame({"right": ["P"], "strike": [100.0], "bid": [1.0], "ask": [1.2]})
        assert _select_atm_leg(df, right="C", underlying=100.0) is None

    def test_select_atm_leg_missing_strike_column(self) -> None:
        df = pd.DataFrame({"right": ["C"], "bid": [1.0], "ask": [1.2]})
        assert _select_atm_leg(df, right="C", underlying=100.0) is None

    def test_select_atm_leg_no_right_column(self) -> None:
        df = pd.DataFrame({"strike": [100.0, 105.0], "bid": [1.0, 1.0], "ask": [1.2, 1.2]})
        leg = _select_atm_leg(df, right="C", underlying=100.0)
        assert leg is not None
        assert leg["strike"] == 100.0


class TestLookupQuote:
    @pytest.fixture
    def df(self) -> pd.DataFrame:
        d = datetime.date(2024, 1, 2)
        exp = datetime.date(2024, 3, 15)
        return pd.DataFrame(
            {
                "asof_date": [d, d, d],
                "expiration": [exp, exp, exp],
                "strike": [99.0, 100.0, 101.0],
                "right": ["C", "C", "C"],
                "bid": [3.0, 2.0, 1.0],
                "ask": [3.2, 2.1, 1.1],
            }
        )

    def test_finds_exact_strike(self, df: pd.DataFrame) -> None:
        out = _lookup_quote(
            df, datetime.date(2024, 1, 2), datetime.date(2024, 3, 15), 100.0, "C"
        )
        assert out is not None
        assert out["strike"] == 100.0

    def test_picks_nearest_strike(self, df: pd.DataFrame) -> None:
        out = _lookup_quote(
            df, datetime.date(2024, 1, 2), datetime.date(2024, 3, 15), 100.4, "C"
        )
        assert out is not None
        assert out["strike"] == 100.0

    def test_returns_none_when_no_chain_today(self, df: pd.DataFrame) -> None:
        assert (
            _lookup_quote(
                df, datetime.date(2024, 1, 5), datetime.date(2024, 3, 15), 100.0, "C"
            )
            is None
        )

    def test_returns_none_when_no_expiration_match(self, df: pd.DataFrame) -> None:
        assert (
            _lookup_quote(
                df, datetime.date(2024, 1, 2), datetime.date(2024, 4, 15), 100.0, "C"
            )
            is None
        )

    def test_returns_none_when_no_right_match(self, df: pd.DataFrame) -> None:
        assert (
            _lookup_quote(
                df, datetime.date(2024, 1, 2), datetime.date(2024, 3, 15), 100.0, "P"
            )
            is None
        )

    def test_returns_none_for_empty(self) -> None:
        assert _lookup_quote(None, datetime.date(2024, 1, 2), datetime.date(2024, 3, 15), 100.0, "C") is None
        assert (
            _lookup_quote(
                pd.DataFrame(), datetime.date(2024, 1, 2), datetime.date(2024, 3, 15), 100.0, "C"
            )
            is None
        )

    def test_no_strike_column_returns_first(self) -> None:
        d = datetime.date(2024, 1, 2)
        exp = datetime.date(2024, 3, 15)
        df = pd.DataFrame(
            {
                "asof_date": [d],
                "expiration": [exp],
                "right": ["C"],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _lookup_quote(df, d, exp, 100.0, "C")
        assert out is not None


# ---------------------------------------------------------------------------
# _Trade dataclass
# ---------------------------------------------------------------------------


class TestTrade:
    def test_gross_pnl_long_call_winner(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=2.0,
            exit_premium=3.5,
            bid_ask_cost=0.10,
            commission_cost=0.20,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="upper_barrier",
        )
        assert t.gross_pnl == pytest.approx(1.5)
        assert t.net_pnl == pytest.approx(1.5 - 0.30)
        assert t.trade_return == pytest.approx((1.5 - 0.30) / 2.0)

    def test_trade_return_zero_when_entry_zero(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=0.0,
            exit_premium=1.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="upper_barrier",
        )
        assert t.trade_return == 0.0


# ---------------------------------------------------------------------------
# Summarise
# ---------------------------------------------------------------------------


class TestSummarise:
    def test_empty_trades_returns_empty_result(self) -> None:
        out = _summarise([], symbol="SPY", sleeve="m", params={}, fold=("a", "b"))
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])

    def test_single_trade_has_nan_sharpe(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=2.0,
            exit_premium=3.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="upper_barrier",
        )
        out = _summarise([t], symbol="SPY", sleeve="m", params={}, fold=("a", "b"))
        assert out["n_trades"] == 1
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])

    def test_multiple_trades_compute_stats(self) -> None:
        trades = [
            _Trade(
                entry_date=datetime.date(2024, 1, 2),
                exit_date=datetime.date(2024, 1, 10),
                entry_premium=2.0,
                exit_premium=3.0,
                bid_ask_cost=0.05,
                commission_cost=0.10,
                underlying_at_entry=100.0,
                structure="long_call",
                exit_reason="upper_barrier",
            ),
            _Trade(
                entry_date=datetime.date(2024, 2, 1),
                exit_date=datetime.date(2024, 2, 10),
                entry_premium=2.0,
                exit_premium=1.5,
                bid_ask_cost=0.05,
                commission_cost=0.10,
                underlying_at_entry=100.0,
                structure="long_call",
                exit_reason="lower_barrier",
            ),
            _Trade(
                entry_date=datetime.date(2024, 3, 1),
                exit_date=datetime.date(2024, 3, 8),
                entry_premium=2.0,
                exit_premium=2.5,
                bid_ask_cost=0.05,
                commission_cost=0.10,
                underlying_at_entry=100.0,
                structure="long_call",
                exit_reason="time_barrier",
            ),
        ]
        out = _summarise(trades, symbol="SPY", sleeve="m", params={}, fold=("a", "b"))
        assert out["n_trades"] == 3
        assert not math.isnan(out["sharpe"])
        assert out["bid_ask_cost"] == pytest.approx(0.15)
        assert out["commission_cost"] == pytest.approx(0.30)
        assert out["total_fees"] == pytest.approx(0.45)
        assert 0.0 <= out["hit_rate"] <= 1.0

    def test_profit_factor_inf_when_no_losses(self) -> None:
        trades = [
            _Trade(
                entry_date=datetime.date(2024, 1, 2),
                exit_date=datetime.date(2024, 1, 10),
                entry_premium=2.0,
                exit_premium=3.0,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="long_call",
                exit_reason="upper_barrier",
            ),
            _Trade(
                entry_date=datetime.date(2024, 2, 1),
                exit_date=datetime.date(2024, 2, 10),
                entry_premium=2.0,
                exit_premium=4.0,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="long_call",
                exit_reason="upper_barrier",
            ),
        ]
        out = _summarise(trades, symbol="SPY", sleeve="m", params={}, fold=("a", "b"))
        assert math.isinf(out["profit_factor"])

    def test_profit_factor_zero_when_only_losses(self) -> None:
        trades = [
            _Trade(
                entry_date=datetime.date(2024, 1, 2),
                exit_date=datetime.date(2024, 1, 10),
                entry_premium=2.0,
                exit_premium=1.0,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="long_call",
                exit_reason="lower_barrier",
            ),
            _Trade(
                entry_date=datetime.date(2024, 2, 1),
                exit_date=datetime.date(2024, 2, 10),
                entry_premium=2.0,
                exit_premium=0.5,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="long_call",
                exit_reason="lower_barrier",
            ),
        ]
        out = _summarise(trades, symbol="SPY", sleeve="m", params={}, fold=("a", "b"))
        assert out["profit_factor"] == 0.0

    def test_zero_std_returns_nan_stats(self) -> None:
        # Two identical trades -> zero std -> sharpe & t_stat nan.
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=2.0,
            exit_premium=3.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="upper_barrier",
        )
        out = _summarise([t, t], symbol="SPY", sleeve="m", params={}, fold=("a", "b"))
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])


# ---------------------------------------------------------------------------
# Open / mark-to-market
# ---------------------------------------------------------------------------


class TestOpenAndMtm:
    @pytest.fixture
    def chains(self) -> pd.DataFrame:
        d = datetime.date(2024, 1, 2)
        # Two expirations: 75 days (bull DTE band) and 50 days (bear DTE band).
        exps = [d + datetime.timedelta(days=75), d + datetime.timedelta(days=50)]
        rows = []
        for exp in exps:
            for k in range(95, 106):
                for right in ("C", "P"):
                    intrinsic = max(0.0, 100 - k) if right == "C" else max(0.0, k - 100)
                    tv = max(0.5, 4.0 - 0.05 * abs(k - 100))
                    mid = intrinsic + tv
                    rows.append(
                        {
                            "asof_date": d,
                            "expiration": exp,
                            "strike": float(k),
                            "right": right,
                            "bid": max(0.05, mid - 0.05),
                            "ask": mid + 0.05,
                        }
                    )
        return pd.DataFrame(rows)

    def test_open_long_call(self, chains: pd.DataFrame) -> None:
        pos = _open_position(
            chains_today=chains,
            symbol="SPY",
            asof=datetime.date(2024, 1, 2),
            close=100.0,
            direction=DIRECTION_BULL,
            strategy="long_call",
            dte_band=M_BULL_DTE_RANGE,
        )
        assert pos is not None
        assert pos["right"] == "C"
        assert pos["legs"] == 1
        assert pos["entry_premium"] > 0.0

    def test_open_long_put(self, chains: pd.DataFrame) -> None:
        pos = _open_position(
            chains_today=chains,
            symbol="SPY",
            asof=datetime.date(2024, 1, 2),
            close=100.0,
            direction=DIRECTION_BEAR,
            strategy="long_put",
            dte_band=M_BEAR_DTE_RANGE,
        )
        assert pos is not None
        assert pos["right"] == "P"

    def test_open_returns_none_when_band_empty(self, chains: pd.DataFrame) -> None:
        pos = _open_position(
            chains_today=chains,
            symbol="SPY",
            asof=datetime.date(2024, 1, 2),
            close=100.0,
            direction=DIRECTION_BULL,
            strategy="long_call",
            dte_band=(120, 200),
        )
        assert pos is None

    def test_open_returns_none_when_no_atm_leg(self) -> None:
        # All puts -> no call leg available for a bull entry.
        d = datetime.date(2024, 1, 2)
        df = pd.DataFrame(
            {
                "asof_date": [d],
                "expiration": [d + datetime.timedelta(days=75)],
                "strike": [100.0],
                "right": ["P"],
                "bid": [1.0],
                "ask": [1.2],
            }
        )
        pos = _open_position(
            chains_today=df,
            symbol="SPY",
            asof=d,
            close=100.0,
            direction=DIRECTION_BULL,
            strategy="long_call",
            dte_band=M_BULL_DTE_RANGE,
        )
        assert pos is None

    def test_open_returns_none_when_premium_zero(self) -> None:
        d = datetime.date(2024, 1, 2)
        df = pd.DataFrame(
            {
                "asof_date": [d],
                "expiration": [d + datetime.timedelta(days=75)],
                "strike": [100.0],
                "right": ["C"],
                "bid": [0.0],
                "ask": [0.0],
                "last": [0.0],
            }
        )
        pos = _open_position(
            chains_today=df,
            symbol="SPY",
            asof=d,
            close=100.0,
            direction=DIRECTION_BULL,
            strategy="long_call",
            dte_band=M_BULL_DTE_RANGE,
        )
        assert pos is None

    def test_open_returns_none_when_expiration_invalid(self) -> None:
        d = datetime.date(2024, 1, 2)
        df = pd.DataFrame(
            {
                "asof_date": [d],
                "expiration": ["not-a-date"],
                "strike": [100.0],
                "right": ["C"],
                "bid": [1.0],
                "ask": [1.2],
            }
        )
        pos = _open_position(
            chains_today=df,
            symbol="SPY",
            asof=d,
            close=100.0,
            direction=DIRECTION_BULL,
            strategy="long_call",
            dte_band=(0, 365),
        )
        assert pos is None

    def test_mark_to_market_uses_chain_quote(self, chains: pd.DataFrame) -> None:
        d = datetime.date(2024, 1, 2)
        pos = {
            "structure": "long_call",
            "direction": DIRECTION_BULL,
            "strike": 100.0,
            "right": "C",
            "expiration": d + datetime.timedelta(days=75),
            "last_premium": 99.0,
        }
        prem, spread = _mark_to_market(chains, d, pos)
        assert prem > 0.0
        assert spread >= 0.0

    def test_mark_to_market_falls_back_to_last_premium_when_no_quote(self) -> None:
        d = datetime.date(2024, 1, 2)
        pos = {
            "structure": "long_call",
            "direction": DIRECTION_BULL,
            "strike": 100.0,
            "right": "C",
            "expiration": d + datetime.timedelta(days=75),
            "last_premium": 1.23,
        }
        prem, spread = _mark_to_market(None, d, pos)
        assert prem == 1.23
        assert spread == 0.0


# ---------------------------------------------------------------------------
# Run-one-fold integration
# ---------------------------------------------------------------------------


class TestRunOneFoldIntegration:
    def test_bull_path_produces_trades(
        self, bull_bars: pd.DataFrame, bull_chains: pd.DataFrame
    ) -> None:
        result = run_one_fold(
            symbol="SPY",
            params={
                "max_hold_bars": 10,
                "cooldown_days": 5,
                "lookbacks": [5, 10, 20],
                "breadth_threshold": 0.5,
            },
            fold=(str(bull_bars.iloc[0]["date"]), str(bull_bars.iloc[-1]["date"])),
            bars=bull_bars,
            chains=bull_chains,
        )
        assert result["sleeve"] == SLEEVE_ID
        assert result["n_trades"] >= 1
        assert result["kernel_version"] == REAL_KERNEL_VERSION

    def test_bear_path_produces_trades(
        self, bear_bars: pd.DataFrame, bear_chains: pd.DataFrame
    ) -> None:
        # Inject macro context to satisfy bear gate.
        bear_bars = bear_bars.copy()
        bear_bars["yield_10y_delta_5d"] = 0.05
        bear_bars["dxy_z"] = 0.5
        bear_bars["vix_term_slope"] = 0.05
        result = run_one_fold(
            symbol="QQQ",
            params={
                "max_hold_bars": 8,
                "cooldown_days": 5,
                "lookbacks": [5, 10, 20],
                "breadth_threshold": 0.5,
            },
            fold=(str(bear_bars.iloc[0]["date"]), str(bear_bars.iloc[-1]["date"])),
            bars=bear_bars,
            chains=bear_chains,
        )
        assert result["sleeve"] == SLEEVE_ID
        assert result["n_trades"] >= 1

    def test_flat_path_no_trades(self, flat_bars: pd.DataFrame) -> None:
        chains = _build_chains_for_dates(
            list(flat_bars["date"]), list(flat_bars["close"]), expiry_offset_days=75
        )
        result = run_one_fold(
            symbol="SPY",
            params={"lookbacks": [5, 10, 20]},
            fold=(str(flat_bars.iloc[0]["date"]), str(flat_bars.iloc[-1]["date"])),
            bars=flat_bars,
            chains=chains,
        )
        assert result["n_trades"] == 0

    def test_skip_no_chain_when_chains_none(self, bull_bars: pd.DataFrame) -> None:
        result = run_one_fold(
            symbol="SPY",
            params={"lookbacks": [5, 10, 20], "breadth_threshold": 0.5},
            fold=("a", "b"),
            bars=bull_bars,
            chains=None,
        )
        assert result["n_trades"] == 0

    def test_strategy_filter_blocks_unmatched_strategy(
        self, bull_bars: pd.DataFrame, bull_chains: pd.DataFrame
    ) -> None:
        result = run_one_fold(
            symbol="SPY",
            params={
                "lookbacks": [5, 10, 20],
                "breadth_threshold": 0.5,
                "strategy_filter": "long_put",
            },
            fold=("a", "b"),
            bars=bull_bars,
            chains=bull_chains,
        )
        # Bull bars never fire long_put so no trades.
        assert result["n_trades"] == 0

    def test_cooldown_caps_entries(
        self, bull_bars: pd.DataFrame, bull_chains: pd.DataFrame
    ) -> None:
        baseline = run_one_fold(
            symbol="SPY",
            params={
                "max_hold_bars": 5,
                "cooldown_days": 1,
                "lookbacks": [5, 10, 20],
                "breadth_threshold": 0.5,
            },
            fold=("a", "b"),
            bars=bull_bars,
            chains=bull_chains,
        )
        long_cd = run_one_fold(
            symbol="SPY",
            params={
                "max_hold_bars": 5,
                "cooldown_days": 30,
                "lookbacks": [5, 10, 20],
                "breadth_threshold": 0.5,
            },
            fold=("a", "b"),
            bars=bull_bars,
            chains=bull_chains,
        )
        assert long_cd["n_trades"] <= baseline["n_trades"]

    def test_end_of_fold_force_close(
        self, bull_bars: pd.DataFrame, bull_chains: pd.DataFrame
    ) -> None:
        # Truncate so a position opens but the fold ends before max_hold_bars.
        truncated = bull_bars.iloc[: 60].reset_index(drop=True)
        chains = _build_chains_for_dates(
            list(truncated["date"]), list(truncated["close"]), expiry_offset_days=75
        )
        result = run_one_fold(
            symbol="SPY",
            params={
                "max_hold_bars": 200,
                "cooldown_days": 1,
                "lookbacks": [5, 10, 20],
                "breadth_threshold": 0.5,
            },
            fold=("a", "b"),
            bars=truncated,
            chains=chains,
        )
        # Even when force-closed mid-trend the result-shape contract holds.
        assert "kernel_version" in result

    def test_macro_block_prevents_bull_entry(
        self, bull_bars: pd.DataFrame, bull_chains: pd.DataFrame
    ) -> None:
        bull_bars = bull_bars.copy()
        # Yields rising blocks bull macro gate.
        bull_bars["yield_10y_delta_5d"] = 0.15
        result = run_one_fold(
            symbol="SPY",
            params={
                "lookbacks": [5, 10, 20],
                "breadth_threshold": 0.5,
            },
            fold=("a", "b"),
            bars=bull_bars,
            chains=bull_chains,
        )
        assert result["n_trades"] == 0


# ---------------------------------------------------------------------------
# Edge cases that hit specific branches
# ---------------------------------------------------------------------------


class TestEdgeCases:
    def test_lookbacks_param_accepts_tuple(
        self, bull_bars: pd.DataFrame, bull_chains: pd.DataFrame
    ) -> None:
        result = run_one_fold(
            symbol="SPY",
            params={"lookbacks": (5, 10), "breadth_threshold": 0.5},
            fold=("a", "b"),
            bars=bull_bars,
            chains=bull_chains,
        )
        assert "kernel_version" in result

    def test_lookbacks_param_invalid_falls_back_to_default(
        self, bull_bars: pd.DataFrame, bull_chains: pd.DataFrame
    ) -> None:
        result = run_one_fold(
            symbol="SPY",
            params={"lookbacks": "garbage"},
            fold=("a", "b"),
            bars=bull_bars,
            chains=bull_chains,
        )
        # Falls back to M_BREADTH_LOOKBACKS so result is valid.
        assert "kernel_version" in result

    def test_invalid_dates_dropped_via_coerce(self) -> None:
        df = pd.DataFrame(
            {
                "date": ["2024-01-02", "not-a-date", "2024-01-04"],
                "close": [100.0, 101.0, 102.0],
            }
        )
        result = run_one_fold(
            symbol="SPY", params={}, fold=("a", "b"), bars=df, chains=None
        )
        assert result["n_trades"] == 0


# ---------------------------------------------------------------------------
# Module exports + kernel dispatch (WIRING_PROVEN)
# ---------------------------------------------------------------------------


class TestModuleExports:
    def test_all_exports_resolve(self) -> None:
        for name in sleeve_m.__all__:
            assert hasattr(sleeve_m, name)

    def test_strategy_tokens_complete(self) -> None:
        assert "long_call" in STRATEGY_TOKENS
        assert "long_put" in STRATEGY_TOKENS
        assert "auto" in STRATEGY_TOKENS

    def test_macro_columns_constants_present(self) -> None:
        assert "yield_10y_delta_5d" in MACRO_COLUMNS
        assert "dxy_z" in MACRO_COLUMNS
        assert "vix_term_slope" in MACRO_COLUMNS

    def test_constants_exposed(self) -> None:
        assert SLEEVE_ID == "m"
        assert REAL_KERNEL_VERSION == "1.0.0-real"
        assert M_BULL_DTE_RANGE == (60, 90)
        assert M_BEAR_DTE_RANGE == (45, 60)
        assert M_BREADTH_LOOKBACKS == (10, 20, 60, 120, 252)
        assert DEFAULT_BREADTH_THRESHOLD == 0.6
        assert DEFAULT_VOL_LOOKBACK == 20
        assert DEFAULT_UPPER_BARRIER_PCT == 0.50
        assert DEFAULT_LOWER_BARRIER_PCT == -0.40
        assert DEFAULT_MAX_HOLD_BARS == 21
        assert DEFAULT_DECAY_BAR_COUNT == 2
        assert DEFAULT_COMMISSION_PER_CONTRACT == 0.65


class TestKernelDispatch:
    """WIRING_PROVEN: the modal-runner resolver returns sleeve_m."""

    def test_resolver_returns_real_runner(self) -> None:
        from optionsr_compute import modal_runner

        resolved = modal_runner._resolve_sleeve_runner("m")
        assert resolved is sleeve_m.run_one_fold
        assert resolved is not modal_runner._default_run_one_fold

    def test_resolver_returns_real_runner_uppercase(self) -> None:
        from optionsr_compute import modal_runner

        resolved = modal_runner._resolve_sleeve_runner("M")
        assert resolved is sleeve_m.run_one_fold
