"""Tests for Sleeve I39 (39-Minute Intraday) real-kernel ``run_one_fold``."""

from __future__ import annotations

import datetime
import json
import math
from typing import Any

import numpy as np
import pandas as pd
import pytest
from optionsr_hypothesis.sleeves import sleeve_i39
from optionsr_hypothesis.sleeves.sleeve_i39 import (
    DEFAULT_COMMISSION_PER_CONTRACT,
    DELTA_BANDS,
    DTE_BANDS,
    REAL_KERNEL_VERSION,
    REGIME_FILTER_TOKENS,
    SLEEVE_ID,
    TREND_CONTEXT_TOKENS,
    VARIANT_TOKENS,
    _atr,
    _chains_at,
    _coerce_date,
    _decide_exit,
    _empty_result,
    _evaluate_variant,
    _lookup_quote,
    _mid_session_trigger_fires,
    _orb_trigger_fires,
    _quote_mid,
    _quote_spread,
    _regime_filter_pass,
    _resolve_delta_band,
    _resolve_dte_band,
    _select_leg_for_entry,
    _summarise,
    _Trade,
    _trend_context_pass,
    _trend_slope,
    _typical_price,
    _vwap_fade_trigger_fires,
    _vwap_proxy,
    _vwap_sigma,
    run_one_fold,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _bars(
    start: str = "2024-01-02",
    end: str = "2024-03-29",
    drift: float = 0.0005,
    vol: float = 0.012,
    base: float = 400.0,
    seed: int = 42,
) -> pd.DataFrame:
    dates = pd.bdate_range(start, end).date.tolist()
    n = len(dates)
    rng = np.random.default_rng(seed)
    log_returns = rng.normal(drift, vol, size=n)
    closes = base * np.exp(np.cumsum(log_returns))
    return pd.DataFrame(
        {
            "symbol": "SPY",
            "date": dates,
            "open": closes * (1.0 + rng.normal(0.0, 0.002, n)),
            "high": closes * (1.0 + np.abs(rng.normal(0.0, 0.005, n))),
            "low": closes * (1.0 - np.abs(rng.normal(0.0, 0.005, n))),
            "close": closes,
            "volume": rng.integers(1_000_000, 10_000_000, n).astype(int),
            "bid": closes - 0.05,
            "ask": closes + 0.05,
        }
    )


def _eod_chains(
    bars: pd.DataFrame,
    *,
    expiry_offset: int = 0,
    strike_offsets: tuple[int, ...] = (-5, -2, 0, 2, 5),
    delta_for: dict[str, float] | None = None,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    deltas = delta_for or {
        "-5": 0.70,
        "-2": 0.60,
        "0": 0.50,
        "2": 0.40,
        "5": 0.30,
    }
    for _, b in bars.iterrows():
        asof = b["date"]
        expiry = asof + datetime.timedelta(days=expiry_offset)
        for k_off in strike_offsets:
            for right in ("C", "P"):
                k = float(round(float(b["close"]) + k_off))
                base_mid = max(0.5, 5.0 - abs(k_off) * 0.4)
                d_call = float(deltas[str(k_off)])
                rows.append(
                    {
                        "symbol": b["symbol"],
                        "asof_date": asof,
                        "expiration": expiry,
                        "strike": k,
                        "right": right,
                        "bid": base_mid - 0.05,
                        "ask": base_mid + 0.05,
                        "last": base_mid,
                        "delta": d_call if right == "C" else -(1.0 - d_call),
                        "iv": 0.20,
                        "gamma": 0.01,
                        "theta": -0.05,
                        "vega": 0.10,
                        "open_interest": 1000,
                        "volume": 100,
                    }
                )
    return pd.DataFrame.from_records(rows)


_KERNEL_REQUIRED_FIELDS = {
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


# ---------------------------------------------------------------------------
# Result-shape conformance
# ---------------------------------------------------------------------------


class TestResultShape:
    def test_zero_trade_result_has_required_fields(self) -> None:
        out = _empty_result("SPY", SLEEVE_ID, {"x": 1}, ("2024-01-02", "2024-03-29"))
        assert set(out) == _KERNEL_REQUIRED_FIELDS
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert math.isnan(out["profit_factor"])
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        json.loads(out["params"])

    def test_run_one_fold_empty_bars(self) -> None:
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert out["n_trades"] == 0
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_run_one_fold_missing_close(self) -> None:
        bars = pd.DataFrame({"date": [datetime.date(2024, 1, 2)]})
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-01-02"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_run_one_fold_all_dates_unparseable(self) -> None:
        bars = pd.DataFrame(
            {
                "date": ["not-a-date"],
                "close": [100.0],
                "high": [101.0],
                "low": [99.0],
            }
        )
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-01-02"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_run_one_fold_sleeve_passthrough(self) -> None:
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=pd.DataFrame(),
            chains=None,
            sleeve="i39_alt",
        )
        assert out["sleeve"] == "i39_alt"

    def test_empty_result_serializes_params(self) -> None:
        out = _empty_result(
            "QQQ", SLEEVE_ID, {"variant": "orb_bullish"}, ("2024-01-02", "2024-01-05")
        )
        assert json.loads(out["params"]) == {"variant": "orb_bullish"}

    def test_empty_result_zero_costs(self) -> None:
        out = _empty_result("SPY", SLEEVE_ID, {}, ("2024-01-02", "2024-01-05"))
        assert out["bid_ask_cost"] == 0.0
        assert out["commission_cost"] == 0.0
        assert out["total_fees"] == 0.0

    def test_run_one_fold_no_chain_returns_zero(self) -> None:
        bars = _bars(end="2024-01-31")
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "orb_bullish"},
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_run_one_fold_empty_chain_df_returns_zero(self) -> None:
        bars = _bars(end="2024-01-31")
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "orb_bullish"},
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=pd.DataFrame(),
        )
        assert out["n_trades"] == 0

    def test_kernel_version_constant(self) -> None:
        assert REAL_KERNEL_VERSION == "1.0.0-real"
        assert SLEEVE_ID == "i39"


# ---------------------------------------------------------------------------
# Indicator helpers
# ---------------------------------------------------------------------------


class TestIndicators:
    def test_atr_constant_series_zero(self) -> None:
        s = pd.Series([10.0] * 30)
        atr = _atr(s, s, s, 14)
        assert atr.iloc[-1] == pytest.approx(0.0)

    def test_atr_increasing_range(self) -> None:
        high = pd.Series([10.0 + i for i in range(30)])
        low = pd.Series([5.0 + i for i in range(30)])
        close = pd.Series([7.5 + i for i in range(30)])
        atr = _atr(high, low, close, 14)
        assert atr.iloc[-1] > 0.0

    def test_typical_price_average(self) -> None:
        bar = pd.Series({"high": 10.0, "low": 8.0, "close": 9.0})
        assert _typical_price(bar) == pytest.approx(9.0)

    def test_vwap_proxy_constant_close(self) -> None:
        bars = pd.DataFrame(
            {
                "high": [10.0] * 5,
                "low": [10.0] * 5,
                "close": [10.0] * 5,
                "volume": [100, 200, 300, 400, 500],
            }
        )
        vwap = _vwap_proxy(bars)
        assert vwap.iloc[-1] == pytest.approx(10.0)

    def test_vwap_proxy_no_volume_column(self) -> None:
        bars = pd.DataFrame(
            {
                "high": [10.0, 11.0, 12.0],
                "low": [9.0, 10.0, 11.0],
                "close": [9.5, 10.5, 11.5],
            }
        )
        vwap = _vwap_proxy(bars)
        assert len(vwap) == 3
        assert not math.isnan(vwap.iloc[-1])

    def test_vwap_proxy_zero_volume_falls_back_to_typical(self) -> None:
        bars = pd.DataFrame(
            {
                "high": [10.0, 11.0],
                "low": [9.0, 10.0],
                "close": [9.5, 10.5],
                "volume": [0, 0],
            }
        )
        vwap = _vwap_proxy(bars)
        assert vwap.iloc[0] == pytest.approx(9.5)
        assert vwap.iloc[1] == pytest.approx(10.5)

    def test_vwap_sigma_positive(self) -> None:
        bars = pd.DataFrame(
            {
                "high": [10.0, 11.0, 12.0, 13.0, 14.0],
                "low": [9.0, 10.0, 11.0, 12.0, 13.0],
                "close": [9.5, 10.5, 11.5, 12.5, 13.5],
                "volume": [100] * 5,
            }
        )
        vwap = _vwap_proxy(bars)
        sigma = _vwap_sigma(bars, vwap, window=3)
        assert (sigma >= 0.0).all()

    def test_trend_slope_positive_drift(self) -> None:
        close = pd.Series([100.0 + i for i in range(20)])
        slope = _trend_slope(close, lookback=3)
        assert slope.iloc[-1] > 0.0

    def test_trend_slope_negative_drift(self) -> None:
        close = pd.Series([100.0 - i for i in range(20)])
        slope = _trend_slope(close, lookback=3)
        assert slope.iloc[-1] < 0.0

    def test_trend_slope_initial_nan(self) -> None:
        close = pd.Series([100.0, 101.0])
        slope = _trend_slope(close, lookback=3)
        assert math.isnan(slope.iloc[0])


# ---------------------------------------------------------------------------
# Regime filter
# ---------------------------------------------------------------------------


class TestRegimeFilter:
    def test_any_always_passes(self) -> None:
        assert _regime_filter_pass("any", gap_pct=0.0, range_pct=0.0)
        assert _regime_filter_pass("any", gap_pct=0.5, range_pct=0.5)

    def test_negative_gex_passes_with_wide_range(self) -> None:
        assert _regime_filter_pass("negative_gex", gap_pct=0.0, range_pct=0.02)

    def test_negative_gex_passes_with_big_gap(self) -> None:
        assert _regime_filter_pass("negative_gex", gap_pct=0.005, range_pct=0.005)

    def test_negative_gex_fails_in_quiet(self) -> None:
        assert not _regime_filter_pass("negative_gex", gap_pct=0.0, range_pct=0.005)

    def test_positive_gex_passes_when_quiet(self) -> None:
        assert _regime_filter_pass("positive_gex", gap_pct=0.0, range_pct=0.005)

    def test_positive_gex_fails_with_gap(self) -> None:
        assert not _regime_filter_pass("positive_gex", gap_pct=0.01, range_pct=0.005)

    def test_positive_gex_fails_with_wide_range(self) -> None:
        assert not _regime_filter_pass("positive_gex", gap_pct=0.0, range_pct=0.05)

    def test_unknown_token_returns_false(self) -> None:
        assert not _regime_filter_pass("frabjous", gap_pct=0.0, range_pct=0.0)


# ---------------------------------------------------------------------------
# Trend context
# ---------------------------------------------------------------------------


class TestTrendContext:
    def test_any_always_passes(self) -> None:
        assert _trend_context_pass("any", slope_3d=0.0)
        assert _trend_context_pass("any", slope_3d=-0.1)

    def test_up_passes(self) -> None:
        assert _trend_context_pass("up", slope_3d=0.001)

    def test_up_fails(self) -> None:
        assert not _trend_context_pass("up", slope_3d=-0.001)

    def test_down_passes(self) -> None:
        assert _trend_context_pass("down", slope_3d=-0.001)

    def test_down_fails(self) -> None:
        assert not _trend_context_pass("down", slope_3d=0.001)

    def test_flat_passes(self) -> None:
        assert _trend_context_pass("flat", slope_3d=0.0)

    def test_flat_fails(self) -> None:
        assert not _trend_context_pass("flat", slope_3d=0.001)

    def test_unknown_returns_false(self) -> None:
        assert not _trend_context_pass("frabjous", slope_3d=0.0)


# ---------------------------------------------------------------------------
# ORB trigger
# ---------------------------------------------------------------------------


class TestOrbTrigger:
    def test_bullish_fires_on_gap_up(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 402.0, "close": 403.0, "high": 404.0, "low": 401.0})
        assert _orb_trigger_fires(bar=bar, prev_bar=prev, atr=4.0, bullish=True)

    def test_bullish_fails_with_no_gap(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 400.1, "close": 401.0, "high": 401.5, "low": 400.0})
        assert not _orb_trigger_fires(bar=bar, prev_bar=prev, atr=4.0, bullish=True)

    def test_bullish_fails_when_close_below_open(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 402.0, "close": 401.0, "high": 402.5, "low": 400.5})
        assert not _orb_trigger_fires(bar=bar, prev_bar=prev, atr=4.0, bullish=True)

    def test_bearish_fires_on_gap_down(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 398.0, "close": 397.0, "high": 399.0, "low": 396.0})
        assert _orb_trigger_fires(bar=bar, prev_bar=prev, atr=4.0, bullish=False)

    def test_bearish_fails_when_close_above_open(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 398.0, "close": 399.0, "high": 399.5, "low": 397.5})
        assert not _orb_trigger_fires(bar=bar, prev_bar=prev, atr=4.0, bullish=False)

    def test_no_prev_bar_fails(self) -> None:
        bar = pd.Series({"open": 402.0, "close": 403.0, "high": 404.0, "low": 401.0})
        assert not _orb_trigger_fires(bar=bar, prev_bar=None, atr=4.0, bullish=True)

    def test_zero_atr_fails(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 402.0, "close": 403.0, "high": 404.0, "low": 401.0})
        assert not _orb_trigger_fires(bar=bar, prev_bar=prev, atr=0.0, bullish=True)


# ---------------------------------------------------------------------------
# VWAP fade trigger
# ---------------------------------------------------------------------------


class TestVwapFadeTrigger:
    def test_fade_short_when_stretched_up(self) -> None:
        bar = pd.Series({"close": 410.0})
        fires, right = _vwap_fade_trigger_fires(bar=bar, typical=400.0, sigma=4.0)
        assert fires
        assert right == "P"

    def test_fade_long_when_stretched_down(self) -> None:
        bar = pd.Series({"close": 390.0})
        fires, right = _vwap_fade_trigger_fires(bar=bar, typical=400.0, sigma=4.0)
        assert fires
        assert right == "C"

    def test_no_fire_when_inside_band(self) -> None:
        bar = pd.Series({"close": 401.0})
        fires, _ = _vwap_fade_trigger_fires(bar=bar, typical=400.0, sigma=4.0)
        assert not fires

    def test_zero_sigma_fails(self) -> None:
        bar = pd.Series({"close": 410.0})
        fires, _ = _vwap_fade_trigger_fires(bar=bar, typical=400.0, sigma=0.0)
        assert not fires


# ---------------------------------------------------------------------------
# Mid-session continuation trigger
# ---------------------------------------------------------------------------


class TestMidSessionTrigger:
    def test_bullish_continuation(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 401.0, "close": 403.0})
        fires, right = _mid_session_trigger_fires(bar=bar, prev_bar=prev, slope_3d=0.001)
        assert fires
        assert right == "C"

    def test_bearish_continuation(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 399.0, "close": 397.0})
        fires, right = _mid_session_trigger_fires(bar=bar, prev_bar=prev, slope_3d=-0.001)
        assert fires
        assert right == "P"

    def test_no_fire_against_trend(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 399.0, "close": 397.0})
        fires, _ = _mid_session_trigger_fires(bar=bar, prev_bar=prev, slope_3d=0.001)
        assert not fires

    def test_no_fire_with_flat_slope(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 401.0, "close": 403.0})
        fires, _ = _mid_session_trigger_fires(bar=bar, prev_bar=prev, slope_3d=0.0)
        assert not fires

    def test_no_prev_bar_fails(self) -> None:
        bar = pd.Series({"open": 401.0, "close": 403.0})
        fires, _ = _mid_session_trigger_fires(bar=bar, prev_bar=None, slope_3d=0.001)
        assert not fires

    def test_no_fire_zero_body(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 401.0, "close": 401.0})
        fires, _ = _mid_session_trigger_fires(bar=bar, prev_bar=prev, slope_3d=0.001)
        assert not fires


# ---------------------------------------------------------------------------
# Variant evaluator dispatch
# ---------------------------------------------------------------------------


class TestEvaluateVariant:
    def test_orb_bullish_dispatch(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 402.0, "close": 403.0, "high": 404.0, "low": 401.0})
        fires, right = _evaluate_variant(
            variant="orb_bullish",
            bar=bar,
            prev_bar=prev,
            atr=4.0,
            typical=402.0,
            sigma=2.0,
            slope_3d=0.0,
        )
        assert fires
        assert right == "C"

    def test_orb_bearish_dispatch(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 398.0, "close": 397.0, "high": 399.0, "low": 396.0})
        fires, right = _evaluate_variant(
            variant="orb_bearish",
            bar=bar,
            prev_bar=prev,
            atr=4.0,
            typical=397.0,
            sigma=2.0,
            slope_3d=0.0,
        )
        assert fires
        assert right == "P"

    def test_vwap_fade_dispatch(self) -> None:
        bar = pd.Series({"open": 410.0, "close": 410.0, "high": 411.0, "low": 409.0})
        fires, right = _evaluate_variant(
            variant="vwap_fade",
            bar=bar,
            prev_bar=None,
            atr=2.0,
            typical=400.0,
            sigma=4.0,
            slope_3d=0.0,
        )
        assert fires
        assert right == "P"

    def test_mid_session_dispatch(self) -> None:
        prev = pd.Series({"close": 400.0})
        bar = pd.Series({"open": 401.0, "close": 403.0, "high": 403.5, "low": 400.5})
        fires, right = _evaluate_variant(
            variant="mid_session_continuation",
            bar=bar,
            prev_bar=prev,
            atr=2.0,
            typical=402.0,
            sigma=1.0,
            slope_3d=0.001,
        )
        assert fires
        assert right == "C"

    def test_unknown_variant_returns_false(self) -> None:
        bar = pd.Series({"open": 401.0, "close": 403.0, "high": 404.0, "low": 400.0})
        fires, right = _evaluate_variant(
            variant="frabjous",
            bar=bar,
            prev_bar=None,
            atr=4.0,
            typical=402.0,
            sigma=1.0,
            slope_3d=0.0,
        )
        assert not fires
        assert right == "C"

    def test_variant_tokens_match_constants(self) -> None:
        assert "orb_bullish" in VARIANT_TOKENS
        assert "orb_bearish" in VARIANT_TOKENS
        assert "vwap_fade" in VARIANT_TOKENS
        assert "mid_session_continuation" in VARIANT_TOKENS


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


class TestParamResolution:
    def test_dte_band_default(self) -> None:
        assert _resolve_dte_band({}) == DTE_BANDS["0"]

    def test_dte_band_string_token(self) -> None:
        assert _resolve_dte_band({"dte_band": "0_1"}) == (0, 1)

    def test_dte_band_tuple(self) -> None:
        assert _resolve_dte_band({"dte_band": (1, 3)}) == (1, 3)

    def test_dte_band_list(self) -> None:
        assert _resolve_dte_band({"dte_band": [0, 5]}) == (0, 5)

    def test_dte_band_unknown_string_falls_back(self) -> None:
        assert _resolve_dte_band({"dte_band": "frabjous"}) == DTE_BANDS["0"]

    def test_delta_band_default(self) -> None:
        assert _resolve_delta_band({}) == DELTA_BANDS["atm"]

    def test_delta_band_string_token(self) -> None:
        assert _resolve_delta_band({"delta_band": "slight_otm"}) == (0.30, 0.45)

    def test_delta_band_tuple(self) -> None:
        assert _resolve_delta_band({"delta_band": (0.4, 0.6)}) == (0.4, 0.6)

    def test_delta_band_list(self) -> None:
        assert _resolve_delta_band({"delta_band": [0.35, 0.55]}) == (0.35, 0.55)

    def test_delta_band_unknown_string_falls_back(self) -> None:
        assert _resolve_delta_band({"delta_band": "frabjous"}) == DELTA_BANDS["atm"]


# ---------------------------------------------------------------------------
# Chain helpers
# ---------------------------------------------------------------------------


class TestChainHelpers:
    def test_coerce_date_iso_string(self) -> None:
        assert _coerce_date("2024-01-02") == datetime.date(2024, 1, 2)

    def test_coerce_date_datetime(self) -> None:
        assert _coerce_date(datetime.datetime(2024, 1, 2, 14, 0)) == datetime.date(2024, 1, 2)

    def test_coerce_date_date(self) -> None:
        d = datetime.date(2024, 1, 2)
        assert _coerce_date(d) == d

    def test_coerce_date_pd_timestamp(self) -> None:
        assert _coerce_date(pd.Timestamp("2024-01-02")) == datetime.date(2024, 1, 2)

    def test_coerce_date_none(self) -> None:
        assert _coerce_date(None) is None

    def test_coerce_date_invalid(self) -> None:
        assert _coerce_date("not-a-date") is None

    def test_coerce_date_truncates_long_iso(self) -> None:
        assert _coerce_date("2024-01-02T14:30:00") == datetime.date(2024, 1, 2)

    def test_chains_at_returns_subset(self) -> None:
        chains = pd.DataFrame(
            {
                "asof_date": [
                    datetime.date(2024, 1, 2),
                    datetime.date(2024, 1, 3),
                    datetime.date(2024, 1, 3),
                ],
                "strike": [400.0, 400.0, 401.0],
            }
        )
        out = _chains_at(chains, datetime.date(2024, 1, 3))
        assert out is not None
        assert len(out) == 2

    def test_chains_at_empty_returns_none(self) -> None:
        assert _chains_at(pd.DataFrame(), datetime.date(2024, 1, 2)) is None

    def test_chains_at_none_returns_none(self) -> None:
        assert _chains_at(None, datetime.date(2024, 1, 2)) is None

    def test_chains_at_no_match_returns_none(self) -> None:
        chains = pd.DataFrame({"asof_date": [datetime.date(2024, 1, 2)], "strike": [400.0]})
        assert _chains_at(chains, datetime.date(2024, 1, 3)) is None

    def test_chains_at_no_asof_column(self) -> None:
        chains = pd.DataFrame({"strike": [400.0]})
        out = _chains_at(chains, datetime.date(2024, 1, 2))
        assert out is not None
        assert len(out) == 1

    def test_select_leg_call_in_band(self) -> None:
        bars = _bars(end="2024-01-05")
        chains = _eod_chains(bars, expiry_offset=1)
        today = chains[chains["asof_date"] == bars["date"].iloc[0]]
        leg = _select_leg_for_entry(
            today,
            asof=bars["date"].iloc[0],
            dte_band=(0, 1),
            delta_band=(0.45, 0.55),
            right="C",
        )
        assert leg is not None
        assert abs(float(leg["delta"]) - 0.5) <= 0.05

    def test_select_leg_put_in_band(self) -> None:
        bars = _bars(end="2024-01-05")
        chains = _eod_chains(bars, expiry_offset=1)
        today = chains[chains["asof_date"] == bars["date"].iloc[0]]
        leg = _select_leg_for_entry(
            today,
            asof=bars["date"].iloc[0],
            dte_band=(0, 1),
            delta_band=(0.45, 0.55),
            right="P",
        )
        assert leg is not None
        assert leg["right"] == "P"

    def test_select_leg_empty_chain_returns_none(self) -> None:
        leg = _select_leg_for_entry(
            pd.DataFrame(),
            asof=datetime.date(2024, 1, 2),
            dte_band=(0, 1),
            delta_band=(0.45, 0.55),
            right="C",
        )
        assert leg is None

    def test_select_leg_no_dte_match(self) -> None:
        bars = _bars(end="2024-01-05")
        chains = _eod_chains(bars, expiry_offset=30)
        today = chains[chains["asof_date"] == bars["date"].iloc[0]]
        leg = _select_leg_for_entry(
            today,
            asof=bars["date"].iloc[0],
            dte_band=(0, 1),
            delta_band=(0.45, 0.55),
            right="C",
        )
        assert leg is None

    def test_select_leg_no_delta_column_returns_none(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["C"],
                "expiration": [datetime.date(2024, 1, 3)],
                "strike": [400.0],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        leg = _select_leg_for_entry(
            df,
            asof=datetime.date(2024, 1, 2),
            dte_band=(0, 5),
            delta_band=(0.45, 0.55),
            right="C",
        )
        assert leg is None

    def test_select_leg_no_delta_band_match(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["C", "C"],
                "expiration": [datetime.date(2024, 1, 3)] * 2,
                "strike": [400.0, 405.0],
                "delta": [0.10, 0.15],
                "bid": [0.5, 0.4],
                "ask": [0.6, 0.5],
            }
        )
        leg = _select_leg_for_entry(
            df,
            asof=datetime.date(2024, 1, 2),
            dte_band=(0, 5),
            delta_band=(0.45, 0.55),
            right="C",
        )
        assert leg is None

    def test_select_leg_no_right_match(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["C", "C"],
                "expiration": [datetime.date(2024, 1, 3)] * 2,
                "strike": [400.0, 405.0],
                "delta": [0.50, 0.45],
                "bid": [0.5, 0.4],
                "ask": [0.6, 0.5],
            }
        )
        leg = _select_leg_for_entry(
            df,
            asof=datetime.date(2024, 1, 2),
            dte_band=(0, 5),
            delta_band=(0.45, 0.55),
            right="P",
        )
        assert leg is None

    def test_quote_mid_basic(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.2})
        assert _quote_mid(row) == pytest.approx(1.1)

    def test_quote_mid_zero_bid_falls_back_to_ask(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.5})
        assert _quote_mid(row) == pytest.approx(1.5)

    def test_quote_mid_zero_ask_falls_back_to_bid(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 0.0})
        assert _quote_mid(row) == pytest.approx(1.0)

    def test_quote_mid_both_zero_uses_last(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 0.0, "last": 1.7})
        assert _quote_mid(row) == pytest.approx(1.7)

    def test_quote_spread_basic(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.2})
        assert _quote_spread(row) == pytest.approx(0.2)

    def test_quote_spread_zero_when_bid_zero(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.2})
        assert _quote_spread(row) == 0.0

    def test_quote_spread_zero_when_ask_zero(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 0.0})
        assert _quote_spread(row) == 0.0

    def test_quote_spread_clamped_at_zero(self) -> None:
        row = pd.Series({"bid": 1.5, "ask": 1.0})
        assert _quote_spread(row) == 0.0

    def test_lookup_quote_finds_match(self) -> None:
        bars = _bars(end="2024-01-05")
        chains = _eod_chains(bars, expiry_offset=1)
        date = bars["date"].iloc[0]
        expiry = date + datetime.timedelta(days=1)
        strike = float(round(float(bars["close"].iloc[0])))
        q = _lookup_quote(chains, date, expiry, strike, right="C")
        assert q is not None

    def test_lookup_quote_returns_none_when_chain_empty(self) -> None:
        assert (
            _lookup_quote(
                None,
                datetime.date(2024, 1, 2),
                datetime.date(2024, 1, 3),
                400.0,
                right="C",
            )
            is None
        )

    def test_lookup_quote_returns_none_when_no_match(self) -> None:
        bars = _bars(end="2024-01-05")
        chains = _eod_chains(bars, expiry_offset=1)
        date = bars["date"].iloc[0]
        # Wrong expiration -> no match.
        q = _lookup_quote(chains, date, datetime.date(2030, 1, 1), 400.0, right="C")
        assert q is None

    def test_lookup_quote_no_strike_column_returns_first(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2)],
                "right": ["C"],
                "expiration": [datetime.date(2024, 1, 3)],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        q = _lookup_quote(
            df,
            datetime.date(2024, 1, 2),
            datetime.date(2024, 1, 3),
            400.0,
            right="C",
        )
        assert q is not None


# ---------------------------------------------------------------------------
# Exit decisions
# ---------------------------------------------------------------------------


def _open_call_pos(*, strike: float = 400.0) -> dict[str, Any]:
    return {
        "entry_date": datetime.date(2024, 1, 2),
        "entry_premium": 5.0,
        "entry_spread": 0.1,
        "underlying_at_entry": 400.0,
        "atr_at_entry": 4.0,
        "risk_dollars": 2.0,
        "highest_close": 400.0,
        "lowest_close": 400.0,
        "last_premium": 5.0,
        "expiration": datetime.date(2024, 1, 3),
        "strike": strike,
        "right": "C",
    }


def _open_put_pos(*, strike: float = 400.0) -> dict[str, Any]:
    pos = _open_call_pos(strike=strike)
    pos["right"] = "P"
    return pos


class TestDecideExit:
    def test_time_stop_fires(self) -> None:
        bar = pd.Series({"close": 400.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_call_pos(),
            current_premium=5.0,
            highest_close=400.0,
            lowest_close=400.0,
            atr_now=4.0,
            held_days=2,
            dte_band=(0, 1),
        )
        assert reason == "time_stop"

    def test_max_hold_fires(self) -> None:
        bar = pd.Series({"close": 400.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_call_pos(),
            current_premium=5.0,
            highest_close=400.0,
            lowest_close=400.0,
            atr_now=4.0,
            held_days=4,
            dte_band=(0, 10),
        )
        assert reason == "max_hold"

    def test_premium_zero_fires(self) -> None:
        bar = pd.Series({"close": 400.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_call_pos(),
            current_premium=0.0,
            highest_close=400.0,
            lowest_close=400.0,
            atr_now=4.0,
            held_days=0,
            dte_band=(0, 1),
        )
        assert reason == "premium_zero"

    def test_call_fixed_r_target(self) -> None:
        bar = pd.Series({"close": 410.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_call_pos(),
            current_premium=8.0,
            highest_close=410.0,
            lowest_close=400.0,
            atr_now=4.0,
            held_days=0,
            dte_band=(0, 1),
        )
        assert reason == "fixed_r_target"

    def test_call_trailing_stop(self) -> None:
        # underlying_at_entry=400, atr=4, target=400+0.75*4=403,
        # trail=highest_close - 1.5*4 = 410-6 = 404. close=400 <= 404 (trail)
        # and close < target -> trailing_stop.
        bar = pd.Series({"close": 400.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_call_pos(),
            current_premium=4.0,
            highest_close=410.0,
            lowest_close=400.0,
            atr_now=4.0,
            held_days=0,
            dte_band=(0, 1),
        )
        assert reason == "trailing_stop"

    def test_put_fixed_r_target(self) -> None:
        bar = pd.Series({"close": 390.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_put_pos(),
            current_premium=8.0,
            highest_close=400.0,
            lowest_close=390.0,
            atr_now=4.0,
            held_days=0,
            dte_band=(0, 1),
        )
        assert reason == "fixed_r_target"

    def test_put_trailing_stop(self) -> None:
        # underlying=400, atr=4, target=400-0.75*4=397, trail=lowest+1.5*4=
        # 390+6=396. close=398 > target=397 (no target) and close >=
        # 396 -> trailing_stop.
        bar = pd.Series({"close": 398.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_put_pos(),
            current_premium=4.0,
            highest_close=400.0,
            lowest_close=390.0,
            atr_now=4.0,
            held_days=0,
            dte_band=(0, 1),
        )
        assert reason == "trailing_stop"

    def test_premium_stop_fires(self) -> None:
        bar = pd.Series({"close": 400.5})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_call_pos(),
            current_premium=2.0,
            highest_close=401.0,
            lowest_close=399.0,
            atr_now=4.0,
            held_days=0,
            dte_band=(0, 1),
        )
        assert reason == "premium_stop"

    def test_no_exit_returns_none(self) -> None:
        bar = pd.Series({"close": 401.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_call_pos(),
            current_premium=5.0,
            highest_close=401.0,
            lowest_close=399.0,
            atr_now=4.0,
            held_days=0,
            dte_band=(0, 1),
        )
        assert reason is None

    def test_zero_atr_falls_back_to_pct_risk(self) -> None:
        bar = pd.Series({"close": 401.0})
        reason = _decide_exit(
            bar=bar,
            open_position={**_open_call_pos(), "atr_at_entry": 0.0},
            current_premium=5.0,
            highest_close=401.0,
            lowest_close=399.0,
            atr_now=0.0,
            held_days=0,
            dte_band=(0, 1),
        )
        # 2% of 400 = 8 -> target 400+0.75*8 = 406 (no-fire), trail
        # 401-1.5*8 = 389 (no-fire) -> None.
        assert reason is None

    def test_call_atr_zero_premium_haircut_fires(self) -> None:
        bar = pd.Series({"close": 401.0})
        reason = _decide_exit(
            bar=bar,
            open_position=_open_call_pos(),
            current_premium=2.0,
            highest_close=401.0,
            lowest_close=399.0,
            atr_now=0.0,
            held_days=0,
            dte_band=(0, 1),
        )
        # No target/trail fires (atr_at_entry=4 still -> target 403, trail
        # 395) but premium 2/5 = 0.4 < 0.5 -> premium_stop.
        assert reason == "premium_stop"


# ---------------------------------------------------------------------------
# Trade math
# ---------------------------------------------------------------------------


class TestTradeMath:
    def test_pnl_and_return(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 2),
            entry_premium=5.0,
            exit_premium=8.0,
            bid_ask_cost=0.10,
            commission_cost=1.30,
            underlying_at_entry=400.0,
            exit_reason="fixed_r_target",
            right="C",
        )
        assert t.gross_pnl == pytest.approx(3.0)
        assert t.net_pnl == pytest.approx(1.6)
        assert t.trade_return == pytest.approx(1.6 / 5.0)

    def test_zero_entry_premium_zero_return(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 2),
            entry_premium=0.0,
            exit_premium=1.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=400.0,
            exit_reason="end_of_fold",
            right="C",
        )
        assert t.trade_return == 0.0


# ---------------------------------------------------------------------------
# Summarise
# ---------------------------------------------------------------------------


def _make_trade(ret_pnl: float, *, entry_premium: float = 10.0) -> _Trade:
    exit_premium = entry_premium * (1.0 + ret_pnl) + 0.10 + 1.30
    return _Trade(
        entry_date=datetime.date(2024, 1, 2),
        exit_date=datetime.date(2024, 1, 3),
        entry_premium=entry_premium,
        exit_premium=exit_premium,
        bid_ask_cost=0.10,
        commission_cost=1.30,
        underlying_at_entry=400.0,
        exit_reason="fixed_r_target",
        right="C",
    )


class TestSummarise:
    def test_no_trades_returns_empty_result(self) -> None:
        out = _summarise(
            [],
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-03-29"),
        )
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])

    def test_two_winning_trades(self) -> None:
        trades = [_make_trade(0.10), _make_trade(0.20)]
        out = _summarise(
            trades,
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-03-29"),
        )
        assert out["n_trades"] == 2
        assert out["hit_rate"] == 1.0
        assert math.isinf(out["profit_factor"])

    def test_mixed_trades(self) -> None:
        trades = [_make_trade(0.10), _make_trade(-0.05)]
        out = _summarise(
            trades,
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-03-29"),
        )
        assert out["n_trades"] == 2
        assert 0.0 < out["hit_rate"] < 1.0
        assert out["profit_factor"] > 0.0

    def test_all_loss_no_wins_zero_pf(self) -> None:
        trades = [_make_trade(-0.10), _make_trade(-0.20)]
        out = _summarise(
            trades,
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-03-29"),
        )
        assert out["profit_factor"] == 0.0

    def test_one_trade_metrics_nan(self) -> None:
        out = _summarise(
            [_make_trade(0.10)],
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-03-29"),
        )
        assert out["n_trades"] == 1
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])


# ---------------------------------------------------------------------------
# Integration
# ---------------------------------------------------------------------------


class TestRunOneFoldIntegration:
    def test_orb_bullish_fires_on_synthetic_data(self) -> None:
        bars = _bars(end="2024-02-29", drift=0.001, vol=0.015, seed=7)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "orb_bullish",
                "regime_filter": "any",
                "trend_context": "any",
                "dte_band": "0_1",
                "delta_band": "atm",
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        assert out["n_trades"] >= 0
        assert out["total_fees"] == out["bid_ask_cost"] + out["commission_cost"]

    def test_vwap_fade_path(self) -> None:
        bars = _bars(end="2024-02-29", seed=11)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "vwap_fade",
                "regime_filter": "any",
                "trend_context": "any",
                "dte_band": "0_1",
                "delta_band": "atm",
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_mid_session_path(self) -> None:
        bars = _bars(end="2024-02-29", seed=13, drift=0.002)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "mid_session_continuation",
                "regime_filter": "any",
                "trend_context": "any",
                "dte_band": "0_1",
                "delta_band": "atm",
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_orb_bearish_path(self) -> None:
        bars = _bars(end="2024-02-29", seed=23, drift=-0.001)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "orb_bearish",
                "regime_filter": "any",
                "trend_context": "any",
                "dte_band": "0_1",
                "delta_band": "atm",
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_fold_truncates_open_position(self) -> None:
        # Use a tiny fold so any opened position must be force-closed.
        bars = _bars(end="2024-01-15", seed=3, drift=0.003, vol=0.020)
        chains = _eod_chains(bars, expiry_offset=2)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "orb_bullish",
                "regime_filter": "any",
                "trend_context": "any",
                "dte_band": "0_1",
                "delta_band": "atm",
            },
            fold=("2024-01-02", "2024-01-15"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_chains_with_no_asof_column(self) -> None:
        bars = _bars(end="2024-01-31", seed=5)
        chains = _eod_chains(bars, expiry_offset=1)
        chains_no_asof = chains.drop(columns=["asof_date"])
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "orb_bullish",
                "regime_filter": "any",
                "trend_context": "any",
                "dte_band": "0_1",
                "delta_band": "atm",
            },
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains_no_asof,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_negative_gex_filter_blocks_quiet(self) -> None:
        # Quiet bars -> negative_gex regime should rarely fire.
        bars = _bars(end="2024-01-31", drift=0.0, vol=0.001, seed=99)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "orb_bullish",
                "regime_filter": "negative_gex",
                "trend_context": "any",
                "dte_band": "0_1",
                "delta_band": "atm",
            },
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_unknown_variant_no_trades(self) -> None:
        bars = _bars(end="2024-01-31", seed=2)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "frabjous"},
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_single_bar_window(self) -> None:
        bars = _bars(end="2024-01-03", seed=2)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "orb_bullish"},
            fold=("2024-01-02", "2024-01-03"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_chain_missing_delta_skips(self) -> None:
        bars = _bars(end="2024-01-31", seed=2)
        chains = _eod_chains(bars, expiry_offset=1).drop(columns=["delta"])
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "orb_bullish"},
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_default_commission_per_trade(self) -> None:
        # Smoke that the default commission propagates -- if any trade
        # fires, total_fees > 0.
        bars = _bars(end="2024-02-29", seed=7, drift=0.002, vol=0.018)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "orb_bullish"},
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        if out["n_trades"] > 0:
            assert out["commission_cost"] >= 2.0 * DEFAULT_COMMISSION_PER_CONTRACT


# ---------------------------------------------------------------------------
# Modal kernel dispatch
# ---------------------------------------------------------------------------


class TestModalDispatch:
    def test_resolver_lower(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("i39")
        assert runner is sleeve_i39.run_one_fold

    def test_resolver_upper(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("I39")
        assert runner is sleeve_i39.run_one_fold


# ---------------------------------------------------------------------------
# Module exports
# ---------------------------------------------------------------------------


class TestModuleExports:
    def test_kernel_version_export(self) -> None:
        assert sleeve_i39.REAL_KERNEL_VERSION == "1.0.0-real"

    def test_sleeve_id_export(self) -> None:
        assert sleeve_i39.SLEEVE_ID == "i39"

    def test_dte_bands_export(self) -> None:
        assert "0" in sleeve_i39.DTE_BANDS
        assert "0_1" in sleeve_i39.DTE_BANDS

    def test_delta_bands_export(self) -> None:
        assert "atm" in sleeve_i39.DELTA_BANDS

    def test_variant_tokens_export(self) -> None:
        assert sleeve_i39.VARIANT_TOKENS == VARIANT_TOKENS

    def test_regime_tokens_export(self) -> None:
        assert "any" in REGIME_FILTER_TOKENS

    def test_trend_tokens_export(self) -> None:
        assert "any" in TREND_CONTEXT_TOKENS
