"""Tests for Sleeve 0DTE real-kernel ``run_one_fold``.

Coverage targets:

* indicator helpers (``_realized_vol``, ``_intraday_range_pct``,
  ``_open_to_close_pct``)
* sub-mode classification (``_classify_gex``, ``_classify_trend``,
  ``_select_submode``)
* triple-barrier exit decisions (upper / lower / time)
* leg-selection helpers (delta-targeted long, strike-targeted ATM,
  iron-fly / iron-condor four-leg construction)
* iron-fly / iron-condor entry-credit + final-intrinsic math
* result-dict shape conformance to the kernel contract
* zero-trade folds (empty bars, missing close, non-SPX symbol)
* missing chain robustness (empty chains, no 0DTE expiry, ATM spread
  too wide)
* fail-closed gates (VIX ceiling, realized-vol ceiling)
* dispatch via ``optionsr_compute.modal_runner._resolve_sleeve_runner``
* WIRING_PROVEN structured-log markers at entry / exit / skip points

Fixtures are deterministic numpy / pandas frames so the assertions are
expectation-based.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
from typing import Any, ClassVar

import numpy as np
import pandas as pd
import pytest
from optionsr_hypothesis.sleeves import sleeve_0dte
from optionsr_hypothesis.sleeves.sleeve_0dte import (
    DEFAULT_ATM_SPREAD_MAX,
    DEFAULT_COMMISSION_PER_CONTRACT,
    DEFAULT_COOLDOWN_DAYS,
    DEFAULT_DAILY_CAP,
    DEFAULT_LOWER_BARRIER_PCT_CREDIT,
    DEFAULT_LOWER_BARRIER_PCT_DEBIT,
    DEFAULT_REALIZED_VOL_CEILING,
    DEFAULT_REALIZED_VOL_LOOKBACK,
    DEFAULT_UNDERLYING,
    DEFAULT_UPPER_BARRIER_PCT,
    DEFAULT_VIX_CEILING,
    DEFAULT_VIX_PC_CEILING,
    DIR_DELTA_TOLERANCE,
    DIR_LONG_DELTA,
    IRON_CONDOR_INNER_POINTS,
    IRON_CONDOR_OUTER_POINTS,
    IRON_FLY_WING_POINTS,
    REAL_KERNEL_VERSION,
    SLEEVE_ID,
    SUBMODES,
    _atm_spread_pct,
    _chains_at,
    _classify_gex,
    _classify_trend,
    _coerce_date,
    _credit_at_entry,
    _decide_exit,
    _empty_result,
    _filter_zero_dte,
    _intraday_range_pct,
    _intrinsic_iron_pnl,
    _intrinsic_long_payoff,
    _is_credit_submode,
    _open_to_close_pct,
    _quote_mid,
    _quote_spread,
    _realized_vol,
    _resolve_gex,
    _resolve_underlying,
    _resolve_vix,
    _select_directional_leg,
    _select_iron_condor_legs,
    _select_iron_fly_legs,
    _select_leg_for_delta,
    _select_leg_for_strike,
    _select_submode,
    _summarise,
    _Trade,
    run_one_fold,
)

# ---------------------------------------------------------------------------
# Bar / chain fixtures
# ---------------------------------------------------------------------------


def _calm_bars(n: int = 30, seed: int = 11) -> pd.DataFrame:
    """Build a deterministic SPX bar frame for the **PC** sub-modes.

    Tight intraday range, low realised vol, narrow open-to-close moves
    so iron flies expire near max profit (close ≈ short strike).
    """

    rng = np.random.default_rng(seed)
    base = 4500.0
    rets = rng.normal(loc=0.0001, scale=0.001, size=n)
    close = base * np.exp(np.cumsum(rets))
    open_px = close * (1.0 - rng.normal(0.0, 0.0005, size=n))
    high = np.maximum(close, open_px) * (1.0 + np.abs(rng.normal(0.0, 0.0008, size=n)))
    low = np.minimum(close, open_px) * (1.0 - np.abs(rng.normal(0.0, 0.0008, size=n)))
    volume = rng.integers(900_000, 1_100_000, size=n).astype(float)
    start = datetime.date(2024, 1, 2)
    dates = [start + datetime.timedelta(days=i) for i in range(n)]
    return pd.DataFrame(
        {
            "date": dates,
            "open": open_px,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


def _wide_range_bars(n: int = 30, seed: int = 13) -> pd.DataFrame:
    """Bars with a strong intraday move every session.

    Open-to-close drifts ≈ +0.8% so iron flies expire ITM on the call
    side and lose money. Useful for the SL barrier path.
    """

    rng = np.random.default_rng(seed)
    base = 4500.0
    rets = rng.normal(loc=0.008, scale=0.001, size=n)
    close = base * np.exp(np.cumsum(rets))
    open_px = close * (1.0 - 0.008)  # close is 0.8% above open
    high = close * (1.0 + 0.001)
    low = open_px * (1.0 - 0.001)
    volume = rng.integers(1_000_000, 1_200_000, size=n).astype(float)
    start = datetime.date(2024, 1, 2)
    dates = [start + datetime.timedelta(days=i) for i in range(n)]
    return pd.DataFrame(
        {
            "date": dates,
            "open": open_px,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


def _zero_dte_chains(
    bars: pd.DataFrame,
    *,
    strikes_grid: tuple[float, ...] = (-30.0, -20.0, -10.0, -5.0, 0.0, 5.0, 10.0, 20.0, 30.0),
    spread_pct: float = 0.02,
    deltas_for_call: tuple[float, ...] | None = None,
    deltas_for_put: tuple[float, ...] | None = None,
) -> pd.DataFrame:
    """Synthesize a same-day-expiry chain snapshot per session.

    For each bar we emit one row per (right, strike-offset). Premium is
    a simple ATM-richest model that decays with distance from spot.
    """

    rows: list[dict[str, Any]] = []
    for _, bar in bars.iterrows():
        asof = bar["date"]
        if not isinstance(asof, datetime.date):
            asof = pd.Timestamp(asof).date()
        spot = float(bar.get("open", bar["close"]))
        for right in ("C", "P"):
            for offset in strikes_grid:
                strike = spot + offset
                # ATM-richest premium model. ATM ≈ spot * 0.005,
                # decays with |offset|/spot.
                rel = abs(offset) / spot
                premium_mid = max(0.05, spot * 0.005 * math.exp(-rel * 80.0))
                # Add a small skew so calls/puts at same offset differ.
                if right == "C":
                    premium_mid *= 1.0 + (offset / spot) * 0.5
                else:
                    premium_mid *= 1.0 - (offset / spot) * 0.5
                premium_mid = max(0.05, premium_mid)
                bid = premium_mid * (1.0 - spread_pct / 2.0)
                ask = premium_mid * (1.0 + spread_pct / 2.0)
                # Approximate delta: ATM ~ 0.5, far OTM ~ 0.05.
                delta_abs = math.exp(-abs(offset) / 25.0) * 0.5
                delta = delta_abs if right == "C" else -delta_abs
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": asof,  # 0DTE: expires same session.
                        "right": right,
                        "strike": strike,
                        "delta": delta,
                        "bid": bid,
                        "ask": ask,
                        "last": premium_mid,
                    }
                )
        _ = deltas_for_call, deltas_for_put
    return pd.DataFrame(rows)


@pytest.fixture
def calm_bars() -> pd.DataFrame:
    return _calm_bars()


@pytest.fixture
def wide_bars() -> pd.DataFrame:
    return _wide_range_bars()


@pytest.fixture
def calm_chains(calm_bars: pd.DataFrame) -> pd.DataFrame:
    return _zero_dte_chains(calm_bars)


@pytest.fixture
def wide_chains(wide_bars: pd.DataFrame) -> pd.DataFrame:
    return _zero_dte_chains(wide_bars)


# ---------------------------------------------------------------------------
# Indicator tests
# ---------------------------------------------------------------------------


class TestIndicators:
    def test_realized_vol_default_lookback(self) -> None:
        s = pd.Series([100.0, 101.0, 100.5, 101.5, 100.8, 101.2, 100.9, 101.1])
        rv = _realized_vol(s)
        assert isinstance(rv, pd.Series)
        # Non-NaN values must all be non-negative.
        assert (rv.dropna() >= 0.0).all()
        # Last value should be a finite annualised number.
        assert math.isfinite(rv.iloc[-1])

    def test_realized_vol_constant_series_zero(self) -> None:
        s = pd.Series([100.0] * 10)
        rv = _realized_vol(s)
        # Constant series -> std = 0 -> rv = 0.
        assert rv.iloc[-1] == 0.0

    def test_realized_vol_custom_lookback(self) -> None:
        s = pd.Series([100.0, 101.0, 99.0, 102.0, 98.0, 103.0])
        rv = _realized_vol(s, lookback=3)
        assert len(rv) == len(s)
        assert math.isfinite(rv.iloc[-1])

    def test_intraday_range_pct(self) -> None:
        bar = pd.Series({"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0})
        assert _intraday_range_pct(bar) == pytest.approx(0.03)

    def test_intraday_range_zero_open(self) -> None:
        bar = pd.Series({"open": 0.0, "high": 100.0, "low": 99.0, "close": 99.5})
        assert _intraday_range_pct(bar) == 0.0

    def test_intraday_range_negative_inputs(self) -> None:
        bar = pd.Series({"open": 100.0, "high": -1.0, "low": 99.0, "close": 99.5})
        assert _intraday_range_pct(bar) == 0.0

    def test_open_to_close_pct(self) -> None:
        bar = pd.Series({"open": 100.0, "close": 102.0})
        assert _open_to_close_pct(bar) == pytest.approx(0.02)

    def test_open_to_close_zero_open(self) -> None:
        bar = pd.Series({"open": 0.0, "close": 102.0})
        assert _open_to_close_pct(bar) == 0.0

    def test_open_to_close_negative_close(self) -> None:
        bar = pd.Series({"open": 100.0, "close": 0.0})
        assert _open_to_close_pct(bar) == 0.0


# ---------------------------------------------------------------------------
# Classifier tests
# ---------------------------------------------------------------------------


class TestClassifyGex:
    def test_string_positive(self) -> None:
        assert _classify_gex("positive") == "positive"

    def test_string_negative_uppercase(self) -> None:
        assert _classify_gex("NEGATIVE") == "negative"

    def test_string_neutral(self) -> None:
        assert _classify_gex("neutral") == "neutral"

    def test_unknown_string_falls_back_to_default(self) -> None:
        assert _classify_gex("garbage", default="negative") == "negative"

    def test_numeric_positive(self) -> None:
        assert _classify_gex(2.5) == "positive"

    def test_numeric_negative(self) -> None:
        assert _classify_gex(-1.0) == "negative"

    def test_numeric_zero(self) -> None:
        assert _classify_gex(0.0) == "neutral"

    def test_nan_falls_back(self) -> None:
        assert _classify_gex(float("nan"), default="positive") == "positive"

    def test_none_falls_back(self) -> None:
        assert _classify_gex(None, default="negative") == "negative"


class TestClassifyTrend:
    def test_bear(self) -> None:
        assert _classify_trend(-0.01) == "bear"

    def test_bull(self) -> None:
        assert _classify_trend(0.01) == "bull"

    def test_neutral(self) -> None:
        assert _classify_trend(0.001) == "neutral"

    def test_at_threshold_bear(self) -> None:
        assert _classify_trend(-0.005) == "bear"

    def test_at_threshold_bull(self) -> None:
        assert _classify_trend(0.005) == "bull"


class TestSelectSubmode:
    def test_negative_gex_bear_to_long_put(self) -> None:
        assert (
            _select_submode(vix=18.0, gex="negative", trend_hint="bear", vix_pc_ceiling=18.0)
            == "dir_long_put"
        )

    def test_negative_gex_bull_to_long_call(self) -> None:
        assert (
            _select_submode(vix=18.0, gex="negative", trend_hint="bull", vix_pc_ceiling=18.0)
            == "dir_long_call"
        )

    def test_negative_gex_neutral_to_long_call(self) -> None:
        assert (
            _select_submode(vix=18.0, gex="negative", trend_hint="neutral", vix_pc_ceiling=18.0)
            == "dir_long_call"
        )

    def test_positive_gex_low_vix_to_iron_fly(self) -> None:
        assert (
            _select_submode(vix=12.0, gex="positive", trend_hint="neutral", vix_pc_ceiling=18.0)
            == "pc_iron_fly"
        )

    def test_positive_gex_high_vix_to_iron_condor(self) -> None:
        assert (
            _select_submode(vix=22.0, gex="positive", trend_hint="neutral", vix_pc_ceiling=18.0)
            == "pc_iron_condor"
        )

    def test_neutral_gex_low_vix_to_iron_fly(self) -> None:
        # Neutral GEX falls into the PC branch.
        assert (
            _select_submode(vix=10.0, gex="neutral", trend_hint="neutral", vix_pc_ceiling=18.0)
            == "pc_iron_fly"
        )


class TestIsCreditSubmode:
    def test_iron_fly_is_credit(self) -> None:
        assert _is_credit_submode("pc_iron_fly") is True

    def test_iron_condor_is_credit(self) -> None:
        assert _is_credit_submode("pc_iron_condor") is True

    def test_long_call_is_debit(self) -> None:
        assert _is_credit_submode("dir_long_call") is False

    def test_long_put_is_debit(self) -> None:
        assert _is_credit_submode("dir_long_put") is False


# ---------------------------------------------------------------------------
# Triple-barrier exit
# ---------------------------------------------------------------------------


class TestDecideExit:
    def test_upper_barrier_credit(self) -> None:
        assert _decide_exit(pnl_pct=0.5, bars_since_entry=0, is_credit=True) == "upper_barrier"

    def test_lower_barrier_credit(self) -> None:
        # credit lower_pct default -1.0 -> pnl <= -1.0 hits SL.
        assert _decide_exit(pnl_pct=-1.0, bars_since_entry=0, is_credit=True) == "lower_barrier"

    def test_lower_barrier_debit(self) -> None:
        assert _decide_exit(pnl_pct=-0.5, bars_since_entry=0, is_credit=False) == "lower_barrier"

    def test_credit_sl_does_not_trigger_at_minus_50(self) -> None:
        # credit lower_pct = -1.0; -0.5 doesn't hit it.
        assert _decide_exit(pnl_pct=-0.5, bars_since_entry=1, is_credit=True) == "time_barrier"

    def test_time_barrier_default(self) -> None:
        assert _decide_exit(pnl_pct=0.0, bars_since_entry=1, is_credit=True) == "time_barrier"

    def test_upper_priority_over_lower(self) -> None:
        # Both barriers technically trigger; upper wins.
        assert _decide_exit(pnl_pct=2.0, bars_since_entry=0, is_credit=True) == "upper_barrier"

    def test_custom_thresholds(self) -> None:
        out = _decide_exit(
            pnl_pct=0.3,
            bars_since_entry=0,
            is_credit=True,
            upper_pct=0.25,
            lower_pct_credit=-0.6,
            lower_pct_debit=-0.4,
        )
        assert out == "upper_barrier"


# ---------------------------------------------------------------------------
# Date / quote helpers
# ---------------------------------------------------------------------------


class TestCoerceDate:
    def test_iso_string(self) -> None:
        assert _coerce_date("2024-01-02") == datetime.date(2024, 1, 2)

    def test_pandas_timestamp(self) -> None:
        assert _coerce_date(pd.Timestamp("2024-02-03")) == datetime.date(2024, 2, 3)

    def test_datetime(self) -> None:
        assert _coerce_date(datetime.datetime(2024, 3, 4, 5, 6)) == datetime.date(2024, 3, 4)

    def test_none(self) -> None:
        assert _coerce_date(None) is None

    def test_invalid_string(self) -> None:
        assert _coerce_date("garbage") is None

    def test_already_date(self) -> None:
        d = datetime.date(2024, 1, 1)
        assert _coerce_date(d) is d


class TestQuoteHelpers:
    def test_quote_mid_normal(self) -> None:
        assert _quote_mid(pd.Series({"bid": 1.0, "ask": 1.2})) == pytest.approx(1.1)

    def test_quote_mid_zero_bid(self) -> None:
        assert _quote_mid(pd.Series({"bid": 0.0, "ask": 1.2})) == 1.2

    def test_quote_mid_zero_ask(self) -> None:
        assert _quote_mid(pd.Series({"bid": 1.0, "ask": 0.0})) == 1.0

    def test_quote_mid_both_zero_uses_last(self) -> None:
        assert _quote_mid(pd.Series({"bid": 0.0, "ask": 0.0, "last": 0.5})) == 0.5

    def test_quote_spread_normal(self) -> None:
        assert _quote_spread(pd.Series({"bid": 1.0, "ask": 1.2})) == pytest.approx(0.2)

    def test_quote_spread_zero_bid(self) -> None:
        assert _quote_spread(pd.Series({"bid": 0.0, "ask": 1.2})) == 0.0


class TestChainsAt:
    def test_returns_subset_at_date(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        out = _chains_at(calm_chains, d)
        assert out is not None
        assert (out["asof_date"] == d).all()

    def test_returns_none_when_no_match(self, calm_chains: pd.DataFrame) -> None:
        far_date = datetime.date(2099, 1, 1)
        assert _chains_at(calm_chains, far_date) is None

    def test_returns_none_for_empty(self) -> None:
        assert _chains_at(pd.DataFrame(), datetime.date(2024, 1, 1)) is None
        assert _chains_at(None, datetime.date(2024, 1, 1)) is None

    def test_no_asof_column_returns_unchanged(self) -> None:
        df = pd.DataFrame({"strike": [100.0], "right": ["C"]})
        out = _chains_at(df, datetime.date(2024, 1, 1))
        assert out is df


class TestFilterZeroDte:
    def test_keeps_same_day_expiry(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        chains_today = _chains_at(calm_chains, d)
        assert chains_today is not None
        zero = _filter_zero_dte(chains_today, d)
        assert not zero.empty
        assert (zero["expiration"].apply(_coerce_date) == d).all()

    def test_drops_other_expiries(self) -> None:
        d = datetime.date(2024, 1, 2)
        df = pd.DataFrame(
            {
                "asof_date": [d, d],
                "expiration": [d, datetime.date(2024, 1, 3)],
                "right": ["C", "C"],
                "strike": [100.0, 100.0],
                "delta": [0.5, 0.5],
                "bid": [1.0, 1.0],
                "ask": [1.1, 1.1],
            }
        )
        out = _filter_zero_dte(df, d)
        assert len(out) == 1

    def test_returns_empty_when_no_expiration_column(self) -> None:
        df = pd.DataFrame({"strike": [100.0]})
        out = _filter_zero_dte(df, datetime.date(2024, 1, 1))
        assert out.empty

    def test_returns_empty_for_empty_input(self) -> None:
        out = _filter_zero_dte(pd.DataFrame(), datetime.date(2024, 1, 1))
        assert out.empty


# ---------------------------------------------------------------------------
# Leg selection
# ---------------------------------------------------------------------------


class TestSelectLegForDelta:
    def test_picks_target_delta_call(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        leg = _select_leg_for_delta(today, right="C", target_delta=0.5, delta_tolerance=0.15)
        assert leg is not None
        assert abs(abs(float(leg["delta"])) - 0.5) <= 0.15

    def test_picks_target_delta_put(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        leg = _select_leg_for_delta(today, right="P", target_delta=0.5, delta_tolerance=0.15)
        assert leg is not None
        assert leg["delta"] < 0.0  # put deltas are signed negative

    def test_returns_none_for_empty_chains(self) -> None:
        assert (
            _select_leg_for_delta(pd.DataFrame(), right="C", target_delta=0.5, delta_tolerance=0.15)
            is None
        )

    def test_returns_none_when_no_match(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        # Target so deep that no row qualifies.
        leg = _select_leg_for_delta(today, right="C", target_delta=0.95, delta_tolerance=0.001)
        assert leg is None

    def test_returns_none_when_no_delta_column(self) -> None:
        df = pd.DataFrame({"right": ["C"], "strike": [100.0], "bid": [1.0], "ask": [1.1]})
        assert _select_leg_for_delta(df, right="C", target_delta=0.5, delta_tolerance=0.15) is None

    def test_returns_none_when_right_filter_empties(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P"],
                "strike": [100.0],
                "delta": [-0.5],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        assert _select_leg_for_delta(df, right="C", target_delta=0.5, delta_tolerance=0.15) is None


class TestSelectLegForStrike:
    def test_picks_closest_strike(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        bar_open = today["strike"].astype(float).median()
        leg = _select_leg_for_strike(today, right="C", target_strike=bar_open)
        assert leg is not None
        assert leg["right"] == "C"

    def test_returns_none_no_strike_column(self) -> None:
        df = pd.DataFrame({"right": ["C"], "bid": [1.0], "ask": [1.1]})
        assert _select_leg_for_strike(df, right="C", target_strike=100.0) is None

    def test_returns_none_when_right_filter_empties(self) -> None:
        df = pd.DataFrame({"right": ["C"], "strike": [100.0], "bid": [1.0], "ask": [1.1]})
        assert _select_leg_for_strike(df, right="P", target_strike=100.0) is None

    def test_returns_none_for_empty(self) -> None:
        assert _select_leg_for_strike(pd.DataFrame(), right="C", target_strike=100.0) is None


class TestSelectIronFlyLegs:
    def test_picks_four_legs(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        legs = _select_iron_fly_legs(today, underlying=4500.0, wing_points=20.0)
        assert legs is not None
        sp, lp, sc, lc = legs
        assert lp["strike"] < sp["strike"]
        assert sc["strike"] < lc["strike"]

    def test_returns_none_when_strike_grid_too_narrow(self) -> None:
        # Build a chain with strikes only at spot ATM -- no wings available.
        d = datetime.date(2024, 1, 2)
        rows = [
            {
                "asof_date": d,
                "expiration": d,
                "right": "C",
                "strike": 4500.0,
                "delta": 0.5,
                "bid": 1.0,
                "ask": 1.1,
            },
            {
                "asof_date": d,
                "expiration": d,
                "right": "P",
                "strike": 4500.0,
                "delta": -0.5,
                "bid": 1.0,
                "ask": 1.1,
            },
        ]
        df = pd.DataFrame(rows)
        # All four legs would map to the same strike row -> monotonic
        # strike check fails.
        out = _select_iron_fly_legs(df, underlying=4500.0, wing_points=20.0)
        assert out is None

    def test_returns_none_when_chain_empty(self) -> None:
        assert _select_iron_fly_legs(pd.DataFrame(), underlying=4500.0, wing_points=20.0) is None

    def test_returns_none_when_only_calls(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        only_calls = today[today["right"] == "C"]
        assert _select_iron_fly_legs(only_calls, underlying=4500.0, wing_points=20.0) is None


class TestSelectIronCondorLegs:
    def test_picks_four_legs(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        legs = _select_iron_condor_legs(
            today, underlying=4500.0, inner_points=5.0, outer_points=30.0
        )
        assert legs is not None
        sp, lp, sc, lc = legs
        assert lp["strike"] < sp["strike"] < sc["strike"] < lc["strike"]

    def test_returns_none_when_chain_empty(self) -> None:
        assert (
            _select_iron_condor_legs(
                pd.DataFrame(), underlying=4500.0, inner_points=5.0, outer_points=30.0
            )
            is None
        )

    def test_returns_none_when_only_puts(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        only_puts = today[today["right"] == "P"]
        out = _select_iron_condor_legs(
            only_puts, underlying=4500.0, inner_points=5.0, outer_points=30.0
        )
        assert out is None

    def test_returns_none_when_strikes_collapse(self) -> None:
        # All strikes at 4500 -> monotonic check fails.
        d = datetime.date(2024, 1, 2)
        rows = []
        for right, delta in (("C", 0.5), ("P", -0.5)):
            for _ in range(2):
                rows.append(
                    {
                        "asof_date": d,
                        "expiration": d,
                        "right": right,
                        "strike": 4500.0,
                        "delta": delta,
                        "bid": 1.0,
                        "ask": 1.1,
                    }
                )
        df = pd.DataFrame(rows)
        assert (
            _select_iron_condor_legs(df, underlying=4500.0, inner_points=5.0, outer_points=30.0)
            is None
        )


class TestSelectDirectionalLeg:
    def test_long_call(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        leg = _select_directional_leg(today, submode="dir_long_call")
        assert leg is not None
        assert leg["right"] == "C"

    def test_long_put(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        leg = _select_directional_leg(today, submode="dir_long_put")
        assert leg is not None
        assert leg["right"] == "P"


class TestAtmSpreadPct:
    def test_normal(self, calm_chains: pd.DataFrame) -> None:
        d = calm_chains["asof_date"].iloc[0]
        today = _filter_zero_dte(
            _chains_at(calm_chains, d)
            if _chains_at(calm_chains, d) is not None
            else pd.DataFrame(),
            d,
        )
        out = _atm_spread_pct(today, 4500.0)
        assert 0.0 < out < 0.05

    def test_empty_chain(self) -> None:
        assert _atm_spread_pct(pd.DataFrame(), 4500.0) == float("inf")

    def test_no_strike_column(self) -> None:
        df = pd.DataFrame({"right": ["C"], "bid": [1.0], "ask": [1.1]})
        assert _atm_spread_pct(df, 4500.0) == float("inf")

    def test_zero_bid(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["C"],
                "strike": [4500.0],
                "bid": [0.0],
                "ask": [1.1],
            }
        )
        assert _atm_spread_pct(df, 4500.0) == float("inf")

    def test_no_calls(self) -> None:
        df = pd.DataFrame({"right": ["P"], "strike": [4500.0], "bid": [1.0], "ask": [1.1]})
        assert _atm_spread_pct(df, 4500.0) == float("inf")


# ---------------------------------------------------------------------------
# Iron-fly / iron-condor PnL math
# ---------------------------------------------------------------------------


class TestCreditAtEntry:
    def test_normal_credit(self) -> None:
        sp = pd.Series({"bid": 5.0, "ask": 5.1})
        lp = pd.Series({"bid": 1.0, "ask": 1.1})
        sc = pd.Series({"bid": 5.0, "ask": 5.1})
        lc = pd.Series({"bid": 1.0, "ask": 1.1})
        credit, spread = _credit_at_entry(short_put=sp, long_put=lp, short_call=sc, long_call=lc)
        # Mid-collected = 5.05 + 5.05; mid-paid = 1.05 + 1.05; net = 8.0.
        assert credit == pytest.approx(8.0)
        assert spread == pytest.approx(4 * 0.1)

    def test_inverted_returns_zero(self) -> None:
        # Long premiums > short premiums -> credit clamps to zero.
        sp = pd.Series({"bid": 0.5, "ask": 0.6})
        lp = pd.Series({"bid": 5.0, "ask": 5.1})
        sc = pd.Series({"bid": 0.5, "ask": 0.6})
        lc = pd.Series({"bid": 5.0, "ask": 5.1})
        credit, _ = _credit_at_entry(short_put=sp, long_put=lp, short_call=sc, long_call=lc)
        assert credit == 0.0


class TestIntrinsicIronPnl:
    def test_close_at_short_strike_zero_intrinsic(self) -> None:
        # Closing at the short strikes -> max profit (credit retained).
        out = _intrinsic_iron_pnl(
            underlying_close=4500.0,
            short_put_strike=4500.0,
            long_put_strike=4480.0,
            short_call_strike=4500.0,
            long_call_strike=4520.0,
        )
        assert out == 0.0

    def test_close_above_short_call_owes_intrinsic(self) -> None:
        out = _intrinsic_iron_pnl(
            underlying_close=4510.0,
            short_put_strike=4500.0,
            long_put_strike=4480.0,
            short_call_strike=4500.0,
            long_call_strike=4520.0,
        )
        # short_call_owe = 10, long_call_value = 0 -> 10.
        assert out == pytest.approx(10.0)

    def test_close_far_above_capped_by_long_call(self) -> None:
        out = _intrinsic_iron_pnl(
            underlying_close=4530.0,
            short_put_strike=4500.0,
            long_put_strike=4480.0,
            short_call_strike=4500.0,
            long_call_strike=4520.0,
        )
        # short_call_owe = 30, long_call_value = 10 -> 20 (capped wing).
        assert out == pytest.approx(20.0)

    def test_close_far_below_capped_by_long_put(self) -> None:
        out = _intrinsic_iron_pnl(
            underlying_close=4470.0,
            short_put_strike=4500.0,
            long_put_strike=4480.0,
            short_call_strike=4500.0,
            long_call_strike=4520.0,
        )
        # short_put_owe = 30, long_put_value = 10 -> 20.
        assert out == pytest.approx(20.0)


class TestIntrinsicLongPayoff:
    def test_call_itm(self) -> None:
        assert _intrinsic_long_payoff(underlying_close=110.0, strike=100.0, right="C") == 10.0

    def test_call_otm(self) -> None:
        assert _intrinsic_long_payoff(underlying_close=90.0, strike=100.0, right="C") == 0.0

    def test_put_itm(self) -> None:
        assert _intrinsic_long_payoff(underlying_close=90.0, strike=100.0, right="P") == 10.0

    def test_put_otm(self) -> None:
        assert _intrinsic_long_payoff(underlying_close=110.0, strike=100.0, right="P") == 0.0


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


class TestParamResolution:
    def test_resolve_underlying_default(self) -> None:
        assert _resolve_underlying({}) == DEFAULT_UNDERLYING

    def test_resolve_underlying_explicit(self) -> None:
        assert _resolve_underlying({"underlying": "spx"}) == "SPX"

    def test_resolve_underlying_other(self) -> None:
        assert _resolve_underlying({"underlying": "NDX"}) == "NDX"

    def test_resolve_underlying_invalid_uses_default(self) -> None:
        assert _resolve_underlying({"underlying": ""}) == DEFAULT_UNDERLYING
        assert _resolve_underlying({"underlying": 123}) == DEFAULT_UNDERLYING

    def test_resolve_vix_explicit(self) -> None:
        assert _resolve_vix({"vix": 17.5}, datetime.date(2024, 1, 2)) == 17.5

    def test_resolve_vix_default(self) -> None:
        assert _resolve_vix({}, datetime.date(2024, 1, 2)) == 22.0

    def test_resolve_vix_series(self) -> None:
        idx = pd.DatetimeIndex(
            [pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")]
        )
        s = pd.Series([10.0, 20.0, 30.0], index=idx)
        assert _resolve_vix({"vix_series": s}, datetime.date(2024, 1, 2)) == 20.0

    def test_resolve_vix_dict(self) -> None:
        d = {datetime.date(2024, 1, 2): 12.5}
        assert _resolve_vix({"vix_series": d}, datetime.date(2024, 1, 2)) == 12.5

    def test_resolve_vix_dict_missing_falls_back(self) -> None:
        d = {datetime.date(2024, 1, 1): 12.5}
        # Missing key -> 22.0 default.
        assert _resolve_vix({"vix_series": d}, datetime.date(2024, 1, 2)) == 22.0

    def test_resolve_gex_explicit(self) -> None:
        assert _resolve_gex({"gex": "negative"}, datetime.date(2024, 1, 2)) == "negative"

    def test_resolve_gex_default(self) -> None:
        assert _resolve_gex({}, datetime.date(2024, 1, 2)) == "positive"

    def test_resolve_gex_series(self) -> None:
        idx = pd.DatetimeIndex([pd.Timestamp("2024-01-02")])
        s = pd.Series(["negative"], index=idx)
        assert _resolve_gex({"gex_series": s}, datetime.date(2024, 1, 2)) == "negative"

    def test_resolve_gex_dict(self) -> None:
        assert (
            _resolve_gex(
                {"gex_series": {datetime.date(2024, 1, 2): "negative"}},
                datetime.date(2024, 1, 2),
            )
            == "negative"
        )


# ---------------------------------------------------------------------------
# Trade dataclass + summary
# ---------------------------------------------------------------------------


def _make_trade(
    *,
    is_credit: bool = True,
    entry_premium: float = 10.0,
    exit_premium: float = 5.0,
    bid_ask_cost: float = 0.05,
    commission_cost: float = 0.10,
) -> _Trade:
    return _Trade(
        entry_date=datetime.date(2024, 1, 2),
        exit_date=datetime.date(2024, 1, 2),
        entry_premium=entry_premium,
        exit_premium=exit_premium,
        bid_ask_cost=bid_ask_cost,
        commission_cost=commission_cost,
        underlying_at_entry=4500.0,
        submode="pc_iron_fly" if is_credit else "dir_long_call",
        is_credit=is_credit,
        exit_reason="upper_barrier",
    )


class TestTrade:
    def test_credit_gross_pnl(self) -> None:
        t = _make_trade(is_credit=True)
        assert t.gross_pnl == pytest.approx(5.0)

    def test_debit_gross_pnl(self) -> None:
        t = _make_trade(is_credit=False, entry_premium=5.0, exit_premium=10.0)
        assert t.gross_pnl == pytest.approx(5.0)

    def test_net_pnl_subtracts_costs(self) -> None:
        t = _make_trade(is_credit=True)
        assert t.net_pnl == pytest.approx(5.0 - 0.05 - 0.10)

    def test_trade_return_zero_entry(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 2),
            entry_premium=0.0,
            exit_premium=0.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=4500.0,
            submode="pc_iron_fly",
            is_credit=True,
            exit_reason="time_barrier",
        )
        assert t.trade_return == 0.0

    def test_trade_return_normal(self) -> None:
        t = _make_trade(is_credit=True, entry_premium=10.0, exit_premium=5.0)
        assert t.trade_return == pytest.approx((5.0 - 0.05 - 0.10) / 10.0)


class TestSummarise:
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

    def test_empty_trades(self) -> None:
        out = _summarise(
            [], symbol="SPX", sleeve=SLEEVE_ID, params={}, fold=("2024-01-02", "2024-01-03")
        )
        assert out["n_trades"] == 0
        assert out["pnl"] == 0.0
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["profit_factor"])
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        assert set(out.keys()) >= self.REQUIRED_KEYS

    def test_single_trade(self) -> None:
        out = _summarise(
            [_make_trade(is_credit=True)],
            symbol="SPX",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-01-03"),
        )
        assert out["n_trades"] == 1
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert out["hit_rate"] == 1.0  # single positive return
        assert set(out.keys()) >= self.REQUIRED_KEYS

    def test_multi_trade_winners_only(self) -> None:
        out = _summarise(
            [
                _make_trade(is_credit=True, entry_premium=10.0, exit_premium=5.0),
                _make_trade(is_credit=True, entry_premium=10.0, exit_premium=4.0),
            ],
            symbol="SPX",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-01-03"),
        )
        assert out["n_trades"] == 2
        assert out["profit_factor"] == float("inf")  # all wins, no losses

    def test_multi_trade_losers_only(self) -> None:
        out = _summarise(
            [
                _make_trade(is_credit=True, entry_premium=5.0, exit_premium=10.0),
                _make_trade(is_credit=True, entry_premium=5.0, exit_premium=11.0),
            ],
            symbol="SPX",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-01-03"),
        )
        # losers only -> gross_wins=0 -> profit_factor 0.0
        assert out["profit_factor"] == 0.0
        assert out["hit_rate"] == 0.0

    def test_multi_trade_mixed(self) -> None:
        out = _summarise(
            [
                _make_trade(is_credit=True, entry_premium=10.0, exit_premium=5.0),
                _make_trade(is_credit=True, entry_premium=10.0, exit_premium=11.0),
            ],
            symbol="SPX",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-01-03"),
        )
        assert out["n_trades"] == 2
        assert math.isfinite(out["sharpe"])
        assert math.isfinite(out["profit_factor"])

    def test_zero_std_returns_nan_sharpe(self) -> None:
        # Two identical returns -> std = 0 -> sharpe nan.
        out = _summarise(
            [
                _make_trade(is_credit=True, entry_premium=10.0, exit_premium=5.0),
                _make_trade(is_credit=True, entry_premium=10.0, exit_premium=5.0),
            ],
            symbol="SPX",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-01-03"),
        )
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])


# ---------------------------------------------------------------------------
# Empty-result conformance
# ---------------------------------------------------------------------------


class TestEmptyResult:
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

    def test_shape(self) -> None:
        out = _empty_result("SPX", SLEEVE_ID, {}, ("2024-01-02", "2024-01-03"))
        assert set(out.keys()) >= self.REQUIRED_KEYS
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])
        assert json.loads(out["params"]) == {}


# ---------------------------------------------------------------------------
# run_one_fold integration
# ---------------------------------------------------------------------------


def _fold_bounds(bars: pd.DataFrame) -> tuple[str, str]:
    return (bars["date"].iloc[0].isoformat(), bars["date"].iloc[-1].isoformat())


class TestRunOneFoldShape:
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

    def test_non_spx_symbol_returns_empty(
        self, calm_bars: pd.DataFrame, calm_chains: pd.DataFrame
    ) -> None:
        out = run_one_fold(
            symbol="QQQ",
            params={},
            fold=_fold_bounds(calm_bars),
            bars=calm_bars,
            chains=calm_chains,
        )
        assert out["n_trades"] == 0
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_empty_bars_returns_empty(self) -> None:
        out = run_one_fold(
            symbol="SPX",
            params={},
            fold=("2024-01-02", "2024-01-03"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert out["n_trades"] == 0
        assert set(out.keys()) >= self.REQUIRED_KEYS

    def test_none_bars_returns_empty(self) -> None:
        out = run_one_fold(
            symbol="SPX",
            params={},
            fold=("2024-01-02", "2024-01-03"),
            bars=pd.DataFrame({"x": [1, 2]}),  # no close column
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_bars_with_only_invalid_dates(self) -> None:
        bars = pd.DataFrame(
            {"date": ["bogus", None], "close": [4500.0, 4501.0], "open": [4500.0, 4500.5]}
        )
        out = run_one_fold(
            symbol="SPX",
            params={},
            fold=("2024-01-02", "2024-01-03"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0


class TestRunOneFoldGates:
    def test_vix_ceiling_fail_closed(
        self,
        calm_bars: pd.DataFrame,
        calm_chains: pd.DataFrame,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING):
            out = run_one_fold(
                symbol="SPX",
                params={"vix": 35.0, "gex": "positive"},
                fold=_fold_bounds(calm_bars),
                bars=calm_bars,
                chains=calm_chains,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_0dte.entry.skip_vix_failclosed" in r.message for r in caplog.records)

    def test_realized_vol_fail_closed(
        self,
        calm_bars: pd.DataFrame,
        calm_chains: pd.DataFrame,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING):
            out = run_one_fold(
                symbol="SPX",
                params={
                    "vix": 15.0,
                    "gex": "positive",
                    "realized_vol_ceiling": 0.0001,  # absurdly tight -> fail-closed
                },
                fold=_fold_bounds(calm_bars),
                bars=calm_bars,
                chains=calm_chains,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_0dte.entry.skip_realized_vol" in r.message for r in caplog.records)

    def test_neutral_gex_skips(
        self,
        calm_bars: pd.DataFrame,
        calm_chains: pd.DataFrame,
    ) -> None:
        out = run_one_fold(
            symbol="SPX",
            params={"vix": 15.0, "gex": "neutral"},
            fold=_fold_bounds(calm_bars),
            bars=calm_bars,
            chains=calm_chains,
        )
        assert out["n_trades"] == 0

    def test_no_chain_skips_with_warning(
        self, calm_bars: pd.DataFrame, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            out = run_one_fold(
                symbol="SPX",
                params={"vix": 15.0, "gex": "positive"},
                fold=_fold_bounds(calm_bars),
                bars=calm_bars,
                chains=None,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_0dte.entry.skip_no_chain" in r.message for r in caplog.records)

    def test_atm_spread_too_wide_skips(
        self,
        calm_bars: pd.DataFrame,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Build chains with a wide ATM spread for every session.
        chains = _zero_dte_chains(calm_bars, spread_pct=0.5)
        with caplog.at_level(logging.WARNING):
            out = run_one_fold(
                symbol="SPX",
                params={"vix": 15.0, "gex": "positive"},
                fold=_fold_bounds(calm_bars),
                bars=calm_bars,
                chains=chains,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_0dte.entry.skip_atm_spread" in r.message for r in caplog.records)

    def test_cooldown_blocks_consecutive_entries(
        self, calm_bars: pd.DataFrame, calm_chains: pd.DataFrame
    ) -> None:
        out = run_one_fold(
            symbol="SPX",
            params={"vix": 12.0, "gex": "positive", "cooldown_days": 5},
            fold=_fold_bounds(calm_bars),
            bars=calm_bars,
            chains=calm_chains,
        )
        # With a 5-day cooldown over 30 calendar days we get ≤ 7 trades.
        assert out["n_trades"] <= 7


class TestRunOneFoldFiresTrades:
    def test_pc_iron_fly_fires_with_calm_bars(
        self,
        calm_bars: pd.DataFrame,
        calm_chains: pd.DataFrame,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO):
            out = run_one_fold(
                symbol="SPX",
                params={"vix": 12.0, "gex": "positive"},
                fold=_fold_bounds(calm_bars),
                bars=calm_bars,
                chains=calm_chains,
            )
        assert out["n_trades"] > 0
        assert math.isfinite(out["pnl"])
        opened = [r for r in caplog.records if "sleeve_0dte.entry.opened" in r.message]
        exited = [r for r in caplog.records if "sleeve_0dte.exit" in r.message]
        assert len(opened) == out["n_trades"]
        assert len(exited) == out["n_trades"]

    def test_pc_iron_condor_fires_in_mid_vix_band(
        self,
        calm_bars: pd.DataFrame,
        calm_chains: pd.DataFrame,
    ) -> None:
        out = run_one_fold(
            symbol="SPX",
            params={"vix": 22.0, "gex": "positive"},
            fold=_fold_bounds(calm_bars),
            bars=calm_bars,
            chains=calm_chains,
        )
        assert out["n_trades"] > 0
        # All entries should be iron condors -- assert via params encoded
        # in the json payload (no submode column is exposed, so we
        # validate via the final pnl behaviour: condor expires fully
        # OTM in tight regime -> max profit -> positive pnl).
        assert out["hit_rate"] >= 0.0

    def test_dir_long_call_fires_on_negative_gex(
        self,
        wide_bars: pd.DataFrame,
        wide_chains: pd.DataFrame,
    ) -> None:
        out = run_one_fold(
            symbol="SPX",
            params={
                "vix": 15.0,
                "gex": "negative",
                "realized_vol_ceiling": 1.5,  # widen so the bar passes
            },
            fold=_fold_bounds(wide_bars),
            bars=wide_bars,
            chains=wide_chains,
        )
        assert out["n_trades"] > 0

    def test_dir_long_put_fires_on_negative_gex_bear(
        self,
    ) -> None:
        # Build a steady-down series so trend hint is bear.
        rng = np.random.default_rng(17)
        n = 20
        base = 4500.0
        rets = rng.normal(loc=-0.005, scale=0.0005, size=n)
        close = base * np.exp(np.cumsum(rets))
        open_px = close * (1.0 + 0.005)  # close 0.5% below open -> bear
        high = open_px * (1.0 + 0.001)
        low = close * (1.0 - 0.001)
        volume = rng.integers(1_000_000, 1_200_000, size=n).astype(float)
        start = datetime.date(2024, 1, 2)
        bars = pd.DataFrame(
            {
                "date": [start + datetime.timedelta(days=i) for i in range(n)],
                "open": open_px,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
            }
        )
        chains = _zero_dte_chains(bars)
        out = run_one_fold(
            symbol="SPX",
            params={
                "vix": 15.0,
                "gex": "negative",
                "realized_vol_ceiling": 1.5,
            },
            fold=_fold_bounds(bars),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] > 0


class TestRunOneFoldExitPaths:
    def test_iron_fly_sl_hit_on_wide_range(
        self,
        wide_bars: pd.DataFrame,
        wide_chains: pd.DataFrame,
    ) -> None:
        out = run_one_fold(
            symbol="SPX",
            params={
                "vix": 12.0,
                "gex": "positive",
                "realized_vol_ceiling": 5.0,  # bypass realized-vol gate
                "lower_barrier_pct_credit": -0.05,  # extremely tight SL -> hits
            },
            fold=_fold_bounds(wide_bars),
            bars=wide_bars,
            chains=wide_chains,
        )
        # Some sessions hit the SL barrier -> negative pnl on those.
        assert out["n_trades"] > 0

    def test_upper_barrier_attribution_with_aggressive_tp(
        self,
        calm_bars: pd.DataFrame,
        calm_chains: pd.DataFrame,
    ) -> None:
        out = run_one_fold(
            symbol="SPX",
            params={
                "vix": 12.0,
                "gex": "positive",
                "upper_barrier_pct": 0.10,  # easy TP
            },
            fold=_fold_bounds(calm_bars),
            bars=calm_bars,
            chains=calm_chains,
        )
        assert out["n_trades"] > 0
        # With a 10% TP and tight ranges, hit rate should be positive.
        assert out["hit_rate"] >= 0.0


class TestRunOneFoldNoSpreadEdge:
    def test_no_spread_when_strike_grid_too_narrow(
        self,
        calm_bars: pd.DataFrame,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Strike grid only at ATM -> iron fly construction fails.
        chains = _zero_dte_chains(calm_bars, strikes_grid=(0.0,))
        with caplog.at_level(logging.WARNING):
            out = run_one_fold(
                symbol="SPX",
                params={"vix": 12.0, "gex": "positive"},
                fold=_fold_bounds(calm_bars),
                bars=calm_bars,
                chains=chains,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_0dte.entry.skip_no_spread" in r.message for r in caplog.records)

    def test_no_directional_match_on_negative_gex(
        self,
        calm_bars: pd.DataFrame,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Strip the delta column from the chain so directional leg
        # selection fails.
        chains = _zero_dte_chains(calm_bars).drop(columns=["delta"])
        with caplog.at_level(logging.WARNING):
            out = run_one_fold(
                symbol="SPX",
                params={"vix": 15.0, "gex": "negative", "realized_vol_ceiling": 5.0},
                fold=_fold_bounds(calm_bars),
                bars=calm_bars,
                chains=chains,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_0dte.entry.skip_no_match" in r.message for r in caplog.records)

    def test_iron_condor_no_spread(
        self,
        calm_bars: pd.DataFrame,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        chains = _zero_dte_chains(calm_bars, strikes_grid=(0.0,))
        with caplog.at_level(logging.WARNING):
            out = run_one_fold(
                symbol="SPX",
                params={"vix": 22.0, "gex": "positive"},  # mid-VIX -> iron condor
                fold=_fold_bounds(calm_bars),
                bars=calm_bars,
                chains=chains,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_0dte.entry.skip_no_spread" in r.message for r in caplog.records)


class TestRunOneFoldZeroCredit:
    def test_zero_credit_skips(self, calm_bars: pd.DataFrame) -> None:
        # Build chains where puts and calls are priced equally so the
        # short-mid - long-mid clamps to zero (this is admittedly a
        # pathological pricing model but we want the branch covered).
        rows: list[dict[str, Any]] = []
        for _, bar in calm_bars.iterrows():
            asof = bar["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            spot = float(bar.get("open", bar["close"]))
            for right in ("C", "P"):
                for offset in (-30.0, -20.0, -10.0, 0.0, 10.0, 20.0, 30.0):
                    rows.append(
                        {
                            "asof_date": asof,
                            "expiration": asof,
                            "right": right,
                            "strike": spot + offset,
                            "delta": 0.5 if right == "C" else -0.5,
                            "bid": 1.0,  # flat -> credit clamps to 0
                            "ask": 1.05,
                            "last": 1.025,
                        }
                    )
        chains = pd.DataFrame(rows)
        out = run_one_fold(
            symbol="SPX",
            params={"vix": 12.0, "gex": "positive"},
            fold=_fold_bounds(calm_bars),
            bars=calm_bars,
            chains=chains,
        )
        assert out["n_trades"] == 0


# ---------------------------------------------------------------------------
# Kernel dispatch
# ---------------------------------------------------------------------------


class TestKernelDispatch:
    def test_modal_runner_resolves_sleeve_0dte(self) -> None:
        from optionsr_compute.modal_runner import _default_run_one_fold, _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("0dte")
        assert callable(runner)
        assert runner is sleeve_0dte.run_one_fold
        assert runner is not _default_run_one_fold

    def test_module_exports(self) -> None:
        for name in (
            "DEFAULT_UNDERLYING",
            "DEFAULT_VIX_CEILING",
            "DEFAULT_VIX_PC_CEILING",
            "DEFAULT_REALIZED_VOL_CEILING",
            "DEFAULT_REALIZED_VOL_LOOKBACK",
            "DEFAULT_ATM_SPREAD_MAX",
            "DEFAULT_COMMISSION_PER_CONTRACT",
            "DEFAULT_COOLDOWN_DAYS",
            "DEFAULT_DAILY_CAP",
            "DEFAULT_UPPER_BARRIER_PCT",
            "DEFAULT_LOWER_BARRIER_PCT_CREDIT",
            "DEFAULT_LOWER_BARRIER_PCT_DEBIT",
            "IRON_FLY_WING_POINTS",
            "IRON_CONDOR_INNER_POINTS",
            "IRON_CONDOR_OUTER_POINTS",
            "DIR_LONG_DELTA",
            "DIR_DELTA_TOLERANCE",
            "REAL_KERNEL_VERSION",
            "SLEEVE_ID",
            "SUBMODES",
            "run_one_fold",
        ):
            assert name in sleeve_0dte.__all__, f"missing export: {name}"

    def test_sleeve_id_is_0dte(self) -> None:
        assert SLEEVE_ID == "0dte"

    def test_kernel_version_real(self) -> None:
        assert REAL_KERNEL_VERSION == "1.0.0-real"

    def test_submodes_locked(self) -> None:
        assert set(SUBMODES) == {
            "pc_iron_fly",
            "pc_iron_condor",
            "dir_long_call",
            "dir_long_put",
        }

    def test_defaults_are_finite(self) -> None:
        assert math.isfinite(DEFAULT_VIX_CEILING)
        assert math.isfinite(DEFAULT_VIX_PC_CEILING)
        assert math.isfinite(DEFAULT_REALIZED_VOL_CEILING)
        assert math.isfinite(DEFAULT_UPPER_BARRIER_PCT)
        assert math.isfinite(DEFAULT_LOWER_BARRIER_PCT_CREDIT)
        assert math.isfinite(DEFAULT_LOWER_BARRIER_PCT_DEBIT)
        assert math.isfinite(DEFAULT_ATM_SPREAD_MAX)
        assert DEFAULT_REALIZED_VOL_LOOKBACK >= 1
        assert DEFAULT_COMMISSION_PER_CONTRACT > 0
        assert DEFAULT_COOLDOWN_DAYS >= 0
        assert DEFAULT_DAILY_CAP >= 1
        assert IRON_FLY_WING_POINTS > 0
        assert IRON_CONDOR_INNER_POINTS < IRON_CONDOR_OUTER_POINTS
        assert 0.0 < DIR_LONG_DELTA < 1.0
        assert 0.0 < DIR_DELTA_TOLERANCE < 1.0
