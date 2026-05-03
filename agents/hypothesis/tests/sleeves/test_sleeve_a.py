"""Tests for Sleeve A (Trend Continuation Long) real-kernel ``run_one_fold``.

Coverage targets:

* trend regime detection (all five ``trend_filter`` tokens including
  the Sleeve-A signature ``ema_stack_aligned``)
* EMA-stack alignment helper (aligned / mis-ordered / negative-slope /
  NaN edge cases)
* pullback detection (proximity gating)
* entry trigger logic (all four ``entry_trigger`` tokens)
* exit logic (trail / target / time / swing-high / hybrid /
  premium-stop / premium-zero / max-hold)
* zero-trade folds (empty bars, missing close, too-short series)
* missing chain data robustness (empty chains, no match in band,
  expiration parse failure)
* fee math (entry+exit spread, 2x commission per round-trip)
* result-dict shape conformance to the kernel contract
* sharpe / t-stat / profit_factor degenerate paths (NaN, inf)
* WIRING_PROVEN log marker fires on first real chain consumption
* dispatch via ``optionsr_compute.modal_runner._resolve_sleeve_runner``

The fixtures are deterministic numpy / pandas frames so the assertions
can be expectation-based.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
from typing import Any

import numpy as np
import pandas as pd
import pytest
from optionsr_hypothesis.sleeves import sleeve_a
from optionsr_hypothesis.sleeves.sleeve_a import (
    DEFAULT_COMMISSION_PER_CONTRACT,
    DELTA_BANDS,
    DTE_BANDS,
    EMA_STACK_LOOKBACKS,
    REAL_KERNEL_VERSION,
    SLEEVE_ID,
    TREND_FILTER_TOKENS,
    _adx,
    _atr,
    _chains_at,
    _coerce_date,
    _decide_exit,
    _ema,
    _ema_stack_aligned,
    _empty_result,
    _entry_trigger_fires,
    _lookup_quote,
    _quote_mid,
    _quote_spread,
    _resolve_delta_band,
    _resolve_dte_band,
    _resolve_ema_pair,
    _rsi,
    _select_call_for_entry,
    _slope,
    _summarise,
    _Trade,
    _trend_filter_pass,
    run_one_fold,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _trending_bars(
    start: str = "2023-01-02",
    end: str = "2024-12-31",
    drift: float = 0.0015,
    vol: float = 0.010,
    base: float = 100.0,
    seed: int = 42,
) -> pd.DataFrame:
    """Generate a positively trending daily-bars frame for tests."""

    dates = pd.bdate_range(start, end).date.tolist()
    n = len(dates)
    rng = np.random.default_rng(seed)
    log_returns = rng.normal(drift, vol, size=n)
    closes = base * np.exp(np.cumsum(log_returns))
    return pd.DataFrame(
        {
            "symbol": "TEST",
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
    expiry_offset: int = 35,
    strike_offsets: tuple[int, ...] = (-5, -2, 0, 2, 5, 10),
    delta_for: dict[str, float] | None = None,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    deltas = delta_for or {"-5": 0.70, "-2": 0.60, "0": 0.50, "2": 0.40, "5": 0.30, "10": 0.15}
    for _, b in bars.iterrows():
        asof = b["date"]
        expiry = asof + datetime.timedelta(days=expiry_offset)
        for k_off in strike_offsets:
            for right in ("C", "P"):
                k = float(round(float(b["close"]) + k_off))
                base_mid = max(0.5, 8.0 - abs(k_off) * 0.5)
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
        out = _empty_result(
            "SPY", SLEEVE_ID, {"x": 1}, ("2024-01-02", "2024-03-29")
        )
        assert set(out) == _KERNEL_REQUIRED_FIELDS
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert math.isnan(out["profit_factor"])
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        json.loads(out["params"])

    def test_run_one_fold_empty_bars_returns_zero_trades(self) -> None:
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert out["n_trades"] == 0
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_run_one_fold_missing_close_column_returns_zero(self) -> None:
        bars = pd.DataFrame({"date": [datetime.date(2024, 1, 2)]})
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-01-02"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_run_one_fold_all_dates_unparseable_returns_zero(self) -> None:
        bars = pd.DataFrame(
            {"date": ["not-a-date"], "close": [100.0], "high": [101.0], "low": [99.0]}
        )
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-01-02"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0


# ---------------------------------------------------------------------------
# Indicator helpers
# ---------------------------------------------------------------------------


class TestIndicators:
    def test_ema_constant_series(self) -> None:
        s = pd.Series([10.0] * 30)
        ema = _ema(s, 5)
        assert ema.iloc[-1] == pytest.approx(10.0)

    def test_rsi_all_up_returns_100(self) -> None:
        s = pd.Series(np.arange(1, 100, dtype=float))
        rsi = _rsi(s, 14)
        assert rsi.iloc[-1] == pytest.approx(100.0, rel=1e-3)

    def test_rsi_all_down_returns_0(self) -> None:
        s = pd.Series(np.arange(100, 1, -1, dtype=float))
        rsi = _rsi(s, 14)
        assert rsi.iloc[-1] < 5.0

    def test_atr_positive(self) -> None:
        h = pd.Series(np.linspace(110, 120, 30))
        low_s = pd.Series(np.linspace(100, 110, 30))
        c = pd.Series(np.linspace(105, 115, 30))
        atr = _atr(h, low_s, c, 14)
        assert atr.iloc[-1] > 0

    def test_adx_trending_series_high(self) -> None:
        n = 100
        c = pd.Series(np.linspace(100, 200, n))
        h = c + 1
        low_s = c - 1
        adx = _adx(h, low_s, c, 14)
        assert adx.iloc[-1] > 20

    def test_slope_positive_for_uptrend(self) -> None:
        s = pd.Series(np.linspace(100, 130, 250))
        slp = _slope(s, 200)
        assert slp.iloc[-1] > 0


# ---------------------------------------------------------------------------
# EMA stack alignment helper (Sleeve-A signature)
# ---------------------------------------------------------------------------


class TestEmaStackAlignment:
    def test_aligned_ascending_with_positive_slopes(self) -> None:
        # ema8 > ema13 > ema21 > ema34 > ema55 > ema89, all slopes >= 0.
        ema_values = (110.0, 108.0, 106.0, 104.0, 102.0, 100.0)
        ema_slopes = (0.5, 0.4, 0.3, 0.2, 0.1, 0.05)
        assert _ema_stack_aligned(ema_values=ema_values, ema_slopes=ema_slopes)

    def test_aligned_with_zero_slopes_passes(self) -> None:
        # Zero is on the >= boundary; should pass.
        ema_values = (110.0, 108.0, 106.0, 104.0, 102.0, 100.0)
        ema_slopes = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        assert _ema_stack_aligned(ema_values=ema_values, ema_slopes=ema_slopes)

    def test_misordered_values_fails(self) -> None:
        # ema13 above ema8 — broken descending order.
        ema_values = (108.0, 110.0, 106.0, 104.0, 102.0, 100.0)
        ema_slopes = (0.5, 0.4, 0.3, 0.2, 0.1, 0.05)
        assert not _ema_stack_aligned(ema_values=ema_values, ema_slopes=ema_slopes)

    def test_one_negative_slope_fails(self) -> None:
        ema_values = (110.0, 108.0, 106.0, 104.0, 102.0, 100.0)
        ema_slopes = (0.5, 0.4, -0.01, 0.2, 0.1, 0.05)
        assert not _ema_stack_aligned(ema_values=ema_values, ema_slopes=ema_slopes)

    def test_nan_value_fails_closed(self) -> None:
        ema_values = (float("nan"), 108.0, 106.0, 104.0, 102.0, 100.0)
        ema_slopes = (0.5, 0.4, 0.3, 0.2, 0.1, 0.05)
        assert not _ema_stack_aligned(ema_values=ema_values, ema_slopes=ema_slopes)

    def test_nan_slope_fails_closed(self) -> None:
        ema_values = (110.0, 108.0, 106.0, 104.0, 102.0, 100.0)
        ema_slopes = (0.5, 0.4, float("nan"), 0.2, 0.1, 0.05)
        assert not _ema_stack_aligned(ema_values=ema_values, ema_slopes=ema_slopes)

    def test_wrong_length_fails(self) -> None:
        ema_values = (110.0, 108.0, 106.0)
        ema_slopes = (0.5, 0.4, 0.3)
        assert not _ema_stack_aligned(ema_values=ema_values, ema_slopes=ema_slopes)

    def test_equal_adjacent_values_fails(self) -> None:
        # Strict inequality required: equal values do not constitute
        # an aligned stack.
        ema_values = (108.0, 108.0, 106.0, 104.0, 102.0, 100.0)
        ema_slopes = (0.5, 0.4, 0.3, 0.2, 0.1, 0.05)
        assert not _ema_stack_aligned(ema_values=ema_values, ema_slopes=ema_slopes)

    def test_lookback_constants_are_canonical(self) -> None:
        assert EMA_STACK_LOOKBACKS == (8, 13, 21, 34, 55, 89)


# ---------------------------------------------------------------------------
# Trend / entry trigger gating
# ---------------------------------------------------------------------------


class TestTrendFilter:
    def test_ema_stack_aligned_token_passes_when_aligned(self) -> None:
        assert _trend_filter_pass(
            token="ema_stack_aligned",
            slope_200d=0.0,
            close=100.0,
            sma_200d=99.0,
            sma_50d=99.5,
            ema_values=(110.0, 108.0, 106.0, 104.0, 102.0, 100.0),
            ema_slopes=(0.5, 0.4, 0.3, 0.2, 0.1, 0.05),
        )

    def test_ema_stack_aligned_token_fails_when_misordered(self) -> None:
        assert not _trend_filter_pass(
            token="ema_stack_aligned",
            slope_200d=0.0,
            close=100.0,
            sma_200d=99.0,
            sma_50d=99.5,
            ema_values=(108.0, 110.0, 106.0, 104.0, 102.0, 100.0),
            ema_slopes=(0.5, 0.4, 0.3, 0.2, 0.1, 0.05),
        )

    def test_ema_stack_aligned_token_fails_when_values_omitted(self) -> None:
        # When called without the EMA tuples, the token must fail-closed.
        assert not _trend_filter_pass(
            token="ema_stack_aligned",
            slope_200d=0.0,
            close=100.0,
            sma_200d=99.0,
            sma_50d=99.5,
        )

    def test_ema_stack_aligned_token_fails_when_slopes_omitted(self) -> None:
        assert not _trend_filter_pass(
            token="ema_stack_aligned",
            slope_200d=0.0,
            close=100.0,
            sma_200d=99.0,
            sma_50d=99.5,
            ema_values=(110.0, 108.0, 106.0, 104.0, 102.0, 100.0),
            ema_slopes=None,
        )

    def test_slope_200d_pos(self) -> None:
        assert _trend_filter_pass(
            token="slope_200d_pos",
            slope_200d=0.0001,
            close=100.0,
            sma_200d=95.0,
            sma_50d=98.0,
        )
        assert not _trend_filter_pass(
            token="slope_200d_pos",
            slope_200d=-0.0001,
            close=100.0,
            sma_200d=95.0,
            sma_50d=98.0,
        )

    def test_slope_200d_pos_strong(self) -> None:
        assert _trend_filter_pass(
            token="slope_200d_pos_strong",
            slope_200d=0.001,
            close=100.0,
            sma_200d=95.0,
            sma_50d=98.0,
        )
        assert not _trend_filter_pass(
            token="slope_200d_pos_strong",
            slope_200d=1e-5,
            close=100.0,
            sma_200d=95.0,
            sma_50d=98.0,
        )

    def test_slope_50d_above_200d(self) -> None:
        assert _trend_filter_pass(
            token="slope_50d_above_200d",
            slope_200d=-0.001,
            close=100.0,
            sma_200d=95.0,
            sma_50d=98.0,
        )
        assert not _trend_filter_pass(
            token="slope_50d_above_200d",
            slope_200d=0.001,
            close=100.0,
            sma_200d=98.0,
            sma_50d=95.0,
        )

    def test_above_200d_sma(self) -> None:
        assert _trend_filter_pass(
            token="above_200d_sma",
            slope_200d=0.0,
            close=101.0,
            sma_200d=100.0,
            sma_50d=99.0,
        )
        assert not _trend_filter_pass(
            token="above_200d_sma",
            slope_200d=0.0,
            close=99.0,
            sma_200d=100.0,
            sma_50d=99.0,
        )

    def test_unknown_token_returns_false(self) -> None:
        assert not _trend_filter_pass(
            token="not_a_real_token",
            slope_200d=1.0,
            close=100.0,
            sma_200d=99.0,
            sma_50d=98.0,
        )

    def test_trend_filter_tokens_includes_sleeve_a_signature(self) -> None:
        assert "ema_stack_aligned" in TREND_FILTER_TOKENS


class TestEntryTrigger:
    def _bar(self, **fields: float) -> pd.Series:
        defaults = {
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.5,
        }
        defaults.update(fields)
        return pd.Series(defaults)

    def test_reversal_candle_hammer(self) -> None:
        bar = self._bar(open=100.0, close=100.4, high=100.5, low=98.0)
        assert _entry_trigger_fires(
            token="reversal_candle",
            bar=bar,
            prev_bar=None,
            rsi2=50.0,
            rsi14=50.0,
            ema_short=100.0,
            ema_long=100.0,
        )

    def test_reversal_candle_doji_no_trigger(self) -> None:
        bar = self._bar(open=100.0, close=99.0, high=101.0, low=99.0)
        assert not _entry_trigger_fires(
            token="reversal_candle",
            bar=bar,
            prev_bar=None,
            rsi2=50.0,
            rsi14=50.0,
            ema_short=100.0,
            ema_long=100.0,
        )

    def test_momentum_reset_rsi2_oversold_close_up(self) -> None:
        prev = self._bar(close=99.0)
        bar = self._bar(open=99.5, close=100.0)
        assert _entry_trigger_fires(
            token="momentum_reset_rsi2",
            bar=bar,
            prev_bar=prev,
            rsi2=5.0,
            rsi14=40.0,
            ema_short=100.0,
            ema_long=100.0,
        )

    def test_momentum_reset_rsi2_no_prev_bar(self) -> None:
        bar = self._bar()
        assert not _entry_trigger_fires(
            token="momentum_reset_rsi2",
            bar=bar,
            prev_bar=None,
            rsi2=5.0,
            rsi14=40.0,
            ema_short=100.0,
            ema_long=100.0,
        )

    def test_stoch_cross_up(self) -> None:
        prev = self._bar(close=99.0)
        bar = self._bar(close=99.5)
        assert _entry_trigger_fires(
            token="stoch_cross_up",
            bar=bar,
            prev_bar=prev,
            rsi2=10.0,
            rsi14=30.0,
            ema_short=100.0,
            ema_long=100.0,
        )

    def test_stoch_cross_up_no_prev_bar(self) -> None:
        bar = self._bar()
        assert not _entry_trigger_fires(
            token="stoch_cross_up",
            bar=bar,
            prev_bar=None,
            rsi2=10.0,
            rsi14=30.0,
            ema_short=100.0,
            ema_long=100.0,
        )

    def test_ema_touch_and_close_above(self) -> None:
        bar = self._bar(low=99.0, close=100.5)
        assert _entry_trigger_fires(
            token="ema_touch_and_close_above",
            bar=bar,
            prev_bar=None,
            rsi2=50.0,
            rsi14=50.0,
            ema_short=99.5,
            ema_long=99.0,
        )

    def test_unknown_trigger_returns_false(self) -> None:
        assert not _entry_trigger_fires(
            token="unknown",
            bar=self._bar(),
            prev_bar=None,
            rsi2=50.0,
            rsi14=50.0,
            ema_short=100.0,
            ema_long=100.0,
        )


# ---------------------------------------------------------------------------
# Param resolution helpers
# ---------------------------------------------------------------------------


class TestParamResolution:
    def test_resolve_ema_pair_from_pair(self) -> None:
        assert _resolve_ema_pair({"ema_pair": (10, 30)}) == (10, 30)
        assert _resolve_ema_pair({"ema_pair": [50, 20]}) == (20, 50)

    def test_resolve_ema_pair_from_short_long(self) -> None:
        assert _resolve_ema_pair({"ema_short": 8, "ema_long": 21}) == (8, 21)

    def test_resolve_ema_pair_swaps_when_reversed(self) -> None:
        assert _resolve_ema_pair({"ema_short": 50, "ema_long": 20}) == (20, 50)

    def test_resolve_ema_pair_default(self) -> None:
        # Sleeve A defaults to (8, 21) — the bookends of the trade-relevant
        # section of the 8/13/21/34/55/89 stack.
        assert _resolve_ema_pair({}) == (8, 21)

    def test_resolve_dte_band_token(self) -> None:
        assert _resolve_dte_band({"dte_band": "30_45"}) == DTE_BANDS["30_45"]

    def test_resolve_dte_band_tuple(self) -> None:
        assert _resolve_dte_band({"dte_band": (45, 60)}) == (45, 60)

    def test_resolve_dte_band_default(self) -> None:
        assert _resolve_dte_band({}) == DTE_BANDS["30_45"]

    def test_resolve_delta_band_token(self) -> None:
        assert _resolve_delta_band({"delta_band": "0_55_65"}) == DELTA_BANDS["0_55_65"]

    def test_resolve_delta_band_tuple(self) -> None:
        assert _resolve_delta_band({"delta_band": (0.40, 0.50)}) == (0.40, 0.50)

    def test_resolve_delta_band_default(self) -> None:
        assert _resolve_delta_band({}) == DELTA_BANDS["0_45_55"]


# ---------------------------------------------------------------------------
# Chain helpers
# ---------------------------------------------------------------------------


class TestChainHelpers:
    def test_coerce_date_passthrough(self) -> None:
        d = datetime.date(2024, 1, 2)
        assert _coerce_date(d) is d

    def test_coerce_date_from_datetime(self) -> None:
        dt = datetime.datetime(2024, 1, 2, 12, 30)
        assert _coerce_date(dt) == datetime.date(2024, 1, 2)

    def test_coerce_date_from_string(self) -> None:
        assert _coerce_date("2024-01-02") == datetime.date(2024, 1, 2)

    def test_coerce_date_from_pandas_timestamp(self) -> None:
        ts = pd.Timestamp("2024-01-02")
        assert _coerce_date(ts) == datetime.date(2024, 1, 2)

    def test_coerce_date_invalid_returns_none(self) -> None:
        assert _coerce_date("not-a-date") is None

    def test_coerce_date_none_returns_none(self) -> None:
        assert _coerce_date(None) is None

    def test_quote_mid_simple(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.20, "last": 1.10})
        assert _quote_mid(row) == pytest.approx(1.10)

    def test_quote_mid_falls_back_to_last_when_bid_ask_zero(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 0.0, "last": 1.5})
        assert _quote_mid(row) == 1.5

    def test_quote_mid_uses_ask_when_bid_zero(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.0, "last": 0.0})
        assert _quote_mid(row) == 1.0

    def test_quote_mid_uses_bid_when_ask_zero(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 0.0, "last": 0.0})
        assert _quote_mid(row) == 1.0

    def test_quote_spread_normal(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.10})
        assert _quote_spread(row) == pytest.approx(0.10)

    def test_quote_spread_zero_when_bid_zero(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.0})
        assert _quote_spread(row) == 0.0

    def test_chains_at_no_match_returns_none(self) -> None:
        chains = pd.DataFrame(
            {"asof_date": [datetime.date(2024, 1, 3)], "strike": [100.0]}
        )
        assert _chains_at(chains, datetime.date(2024, 1, 2)) is None

    def test_chains_at_empty_returns_none(self) -> None:
        assert _chains_at(pd.DataFrame(), datetime.date(2024, 1, 2)) is None

    def test_chains_at_none_returns_none(self) -> None:
        assert _chains_at(None, datetime.date(2024, 1, 2)) is None

    def test_chains_at_no_asof_column_returns_input(self) -> None:
        chains = pd.DataFrame({"strike": [100.0]})
        out = _chains_at(chains, datetime.date(2024, 1, 2))
        assert out is not None and len(out) == 1

    def test_lookup_quote_returns_closest_strike(self) -> None:
        date = datetime.date(2024, 1, 2)
        exp = datetime.date(2024, 2, 1)
        chains = pd.DataFrame(
            {
                "asof_date": [date, date, date],
                "expiration": [exp, exp, exp],
                "strike": [95.0, 100.0, 105.0],
                "right": ["C", "C", "C"],
                "bid": [5.0, 2.0, 0.5],
                "ask": [5.10, 2.10, 0.55],
            }
        )
        q = _lookup_quote(chains, date, exp, 100.5)
        assert q is not None
        assert q["strike"] == 100.0

    def test_lookup_quote_no_match_returns_none(self) -> None:
        date = datetime.date(2024, 1, 2)
        exp = datetime.date(2024, 2, 1)
        chains = pd.DataFrame(
            {
                "asof_date": [date],
                "expiration": [exp],
                "strike": [100.0],
                "right": ["P"],
                "bid": [1.0],
                "ask": [1.10],
            }
        )
        assert _lookup_quote(chains, date, exp, 100.0) is None

    def test_lookup_quote_no_strike_column_returns_first_row(self) -> None:
        date = datetime.date(2024, 1, 2)
        exp = datetime.date(2024, 2, 1)
        chains = pd.DataFrame(
            {
                "asof_date": [date],
                "expiration": [exp],
                "right": ["C"],
                "bid": [1.0],
                "ask": [1.10],
            }
        )
        q = _lookup_quote(chains, date, exp, 100.0)
        assert q is not None

    def test_lookup_quote_chains_today_empty(self) -> None:
        chains = pd.DataFrame()
        assert (
            _lookup_quote(
                chains, datetime.date(2024, 1, 2), datetime.date(2024, 2, 1), 100.0
            )
            is None
        )

    def test_select_call_for_entry_picks_centre_of_band(self) -> None:
        date = datetime.date(2024, 1, 2)
        exp = date + datetime.timedelta(days=35)
        chains = pd.DataFrame(
            {
                "asof_date": [date] * 4,
                "expiration": [exp] * 4,
                "strike": [95.0, 100.0, 105.0, 110.0],
                "right": ["C", "C", "C", "C"],
                "bid": [5.0, 2.0, 1.0, 0.5],
                "ask": [5.10, 2.10, 1.10, 0.55],
                "delta": [0.75, 0.50, 0.30, 0.20],
            }
        )
        q = _select_call_for_entry(
            chains, asof=date, dte_band=(30, 45), delta_band=(0.45, 0.55), underlying=100.0
        )
        assert q is not None
        assert q["delta"] == pytest.approx(0.50)

    def test_select_call_for_entry_no_call(self) -> None:
        date = datetime.date(2024, 1, 2)
        exp = date + datetime.timedelta(days=35)
        chains = pd.DataFrame(
            {
                "asof_date": [date],
                "expiration": [exp],
                "strike": [100.0],
                "right": ["P"],
                "bid": [1.0],
                "ask": [1.10],
                "delta": [-0.5],
            }
        )
        assert (
            _select_call_for_entry(
                chains, asof=date, dte_band=(30, 45), delta_band=(0.45, 0.55), underlying=100.0
            )
            is None
        )

    def test_select_call_for_entry_no_match_in_dte(self) -> None:
        date = datetime.date(2024, 1, 2)
        exp = date + datetime.timedelta(days=5)
        chains = pd.DataFrame(
            {
                "asof_date": [date],
                "expiration": [exp],
                "strike": [100.0],
                "right": ["C"],
                "bid": [1.0],
                "ask": [1.10],
                "delta": [0.5],
            }
        )
        assert (
            _select_call_for_entry(
                chains, asof=date, dte_band=(30, 45), delta_band=(0.45, 0.55), underlying=100.0
            )
            is None
        )

    def test_select_call_for_entry_no_match_in_delta_band(self) -> None:
        date = datetime.date(2024, 1, 2)
        exp = date + datetime.timedelta(days=35)
        chains = pd.DataFrame(
            {
                "asof_date": [date],
                "expiration": [exp],
                "strike": [100.0],
                "right": ["C"],
                "bid": [1.0],
                "ask": [1.10],
                "delta": [0.10],
            }
        )
        assert (
            _select_call_for_entry(
                chains, asof=date, dte_band=(30, 45), delta_band=(0.45, 0.55), underlying=100.0
            )
            is None
        )

    def test_select_call_for_entry_empty_returns_none(self) -> None:
        date = datetime.date(2024, 1, 2)
        assert (
            _select_call_for_entry(
                pd.DataFrame(),
                asof=date,
                dte_band=(30, 45),
                delta_band=(0.45, 0.55),
                underlying=100.0,
            )
            is None
        )

    def test_select_call_for_entry_unparseable_expiration(self) -> None:
        date = datetime.date(2024, 1, 2)
        chains = pd.DataFrame(
            {
                "asof_date": [date],
                "expiration": ["bad-date"],
                "strike": [100.0],
                "right": ["C"],
                "bid": [1.0],
                "ask": [1.10],
                "delta": [0.5],
            }
        )
        assert (
            _select_call_for_entry(
                chains, asof=date, dte_band=(30, 45), delta_band=(0.45, 0.55), underlying=100.0
            )
            is None
        )


# ---------------------------------------------------------------------------
# Exit decision logic
# ---------------------------------------------------------------------------


class TestDecideExit:
    def _open(self, **overrides: Any) -> dict[str, Any]:
        base = {
            "entry_date": datetime.date(2024, 1, 2),
            "entry_premium": 2.00,
            "entry_spread": 0.05,
            "underlying_at_entry": 100.0,
            "atr_at_entry": 1.0,
            "risk_dollars": 1.5,
            "highest_close": 100.0,
            "highest_premium": 2.00,
            "last_premium": 2.00,
            "expiration": datetime.date(2024, 2, 5),
            "strike": 100.0,
        }
        base.update(overrides)
        return base

    def _bar(self, close: float = 100.0, high: float = 101.0, low: float = 99.0) -> pd.Series:
        return pd.Series(
            {"close": close, "high": high, "low": low, "atr14": 1.0, "date": None}
        )

    def test_time_stop_at_dte_band_high(self) -> None:
        out = _decide_exit(
            exit_logic="fixed_r_multiple_1_5",
            bar=self._bar(),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(),
            current_premium=2.0,
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=45,
            dte_band=(30, 45),
        )
        assert out == "time_stop"

    def test_max_hold_when_dte_band_high_exceeds_max(self) -> None:
        out = _decide_exit(
            exit_logic="fixed_r_multiple_1_5",
            bar=self._bar(),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(),
            current_premium=2.0,
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=95,
            dte_band=(30, 100),
        )
        assert out == "max_hold"

    def test_premium_zero(self) -> None:
        out = _decide_exit(
            exit_logic="fixed_r_multiple_1_5",
            bar=self._bar(),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(),
            current_premium=0.0,
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out == "premium_zero"

    def test_trailing_stop_chandelier_fires(self) -> None:
        out = _decide_exit(
            exit_logic="trailing_stop_chandelier",
            bar=self._bar(close=95.0),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(atr_at_entry=1.0),
            current_premium=1.5,
            highest_close=105.0,
            highest_premium=3.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out == "trailing_stop"

    def test_trailing_stop_uses_default_atr_when_zero(self) -> None:
        out = _decide_exit(
            exit_logic="trail",
            bar=self._bar(close=85.0),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(atr_at_entry=0.0),
            current_premium=1.5,
            highest_close=100.0,
            highest_premium=3.0,
            atr_now=0.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out == "trailing_stop"

    def test_fixed_r_target_fires(self) -> None:
        out = _decide_exit(
            exit_logic="fixed_r_multiple_1_5",
            bar=self._bar(close=102.0),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(atr_at_entry=1.0),
            current_premium=3.0,
            highest_close=102.0,
            highest_premium=3.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out == "fixed_r_target"

    def test_swing_high_target_fires(self) -> None:
        df = pd.DataFrame(
            {
                "high": [101.0] * 25,
                "low": [99.0] * 25,
                "close": [100.0] * 25,
            }
        )
        out = _decide_exit(
            exit_logic="swing_high_target",
            bar=pd.Series({"close": 101.5, "high": 102.0, "low": 100.0, "atr14": 1.0}),
            df=df,
            i=22,
            open_position=self._open(),
            current_premium=2.5,
            highest_close=101.5,
            highest_premium=2.5,
            atr_now=1.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out == "swing_high_target"

    def test_swing_high_target_no_prior_window(self) -> None:
        out = _decide_exit(
            exit_logic="swing_high_target",
            bar=self._bar(),
            df=pd.DataFrame({"high": [101.0]}),
            i=0,
            open_position=self._open(),
            current_premium=2.0,
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out is None

    def test_hybrid_trail_arm(self) -> None:
        out = _decide_exit(
            exit_logic="hybrid",
            bar=self._bar(close=95.0),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(atr_at_entry=1.0),
            current_premium=1.5,
            highest_close=105.0,
            highest_premium=3.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out == "trailing_stop"

    def test_hybrid_target_arm(self) -> None:
        out = _decide_exit(
            exit_logic="hybrid",
            bar=self._bar(close=102.0),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(atr_at_entry=1.0),
            current_premium=3.0,
            highest_close=102.0,
            highest_premium=3.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out == "fixed_r_target"

    def test_premium_stop_50_percent(self) -> None:
        out = _decide_exit(
            exit_logic="fixed_r_multiple_1_5",
            bar=self._bar(close=100.0),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(entry_premium=2.0, atr_at_entry=10.0),
            current_premium=0.9,
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out == "premium_stop"

    def test_no_exit_returns_none(self) -> None:
        out = _decide_exit(
            exit_logic="fixed_r_multiple_1_5",
            bar=self._bar(close=100.5),
            df=pd.DataFrame(),
            i=0,
            open_position=self._open(atr_at_entry=10.0),
            current_premium=2.0,
            highest_close=100.5,
            highest_premium=2.0,
            atr_now=10.0,
            held_days=5,
            dte_band=(30, 45),
        )
        assert out is None


# ---------------------------------------------------------------------------
# Trade dataclass / fee math
# ---------------------------------------------------------------------------


class TestTradeMath:
    def test_trade_fields(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 9),
            entry_premium=2.0,
            exit_premium=3.0,
            bid_ask_cost=0.10,
            commission_cost=1.30,
            underlying_at_entry=100.0,
            exit_reason="fixed_r_target",
        )
        assert t.gross_pnl == pytest.approx(1.0)
        assert t.net_pnl == pytest.approx(1.0 - 0.10 - 1.30)
        assert t.trade_return == pytest.approx((1.0 - 1.40) / 2.0)

    def test_trade_return_zero_premium(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 9),
            entry_premium=0.0,
            exit_premium=0.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            exit_reason="premium_zero",
        )
        assert t.trade_return == 0.0


# ---------------------------------------------------------------------------
# Summarise helper
# ---------------------------------------------------------------------------


class TestSummarise:
    def _trade(self, *, ret_target: float, ep: float = 2.0) -> _Trade:
        exit_premium = ep * (1.0 + ret_target)
        return _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 9),
            entry_premium=ep,
            exit_premium=exit_premium,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            exit_reason="x",
        )

    def test_no_trades_returns_empty(self) -> None:
        out = _summarise(
            [], symbol="SPY", sleeve=SLEEVE_ID, params={}, fold=("a", "b")
        )
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])

    def test_single_trade_sharpe_nan(self) -> None:
        out = _summarise(
            [self._trade(ret_target=0.05)],
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("a", "b"),
        )
        assert out["n_trades"] == 1
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert out["profit_factor"] == float("inf")

    def test_all_losses_profit_factor_zero(self) -> None:
        out = _summarise(
            [self._trade(ret_target=-0.05), self._trade(ret_target=-0.10)],
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("a", "b"),
        )
        assert out["profit_factor"] == 0.0

    def test_all_zero_returns_profit_factor_nan(self) -> None:
        out = _summarise(
            [self._trade(ret_target=0.0), self._trade(ret_target=0.0)],
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("a", "b"),
        )
        assert math.isnan(out["profit_factor"])

    def test_mixed_returns_metrics_finite(self) -> None:
        out = _summarise(
            [
                self._trade(ret_target=0.10),
                self._trade(ret_target=-0.05),
                self._trade(ret_target=0.15),
                self._trade(ret_target=-0.02),
            ],
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={},
            fold=("a", "b"),
        )
        assert out["n_trades"] == 4
        assert math.isfinite(out["sharpe"])
        assert math.isfinite(out["t_stat"])
        assert out["profit_factor"] > 1.0
        assert 0.0 < out["hit_rate"] < 1.0
        assert math.isfinite(out["pnl"])
        assert math.isfinite(out["max_dd"])

    def test_summarise_includes_kernel_version_and_required_fields(self) -> None:
        out = _summarise(
            [self._trade(ret_target=0.01), self._trade(ret_target=-0.01)],
            symbol="SPY",
            sleeve=SLEEVE_ID,
            params={"x": 1},
            fold=("2024-01", "2024-03"),
        )
        assert set(out) == _KERNEL_REQUIRED_FIELDS
        assert out["kernel_version"] == REAL_KERNEL_VERSION


# ---------------------------------------------------------------------------
# End-to-end run_one_fold integration
# ---------------------------------------------------------------------------


class TestRunOneFoldIntegration:
    def test_fires_trades_on_trending_data(self) -> None:
        bars = _trending_bars(start="2023-01-02", end="2024-12-31", drift=0.0015, vol=0.012)
        chains = _eod_chains(bars)
        out = run_one_fold(
            symbol="TEST",
            params={
                "ema_short": 8,
                "ema_long": 20,
                "adx_threshold": 10,
                "trend_filter": "slope_200d_pos",
                "entry_trigger": "ema_touch_and_close_above",
                "exit_logic": "fixed_r_multiple_1_5",
                "dte_band": "30_45",
                "delta_band": "0_45_55",
                "proximity_pct": 0.05,
            },
            fold=("2023-01-02", "2024-12-31"),
            bars=bars,
            chains=chains,
        )
        assert set(out) == _KERNEL_REQUIRED_FIELDS
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        assert out["n_trades"] >= 1
        assert out["commission_cost"] > 0.0
        assert out["bid_ask_cost"] >= 0.0
        assert out["commission_cost"] == pytest.approx(
            2.0 * DEFAULT_COMMISSION_PER_CONTRACT * out["n_trades"]
        )
        assert out["sleeve"] == SLEEVE_ID
        json.loads(out["params"])

    def test_fires_trades_on_ema_stack_aligned_token(self) -> None:
        # Strong, low-vol uptrend so the stack stays aligned long enough
        # for trades to fire.
        bars = _trending_bars(
            start="2022-01-02", end="2024-12-31", drift=0.0020, vol=0.008, seed=7
        )
        chains = _eod_chains(bars)
        out = run_one_fold(
            symbol="TEST",
            params={
                "ema_short": 8,
                "ema_long": 21,
                "adx_threshold": 10,
                "trend_filter": "ema_stack_aligned",
                "entry_trigger": "ema_touch_and_close_above",
                "exit_logic": "fixed_r_multiple_1_5",
                "dte_band": "30_45",
                "delta_band": "0_45_55",
                "proximity_pct": 0.05,
            },
            fold=("2022-01-02", "2024-12-31"),
            bars=bars,
            chains=chains,
        )
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        assert out["sleeve"] == SLEEVE_ID
        # Strong uptrend -> at least one entry should clear the stack gate.
        assert out["n_trades"] >= 1

    def test_wiring_proven_logged_on_first_entry(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        bars = _trending_bars(start="2023-01-02", end="2024-12-31", drift=0.0015, vol=0.012)
        chains = _eod_chains(bars)
        with caplog.at_level(logging.INFO, logger="optionsr_hypothesis.sleeves.sleeve_a"):
            out = run_one_fold(
                symbol="TEST",
                params={
                    "ema_short": 8,
                    "ema_long": 20,
                    "adx_threshold": 10,
                    "trend_filter": "slope_200d_pos",
                    "entry_trigger": "ema_touch_and_close_above",
                    "exit_logic": "fixed_r_multiple_1_5",
                    "dte_band": "30_45",
                    "delta_band": "0_45_55",
                    "proximity_pct": 0.05,
                },
                fold=("2023-01-02", "2024-12-31"),
                bars=bars,
                chains=chains,
            )
        assert out["n_trades"] >= 1
        wiring_records = [
            r for r in caplog.records if "WIRING_PROVEN" in r.getMessage()
        ]
        assert wiring_records, "WIRING_PROVEN log marker not emitted"
        # Marker fires at most once per fold.
        assert len(wiring_records) == 1
        record = wiring_records[0]
        assert record.levelno == logging.INFO
        assert getattr(record, "kernel_version", None) == REAL_KERNEL_VERSION
        assert getattr(record, "sleeve", None) == SLEEVE_ID
        assert getattr(record, "symbol", None) == "TEST"

    def test_wiring_proven_not_logged_when_no_chain_data(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        bars = _trending_bars(start="2023-01-02", end="2024-06-29")
        with caplog.at_level(logging.INFO, logger="optionsr_hypothesis.sleeves.sleeve_a"):
            out = run_one_fold(
                symbol="TEST",
                params={
                    "ema_short": 8,
                    "ema_long": 20,
                    "adx_threshold": 10,
                    "trend_filter": "slope_200d_pos",
                    "entry_trigger": "ema_touch_and_close_above",
                    "exit_logic": "fixed_r_multiple_1_5",
                    "proximity_pct": 0.05,
                },
                fold=("2023-01-02", "2024-06-29"),
                bars=bars,
                chains=None,
            )
        assert out["n_trades"] == 0
        wiring_records = [
            r for r in caplog.records if "WIRING_PROVEN" in r.getMessage()
        ]
        assert not wiring_records

    def test_no_chain_data_path_zero_trades_no_exception(self) -> None:
        bars = _trending_bars(start="2023-01-02", end="2024-06-29")
        out = run_one_fold(
            symbol="TEST",
            params={
                "ema_short": 8,
                "ema_long": 20,
                "adx_threshold": 10,
                "trend_filter": "slope_200d_pos",
                "entry_trigger": "ema_touch_and_close_above",
                "exit_logic": "fixed_r_multiple_1_5",
                "proximity_pct": 0.05,
            },
            fold=("2023-01-02", "2024-06-29"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_chains_with_no_match_in_band_zero_trades(self) -> None:
        bars = _trending_bars(start="2023-01-02", end="2024-06-29")
        chains = _eod_chains(
            bars,
            delta_for={
                "-5": 0.05,
                "-2": 0.05,
                "0": 0.05,
                "2": 0.05,
                "5": 0.05,
                "10": 0.05,
            },
        )
        out = run_one_fold(
            symbol="TEST",
            params={
                "adx_threshold": 10,
                "trend_filter": "slope_200d_pos",
                "entry_trigger": "ema_touch_and_close_above",
                "exit_logic": "fixed_r_multiple_1_5",
                "dte_band": "30_45",
                "delta_band": "0_45_55",
                "proximity_pct": 0.05,
            },
            fold=("2023-01-02", "2024-06-29"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_downtrend_data_no_trades(self) -> None:
        bars = _trending_bars(
            start="2023-01-02", end="2024-12-31", drift=-0.0020, vol=0.012
        )
        chains = _eod_chains(bars)
        out = run_one_fold(
            symbol="TEST",
            params={
                "adx_threshold": 15,
                "trend_filter": "slope_200d_pos_strong",
                "entry_trigger": "ema_touch_and_close_above",
                "exit_logic": "fixed_r_multiple_1_5",
                "dte_band": "30_45",
                "delta_band": "0_45_55",
                "proximity_pct": 0.02,
            },
            fold=("2023-01-02", "2024-12-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_zero_premium_chain_skips_trades(self) -> None:
        bars = _trending_bars(start="2023-01-02", end="2024-06-29")
        chains = _eod_chains(bars)
        chains["bid"] = 0.0
        chains["ask"] = 0.0
        chains["last"] = 0.0
        out = run_one_fold(
            symbol="TEST",
            params={
                "adx_threshold": 10,
                "trend_filter": "slope_200d_pos",
                "entry_trigger": "ema_touch_and_close_above",
                "exit_logic": "fixed_r_multiple_1_5",
                "proximity_pct": 0.05,
            },
            fold=("2023-01-02", "2024-06-29"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_force_close_at_end_of_fold(self) -> None:
        bars = _trending_bars(start="2023-01-02", end="2024-12-31")
        chains = _eod_chains(bars, expiry_offset=70)
        out = run_one_fold(
            symbol="TEST",
            params={
                "adx_threshold": 10,
                "trend_filter": "slope_200d_pos",
                "entry_trigger": "ema_touch_and_close_above",
                "exit_logic": "swing_high_target",
                "dte_band": "60_90",
                "delta_band": "0_45_55",
                "proximity_pct": 0.05,
            },
            fold=("2023-01-02", "2024-12-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] >= 1
        assert out["sleeve"] == SLEEVE_ID

    def test_dispatch_via_modal_resolver(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("a")
        assert runner is sleeve_a.run_one_fold

    def test_dispatch_via_modal_resolver_uppercase(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("A")
        assert runner is sleeve_a.run_one_fold
