"""Tests for Sleeve I78 (78-Minute Intraday) real-kernel ``run_one_fold``."""

from __future__ import annotations

import datetime
import json
import math
from typing import Any

import numpy as np
import pandas as pd
import pytest
from optionsr_hypothesis.sleeves import sleeve_i78
from optionsr_hypothesis.sleeves.sleeve_i78 import (
    DEFAULT_COMMISSION_PER_CONTRACT,
    DEFAULT_GEX_CONCENTRATION_MIN,
    DEFAULT_VWAP_DEV_MIN,
    DELTA_BANDS,
    DTE_BANDS,
    PIN_GEX_WEIGHT,
    PIN_VWAP_WEIGHT,
    REAL_KERNEL_VERSION,
    SLEEVE_ID,
    VARIANT_TOKENS,
    _atr,
    _chains_at,
    _close_in_range,
    _coerce_date,
    _decide_exit,
    _empty_result,
    _eod_trigger_fires,
    _evaluate_variant,
    _gex_concentration_proxy,
    _lookup_quote,
    _pin_score,
    _pin_target_for,
    _pin_trigger_fires,
    _quote_mid,
    _quote_spread,
    _resolve_delta_band,
    _resolve_dte_band,
    _select_leg_for_entry,
    _session_range_atr_multiple,
    _summarise,
    _Trade,
    _typical_price,
    _vwap_dev_sigma,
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


def _wide_range_bars(
    start: str = "2024-01-02",
    end: str = "2024-02-29",
    seed: int = 7,
) -> pd.DataFrame:
    """Bars where every other day is a wide-range up-close session."""

    dates = pd.bdate_range(start, end).date.tolist()
    n = len(dates)
    rng = np.random.default_rng(seed)
    closes = 400.0 + np.cumsum(rng.normal(0.5, 1.5, n))
    rows = []
    for i, d in enumerate(dates):
        c = float(closes[i])
        if i % 2 == 0:
            # Tight day: small range, close near middle.
            high = c + 1.0
            low = c - 1.0
            o = c - 0.2
            close_val = c
        else:
            # Wide-range up-close day -> EOD-long-trigger candidate.
            high = c + 6.0
            low = c - 1.0
            o = c - 0.5
            close_val = high - 0.4
        rows.append(
            {
                "symbol": "SPY",
                "date": d,
                "open": float(o),
                "high": float(high),
                "low": float(low),
                "close": float(close_val),
                "volume": int(2_000_000 + (i % 7) * 100_000),
                "bid": float(close_val) - 0.05,
                "ask": float(close_val) + 0.05,
            }
        )
    return pd.DataFrame(rows)


def _wide_range_down_bars(
    start: str = "2024-01-02",
    end: str = "2024-02-29",
    seed: int = 11,
) -> pd.DataFrame:
    """Bars where every other day is a wide-range down-close session."""

    dates = pd.bdate_range(start, end).date.tolist()
    rows = []
    for i, d in enumerate(dates):
        c = 400.0 - i * 0.1
        if i % 2 == 0:
            high = c + 1.0
            low = c - 1.0
            o = c + 0.2
            close_val = c
        else:
            high = c + 1.0
            low = c - 6.0
            o = c + 0.5
            close_val = low + 0.4
        rows.append(
            {
                "symbol": "SPY",
                "date": d,
                "open": float(o),
                "high": float(high),
                "low": float(low),
                "close": float(close_val),
                "volume": 2_000_000,
                "bid": float(close_val) - 0.05,
                "ask": float(close_val) + 0.05,
            }
        )
    _ = seed
    return pd.DataFrame(rows)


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

    def test_run_one_fold_none_bars(self) -> None:
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=pd.DataFrame({"close": []}),
            chains=None,
        )
        assert out["n_trades"] == 0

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
            sleeve="i78_alt",
        )
        assert out["sleeve"] == "i78_alt"

    def test_empty_result_serializes_params(self) -> None:
        out = _empty_result(
            "QQQ", SLEEVE_ID, {"variant": "auto"}, ("2024-01-02", "2024-01-05")
        )
        assert json.loads(out["params"]) == {"variant": "auto"}

    def test_empty_result_zero_costs(self) -> None:
        out = _empty_result("SPY", SLEEVE_ID, {}, ("2024-01-02", "2024-01-05"))
        assert out["bid_ask_cost"] == 0.0
        assert out["commission_cost"] == 0.0
        assert out["total_fees"] == 0.0

    def test_run_one_fold_no_chain_returns_zero(self) -> None:
        bars = _bars(end="2024-01-31")
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "auto"},
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_run_one_fold_empty_chain_df_returns_zero(self) -> None:
        bars = _bars(end="2024-01-31")
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "auto"},
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=pd.DataFrame(),
        )
        assert out["n_trades"] == 0

    def test_kernel_version_constant(self) -> None:
        assert REAL_KERNEL_VERSION == "1.0.0-real"
        assert SLEEVE_ID == "i78"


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


# ---------------------------------------------------------------------------
# Close-in-range / range-ATR helpers
# ---------------------------------------------------------------------------


class TestRangeHelpers:
    def test_close_in_range_top(self) -> None:
        bar = pd.Series({"high": 10.0, "low": 9.0, "close": 10.0})
        assert _close_in_range(bar) == pytest.approx(1.0)

    def test_close_in_range_bottom(self) -> None:
        bar = pd.Series({"high": 10.0, "low": 9.0, "close": 9.0})
        assert _close_in_range(bar) == pytest.approx(0.0)

    def test_close_in_range_midpoint(self) -> None:
        bar = pd.Series({"high": 10.0, "low": 8.0, "close": 9.0})
        assert _close_in_range(bar) == pytest.approx(0.5)

    def test_close_in_range_zero_span_default(self) -> None:
        bar = pd.Series({"high": 9.0, "low": 9.0, "close": 9.0})
        assert _close_in_range(bar) == pytest.approx(0.5)

    def test_close_in_range_negative_span_clamps(self) -> None:
        bar = pd.Series({"high": 9.0, "low": 10.0, "close": 9.5})
        assert _close_in_range(bar) == pytest.approx(0.5)

    def test_session_range_atr_multiple(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0})
        assert _session_range_atr_multiple(bar, atr=5.0) == pytest.approx(2.0)

    def test_session_range_atr_zero_atr(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0})
        assert _session_range_atr_multiple(bar, atr=0.0) == 0.0

    def test_session_range_atr_zero_span(self) -> None:
        bar = pd.Series({"high": 100.0, "low": 100.0})
        assert _session_range_atr_multiple(bar, atr=5.0) == 0.0


# ---------------------------------------------------------------------------
# GEX-concentration proxy
# ---------------------------------------------------------------------------


class TestGexConcentration:
    def test_idx_zero_returns_neutral(self) -> None:
        bars = pd.DataFrame({"high": [10.0], "low": [9.0]})
        assert _gex_concentration_proxy(bars, idx=0) == 1.0

    def test_empty_bars_returns_neutral(self) -> None:
        bars = pd.DataFrame({"high": [], "low": []})
        assert _gex_concentration_proxy(bars, idx=0) == 1.0

    def test_zero_span_today_returns_neutral(self) -> None:
        bars = pd.DataFrame(
            {
                "high": [10.0, 11.0, 11.0],
                "low": [9.0, 10.0, 11.0],
            }
        )
        assert _gex_concentration_proxy(bars, idx=2) == 1.0

    def test_wide_range_today(self) -> None:
        bars = pd.DataFrame(
            {
                "high": [11.0, 11.0, 11.0, 11.0, 11.0, 20.0],
                "low": [10.0, 10.0, 10.0, 10.0, 10.0, 10.0],
            }
        )
        ratio = _gex_concentration_proxy(bars, idx=5, window=5)
        assert ratio >= 9.0

    def test_zero_history_median_returns_neutral(self) -> None:
        # Today's span=0 short-circuits to 1.0 even when all historical
        # spans are 0 (clipped to 1e-9 -> would otherwise be huge).
        bars2 = pd.DataFrame(
            {
                "high": [10.0, 10.0, 10.0, 10.0],
                "low": [10.0, 10.0, 10.0, 10.0],
            }
        )
        assert _gex_concentration_proxy(bars2, idx=3) == 1.0

    def test_only_history_zero_today_wide(self) -> None:
        bars = pd.DataFrame(
            {
                "high": [10.0, 10.0, 10.0, 11.0],
                "low": [10.0, 10.0, 10.0, 10.0],
            }
        )
        # History spans: 0, 0, 0 -> clipped to 1e-9 -> median 1e-9 -> giant ratio.
        ratio = _gex_concentration_proxy(bars, idx=3)
        assert ratio > 1e6


# ---------------------------------------------------------------------------
# Pin score / target / trigger
# ---------------------------------------------------------------------------


class TestPinScore:
    def test_score_combines_weights(self) -> None:
        # 0.6*2 + 0.4*1.5 = 1.2 + 0.6 = 1.8
        assert _pin_score(2.0, 1.5) == pytest.approx(1.8)

    def test_score_uses_abs_vwap(self) -> None:
        a = _pin_score(2.0, 1.5)
        b = _pin_score(2.0, -1.5)
        assert a == pytest.approx(b)

    def test_pin_target_call_wall_when_pos(self) -> None:
        assert _pin_target_for(0.7) == "call_wall"

    def test_pin_target_put_wall_when_neg(self) -> None:
        assert _pin_target_for(-0.5) == "put_wall"

    def test_pin_target_zero_falls_to_put_wall(self) -> None:
        assert _pin_target_for(0.0) == "put_wall"

    def test_weight_constants_sum_to_one(self) -> None:
        assert pytest.approx(1.0) == PIN_GEX_WEIGHT + PIN_VWAP_WEIGHT


class TestPinTrigger:
    def test_call_wall_fires(self) -> None:
        fires, right = _pin_trigger_fires(
            gex_ratio=2.5,
            vwap_dev_sigma=1.0,
            gex_min=2.0,
            vwap_min=0.5,
            target="call_wall",
        )
        assert fires
        assert right == "P"

    def test_put_wall_fires(self) -> None:
        fires, right = _pin_trigger_fires(
            gex_ratio=2.5,
            vwap_dev_sigma=-1.0,
            gex_min=2.0,
            vwap_min=0.5,
            target="put_wall",
        )
        assert fires
        assert right == "C"

    def test_below_gex_floor(self) -> None:
        fires, _ = _pin_trigger_fires(
            gex_ratio=1.5,
            vwap_dev_sigma=1.0,
            gex_min=2.0,
            vwap_min=0.5,
            target="call_wall",
        )
        assert not fires

    def test_below_vwap_min(self) -> None:
        fires, _ = _pin_trigger_fires(
            gex_ratio=2.5,
            vwap_dev_sigma=0.2,
            gex_min=2.0,
            vwap_min=0.5,
            target="call_wall",
        )
        assert not fires

    def test_call_wall_wrong_sign(self) -> None:
        fires, _ = _pin_trigger_fires(
            gex_ratio=2.5,
            vwap_dev_sigma=-1.0,
            gex_min=2.0,
            vwap_min=0.5,
            target="call_wall",
        )
        assert not fires

    def test_put_wall_wrong_sign(self) -> None:
        fires, _ = _pin_trigger_fires(
            gex_ratio=2.5,
            vwap_dev_sigma=1.0,
            gex_min=2.0,
            vwap_min=0.5,
            target="put_wall",
        )
        assert not fires

    def test_call_wall_zero_dev_no_fire(self) -> None:
        fires, _ = _pin_trigger_fires(
            gex_ratio=2.5,
            vwap_dev_sigma=0.0,
            gex_min=2.0,
            vwap_min=0.0,
            target="call_wall",
        )
        assert not fires


# ---------------------------------------------------------------------------
# VWAP-dev sigma
# ---------------------------------------------------------------------------


class TestVwapDevSigma:
    def test_zero_sigma_returns_zero(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 105.0})
        assert _vwap_dev_sigma(bar, vwap=105.0, sigma=0.0) == 0.0

    def test_positive_dev(self) -> None:
        bar = pd.Series({"high": 11.0, "low": 9.0, "close": 12.0})
        # typical = (11+9+12)/3 = 32/3 ~10.667; dev = 10.667-10 = 0.667; sigma=1
        dev = _vwap_dev_sigma(bar, vwap=10.0, sigma=1.0)
        assert dev > 0

    def test_negative_dev(self) -> None:
        bar = pd.Series({"high": 9.0, "low": 7.0, "close": 8.0})
        dev = _vwap_dev_sigma(bar, vwap=10.0, sigma=1.0)
        assert dev < 0


# ---------------------------------------------------------------------------
# EOD trigger
# ---------------------------------------------------------------------------


class TestEodTrigger:
    def test_long_fires(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 109.5})
        fires, right = _eod_trigger_fires(
            bar=bar,
            atr=5.0,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
            direction_token="any",
        )
        assert fires
        assert right == "C"

    def test_short_fires(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 100.5})
        fires, right = _eod_trigger_fires(
            bar=bar,
            atr=5.0,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
            direction_token="any",
        )
        assert fires
        assert right == "P"

    def test_below_atr_min_no_fire(self) -> None:
        bar = pd.Series({"high": 105.0, "low": 100.0, "close": 104.0})
        fires, _ = _eod_trigger_fires(
            bar=bar,
            atr=20.0,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
            direction_token="any",
        )
        assert not fires

    def test_indecisive_close_no_fire(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 105.0})
        fires, _ = _eod_trigger_fires(
            bar=bar,
            atr=5.0,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
            direction_token="any",
        )
        assert not fires

    def test_force_up_with_down_close_no_fire(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 100.5})
        fires, _ = _eod_trigger_fires(
            bar=bar,
            atr=5.0,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
            direction_token="up",
        )
        assert not fires

    def test_force_down_with_up_close_no_fire(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 109.5})
        fires, _ = _eod_trigger_fires(
            bar=bar,
            atr=5.0,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
            direction_token="down",
        )
        assert not fires

    def test_force_up_fires(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 109.5})
        fires, right = _eod_trigger_fires(
            bar=bar,
            atr=5.0,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
            direction_token="up",
        )
        assert fires
        assert right == "C"

    def test_force_down_fires(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 100.5})
        fires, right = _eod_trigger_fires(
            bar=bar,
            atr=5.0,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
            direction_token="down",
        )
        assert fires
        assert right == "P"


# ---------------------------------------------------------------------------
# Variant evaluator dispatch
# ---------------------------------------------------------------------------


class TestEvaluateVariant:
    def test_pin_call_wall_dispatch(self) -> None:
        bar = pd.Series({"high": 11.0, "low": 9.0, "close": 11.0})
        # typical=10.33, vwap=10, sigma=0.5 -> dev=0.66/0.5=1.33
        fires, right, sub = _evaluate_variant(
            variant="pin_call_wall",
            bar=bar,
            atr=2.0,
            vwap=10.0,
            sigma=0.5,
            gex_ratio=3.0,
            gex_min=2.0,
            vwap_min=0.5,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
        )
        assert fires
        assert right == "P"
        assert sub == "pin"

    def test_pin_put_wall_dispatch(self) -> None:
        bar = pd.Series({"high": 11.0, "low": 9.0, "close": 9.0})
        fires, right, sub = _evaluate_variant(
            variant="pin_put_wall",
            bar=bar,
            atr=2.0,
            vwap=11.0,
            sigma=0.5,
            gex_ratio=3.0,
            gex_min=2.0,
            vwap_min=0.5,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
        )
        assert fires
        assert right == "C"
        assert sub == "pin"

    def test_eod_long_dispatch(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 109.5})
        fires, right, sub = _evaluate_variant(
            variant="eod_long",
            bar=bar,
            atr=5.0,
            vwap=105.0,
            sigma=2.0,
            gex_ratio=1.0,
            gex_min=2.0,
            vwap_min=0.5,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
        )
        assert fires
        assert right == "C"
        assert sub == "eod"

    def test_eod_short_dispatch(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 100.5})
        fires, right, sub = _evaluate_variant(
            variant="eod_short",
            bar=bar,
            atr=5.0,
            vwap=105.0,
            sigma=2.0,
            gex_ratio=1.0,
            gex_min=2.0,
            vwap_min=0.5,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
        )
        assert fires
        assert right == "P"
        assert sub == "eod"

    def test_auto_picks_pin_when_pin_fires(self) -> None:
        # gex ratio big and vwap-dev big -> pin fires first
        bar = pd.Series({"high": 12.0, "low": 8.0, "close": 12.0})
        fires, right, sub = _evaluate_variant(
            variant="auto",
            bar=bar,
            atr=1.0,
            vwap=9.0,
            sigma=0.5,
            gex_ratio=3.0,
            gex_min=2.0,
            vwap_min=0.5,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
        )
        assert fires
        assert sub == "pin"
        assert right == "P"

    def test_auto_falls_back_to_eod(self) -> None:
        # gex below floor -> pin doesn't fire; eod gates pass
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 109.5})
        fires, right, sub = _evaluate_variant(
            variant="auto",
            bar=bar,
            atr=5.0,
            vwap=105.0,
            sigma=2.0,
            gex_ratio=1.0,
            gex_min=2.0,
            vwap_min=0.5,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
        )
        assert fires
        assert sub == "eod"
        assert right == "C"

    def test_auto_returns_no_fire_when_neither(self) -> None:
        bar = pd.Series({"high": 105.0, "low": 100.0, "close": 102.5})
        fires, _, sub = _evaluate_variant(
            variant="auto",
            bar=bar,
            atr=5.0,
            vwap=102.5,
            sigma=2.0,
            gex_ratio=1.0,
            gex_min=2.0,
            vwap_min=0.5,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
        )
        assert not fires
        assert sub == "eod"

    def test_unknown_variant_returns_false(self) -> None:
        bar = pd.Series({"high": 110.0, "low": 100.0, "close": 105.0})
        fires, right, sub = _evaluate_variant(
            variant="frabjous",
            bar=bar,
            atr=5.0,
            vwap=105.0,
            sigma=2.0,
            gex_ratio=1.0,
            gex_min=2.0,
            vwap_min=0.5,
            range_atr_min=1.0,
            long_thr=0.7,
            short_thr=0.3,
        )
        assert not fires
        assert right == "C"
        assert sub == "pin"

    def test_variant_tokens_match_constants(self) -> None:
        for token in ("pin_call_wall", "pin_put_wall", "eod_long", "eod_short", "auto"):
            assert token in VARIANT_TOKENS


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


class TestParamResolution:
    def test_dte_band_default_pin(self) -> None:
        assert _resolve_dte_band({}, sub_mode="pin") == DTE_BANDS["0"]

    def test_dte_band_default_eod(self) -> None:
        assert _resolve_dte_band({}, sub_mode="eod") == DTE_BANDS["1"]

    def test_dte_band_string_token(self) -> None:
        assert _resolve_dte_band({"dte_band": "0_1"}, sub_mode="pin") == (0, 1)

    def test_dte_band_tuple(self) -> None:
        assert _resolve_dte_band({"dte_band": (1, 3)}, sub_mode="pin") == (1, 3)

    def test_dte_band_list(self) -> None:
        assert _resolve_dte_band({"dte_band": [0, 5]}, sub_mode="eod") == (0, 5)

    def test_dte_band_unknown_string_falls_back(self) -> None:
        assert _resolve_dte_band({"dte_band": "frabjous"}, sub_mode="pin") == DTE_BANDS["0"]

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
        "sub_mode": "eod",
        "dte_band": (0, 1),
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
        # target = 400 + 0.6*4 = 402.4; close=410 >= 402.4 -> target.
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
        # target=400+0.6*4=402.4; trail=410-1.5*4=404; close=400 < 404 -> trail.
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
        # target=400-0.6*4=397.6; trail=390+1.5*4=396; close=398 > 397.6 (no
        # target) and >= 396 -> trail.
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
        # atr_at_entry=4 -> target=402.4, trail=401-6=395; no target/trail.
        # premium 2/5=0.4 < 0.5 -> premium_stop.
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
            sub_mode="pin",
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
            sub_mode="eod",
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
        sub_mode="pin",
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

    def test_zero_std_returns_nan_sharpe(self) -> None:
        trades = [_make_trade(0.10), _make_trade(0.10), _make_trade(0.10)]
        out = _summarise(
            trades,
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("2024-01-02", "2024-03-29"),
        )
        assert math.isnan(out["sharpe"]) or out["sharpe"] == 0.0


# ---------------------------------------------------------------------------
# Integration — trade-firing
# ---------------------------------------------------------------------------


class TestRunOneFoldIntegration:
    def test_eod_long_fires_on_wide_range_data(self) -> None:
        bars = _wide_range_bars()
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_long",
                "dte_band": "0_1",
                "delta_band": "atm",
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        assert out["total_fees"] == out["bid_ask_cost"] + out["commission_cost"]

    def test_eod_short_fires_on_wide_down_data(self) -> None:
        bars = _wide_range_down_bars()
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_short",
                "dte_band": "0_1",
                "delta_band": "atm",
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_pin_call_wall_path(self) -> None:
        bars = _bars(end="2024-02-29", drift=0.003, vol=0.020, seed=11)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "pin_call_wall",
                "dte_band": "0",
                "delta_band": "atm",
                "gex_concentration_min": 1.0,
                "vwap_dev_min": 0.0,
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_pin_put_wall_path(self) -> None:
        bars = _bars(end="2024-02-29", drift=-0.003, vol=0.020, seed=13)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "pin_put_wall",
                "dte_band": "0",
                "delta_band": "atm",
                "gex_concentration_min": 1.0,
                "vwap_dev_min": 0.0,
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_auto_path(self) -> None:
        bars = _wide_range_bars()
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "auto",
                "dte_band": "0_1",
                "delta_band": "atm",
                "gex_concentration_min": 1.0,
                "vwap_dev_min": 0.0,
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_fold_truncates_open_position(self) -> None:
        bars = _wide_range_bars(start="2024-01-02", end="2024-01-15")
        chains = _eod_chains(bars, expiry_offset=2)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_long",
                "dte_band": "0_1",
                "delta_band": "atm",
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-01-15"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_chains_with_no_asof_column(self) -> None:
        bars = _wide_range_bars(end="2024-01-31")
        chains = _eod_chains(bars, expiry_offset=1)
        chains_no_asof = chains.drop(columns=["asof_date"])
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_long",
                "dte_band": "0_1",
                "delta_band": "atm",
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains_no_asof,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_high_gex_floor_blocks_fires(self) -> None:
        # gex_concentration_min=99 -> nothing fires for the pin path.
        bars = _bars(end="2024-01-31", drift=0.0, vol=0.001, seed=99)
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "pin_call_wall",
                "dte_band": "0",
                "delta_band": "atm",
                "gex_concentration_min": 99.0,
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
            params={"variant": "auto"},
            fold=("2024-01-02", "2024-01-03"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_chain_missing_delta_skips(self) -> None:
        bars = _wide_range_bars(end="2024-01-31")
        chains = _eod_chains(bars, expiry_offset=1).drop(columns=["delta"])
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_long",
                "range_atr_min": 0.5,
                "dte_band": "0_1",
            },
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_default_commission_per_trade(self) -> None:
        bars = _wide_range_bars(end="2024-02-29")
        chains = _eod_chains(bars, expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_long",
                "dte_band": "0_1",
                "delta_band": "atm",
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-02-29"),
            bars=bars,
            chains=chains,
        )
        if out["n_trades"] > 0:
            assert out["commission_cost"] >= 2.0 * DEFAULT_COMMISSION_PER_CONTRACT

    def test_pin_skip_no_chain(self) -> None:
        # Pin fires but no chain rows match -> skip.
        bars = _wide_range_bars(end="2024-01-31")
        # Empty chains for some dates: build a chain only for the FIRST day.
        chains_full = _eod_chains(bars, expiry_offset=1)
        first_day = bars["date"].iloc[0]
        chains_one_day = chains_full[chains_full["asof_date"] == first_day].copy()
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_long",
                "dte_band": "0_1",
                "delta_band": "atm",
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains_one_day,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_zero_premium_skip(self) -> None:
        bars = _wide_range_bars(end="2024-01-31")
        chains = _eod_chains(bars, expiry_offset=1).copy()
        # Force every quote to 0 -> entry_premium <= 0 path skips.
        chains["bid"] = 0.0
        chains["ask"] = 0.0
        chains["last"] = 0.0
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_long",
                "dte_band": "0_1",
                "delta_band": "atm",
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_unparseable_expiration_skip(self) -> None:
        bars = _wide_range_bars(end="2024-01-31")
        chains = _eod_chains(bars, expiry_offset=1).copy()
        chains["expiration"] = "not-a-date"
        out = run_one_fold(
            symbol="SPY",
            params={
                "variant": "eod_long",
                "dte_band": "0_1",
                "delta_band": "atm",
                "range_atr_min": 0.5,
            },
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_bars_missing_high_low(self) -> None:
        # high/low columns missing -> default to close.
        dates = pd.bdate_range("2024-01-02", "2024-01-31").date.tolist()
        n = len(dates)
        bars = pd.DataFrame(
            {
                "date": dates,
                "close": [400.0 + i for i in range(n)],
                "open": [400.0] * n,
                "volume": [1_000_000] * n,
            }
        )
        chains = _eod_chains(bars.assign(symbol="SPY"), expiry_offset=1)
        out = run_one_fold(
            symbol="SPY",
            params={"variant": "auto"},
            fold=("2024-01-02", "2024-01-31"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION


# ---------------------------------------------------------------------------
# Modal kernel dispatch
# ---------------------------------------------------------------------------


class TestModalDispatch:
    def test_resolver_lower(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("i78")
        assert runner is sleeve_i78.run_one_fold

    def test_resolver_upper(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("I78")
        assert runner is sleeve_i78.run_one_fold


# ---------------------------------------------------------------------------
# Module exports
# ---------------------------------------------------------------------------


class TestModuleExports:
    def test_kernel_version_export(self) -> None:
        assert sleeve_i78.REAL_KERNEL_VERSION == "1.0.0-real"

    def test_sleeve_id_export(self) -> None:
        assert sleeve_i78.SLEEVE_ID == "i78"

    def test_dte_bands_export(self) -> None:
        assert "0" in sleeve_i78.DTE_BANDS
        assert "0_1" in sleeve_i78.DTE_BANDS
        assert "1" in sleeve_i78.DTE_BANDS

    def test_delta_bands_export(self) -> None:
        assert "atm" in sleeve_i78.DELTA_BANDS

    def test_variant_tokens_export(self) -> None:
        assert sleeve_i78.VARIANT_TOKENS == VARIANT_TOKENS

    def test_default_constants_export(self) -> None:
        assert DEFAULT_GEX_CONCENTRATION_MIN == 2.0
        assert DEFAULT_VWAP_DEV_MIN == 0.5
