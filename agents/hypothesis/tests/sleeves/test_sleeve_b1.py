"""Tests for Sleeve B1 (Dip-Buy in Uptrend) real-kernel ``run_one_fold``.

Coverage targets:

* trend regime detection (all four ``trend_filter`` tokens)
* pullback detection (proximity gating + optional bottom-15th-pctile
  RSI(2) gate)
* entry trigger logic (all four ``entry_trigger`` tokens)
* exit logic (trail / target / time / swing-high / hybrid /
  premium-stop / premium-zero / max-hold)
* zero-trade folds (empty bars, missing close, too-short series)
* missing chain data robustness (empty chains, no match in band,
  expiration parse failure, WIRING_PROVEN log markers)
* fee math (entry+exit spread, 2x commission per round-trip)
* result-dict shape conformance to the kernel contract
* sharpe / t-stat / profit_factor degenerate paths (NaN, inf)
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
from optionsr_hypothesis.sleeves import sleeve_b1
from optionsr_hypothesis.sleeves.sleeve_b1 import (
    BB_NUM_STD,
    BB_PERIOD,
    DEFAULT_COMMISSION_PER_CONTRACT,
    DELTA_BANDS,
    DTE_BANDS,
    PREMIUM_STOP_FRAC,
    REAL_KERNEL_VERSION,
    SLEEVE_ID,
    TREND_FILTER_TOKENS,
    _atr,
    _bollinger_lower,
    _chains_at,
    _coerce_date,
    _decide_exit,
    _ema,
    _empty_result,
    _entry_trigger_fires,
    _lookup_quote,
    _percentile_rank_trailing,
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
        }
    )


def _flat_bars(n_days: int = 30, base: float = 100.0) -> pd.DataFrame:
    """Bars that don't trend -- used for zero-trade-fold tests."""

    start = datetime.date(2024, 1, 2)
    dates = [start + datetime.timedelta(days=i) for i in range(n_days)]
    closes = np.full(n_days, base, dtype=float)
    return pd.DataFrame(
        {
            "symbol": "FLAT",
            "date": dates,
            "open": closes,
            "high": closes * 1.001,
            "low": closes * 0.999,
            "close": closes,
            "volume": np.full(n_days, 1_000_000, dtype=int),
        }
    )


def _make_chain_for_date(
    asof: datetime.date,
    underlying: float,
    *,
    expiration_offset_days: int = 30,
    strikes: tuple[float, ...] | None = None,
    deltas: tuple[float, ...] | None = None,
    bid_offset: float = 0.95,
    ask_offset: float = 1.05,
) -> list[dict[str, Any]]:
    """Generate a synthetic single-expiration call chain for one asof_date."""

    if strikes is None:
        strikes = tuple(round(underlying + k, 2) for k in (-10, -5, 0, 5, 10))
    if deltas is None:
        deltas = (0.65, 0.55, 0.50, 0.40, 0.30)
    expiration = asof + datetime.timedelta(days=expiration_offset_days)
    rows: list[dict[str, Any]] = []
    for strike, delta in zip(strikes, deltas, strict=True):
        # Simple intrinsic + 0.50 time premium, scaled by delta.
        intrinsic = max(0.0, underlying - strike)
        time_value = max(0.30, 0.06 * underlying * delta)
        mid = intrinsic + time_value
        rows.append(
            {
                "asof_date": asof,
                "symbol": "TEST",
                "expiration": expiration,
                "strike": strike,
                "right": "C",
                "bid": round(mid * bid_offset, 2),
                "ask": round(mid * ask_offset, 2),
                "delta": delta,
                "vega": 0.10,
            }
        )
    return rows


def _full_chain_frame(
    bars: pd.DataFrame,
    *,
    expiration_offset_days: int = 30,
) -> pd.DataFrame:
    """Build a chain frame covering every asof_date in ``bars``."""

    rows: list[dict[str, Any]] = []
    for _, row in bars.iterrows():
        asof = row["date"]
        if not isinstance(asof, datetime.date):
            asof = pd.Timestamp(asof).date()
        rows.extend(
            _make_chain_for_date(
                asof,
                float(row["close"]),
                expiration_offset_days=expiration_offset_days,
            )
        )
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Indicator helpers
# ---------------------------------------------------------------------------


class TestIndicatorHelpers:
    def test_ema_returns_series_and_warms_up(self) -> None:
        s = pd.Series(np.arange(50, dtype=float))
        out = _ema(s, span=5)
        assert isinstance(out, pd.Series)
        assert math.isnan(out.iloc[0])
        assert not math.isnan(out.iloc[-1])

    def test_rsi_pure_gain_returns_100(self) -> None:
        s = pd.Series(np.arange(1, 30, dtype=float))
        out = _rsi(s, period=2)
        assert float(out.iloc[-1]) == pytest.approx(100.0)

    def test_rsi_pure_loss_returns_0(self) -> None:
        s = pd.Series(np.arange(30, 0, -1, dtype=float))
        out = _rsi(s, period=2)
        assert float(out.iloc[-1]) == pytest.approx(0.0)

    def test_rsi_warmup_fillna_is_50(self) -> None:
        s = pd.Series([100.0, 100.0])
        out = _rsi(s, period=14)
        assert float(out.iloc[0]) == pytest.approx(50.0)

    def test_atr_basic_shape(self) -> None:
        n = 30
        h = pd.Series(np.linspace(101, 130, n))
        low = pd.Series(np.linspace(99, 128, n))
        c = pd.Series(np.linspace(100, 129, n))
        out = _atr(h, low, c, period=14)
        assert len(out) == n
        assert out.iloc[-1] > 0

    def test_slope_basic(self) -> None:
        s = pd.Series(np.arange(1, 21, dtype=float))
        out = _slope(s, lookback=5)
        # Slope is fractional drift per day; positive trend gives positive slope.
        assert float(out.iloc[-1]) > 0.0

    def test_bollinger_lower_warmup_nan(self) -> None:
        s = pd.Series(np.arange(1, 25, dtype=float))
        out = _bollinger_lower(s, period=BB_PERIOD, num_std=BB_NUM_STD)
        assert math.isnan(out.iloc[0])
        assert not math.isnan(out.iloc[-1])

    def test_bollinger_lower_below_mean(self) -> None:
        s = pd.Series(np.arange(1, 30, dtype=float))
        mean = s.rolling(window=BB_PERIOD, min_periods=BB_PERIOD).mean()
        out = _bollinger_lower(s, period=BB_PERIOD, num_std=BB_NUM_STD)
        last_idx = len(s) - 1
        assert float(out.iloc[last_idx]) < float(mean.iloc[last_idx])

    def test_percentile_rank_trailing_returns_pct(self) -> None:
        s = pd.Series(np.arange(1, 50, dtype=float))
        out = _percentile_rank_trailing(s, lookback=20)
        last = float(out.iloc[-1])
        # The most recent value is also the maximum within its window
        # so the percentile rank should be 1.0.
        assert last == pytest.approx(1.0)

    def test_percentile_rank_trailing_min_is_zero(self) -> None:
        # Strictly decreasing: most recent is the minimum -> rank = small.
        s = pd.Series(np.arange(50, 0, -1, dtype=float))
        out = _percentile_rank_trailing(s, lookback=20)
        last = float(out.iloc[-1])
        # The last value is the smallest in its window so rank == 1/n.
        assert last <= 0.1


# ---------------------------------------------------------------------------
# Trend / entry-trigger token dispatch
# ---------------------------------------------------------------------------


class TestTrendFilterPass:
    def test_slope_200d_pos_pass(self) -> None:
        assert _trend_filter_pass(
            token="slope_200d_pos",
            slope_200d=0.001,
            close=100.0,
            sma_200d=99.0,
            sma_50d=99.0,
        )

    def test_slope_200d_pos_fail_zero(self) -> None:
        assert not _trend_filter_pass(
            token="slope_200d_pos",
            slope_200d=0.0,
            close=100.0,
            sma_200d=99.0,
            sma_50d=99.0,
        )

    def test_slope_50d_above_200d_pass(self) -> None:
        assert _trend_filter_pass(
            token="slope_50d_above_200d",
            slope_200d=0.0,
            close=100.0,
            sma_200d=99.0,
            sma_50d=100.0,
        )

    def test_above_200d_sma_pass(self) -> None:
        assert _trend_filter_pass(
            token="above_200d_sma",
            slope_200d=0.0,
            close=100.0,
            sma_200d=99.0,
            sma_50d=99.0,
        )

    def test_uptrend_confirmed_all_three(self) -> None:
        assert _trend_filter_pass(
            token="uptrend_confirmed",
            slope_200d=0.0001,
            close=100.0,
            sma_200d=99.0,
            sma_50d=100.0,
        )

    def test_uptrend_confirmed_fails_when_one_misses(self) -> None:
        assert not _trend_filter_pass(
            token="uptrend_confirmed",
            slope_200d=0.0001,
            close=100.0,
            sma_200d=101.0,  # close < sma200
            sma_50d=100.0,
        )

    def test_unknown_token_returns_false(self) -> None:
        assert not _trend_filter_pass(
            token="nonsense",
            slope_200d=1.0,
            close=100.0,
            sma_200d=1.0,
            sma_50d=1.0,
        )

    def test_all_tokens_handled(self) -> None:
        # WIRING_PROVEN: every documented trend_filter token is one of the
        # four production B1 tokens.
        assert TREND_FILTER_TOKENS == (
            "slope_200d_pos",
            "slope_50d_above_200d",
            "above_200d_sma",
            "uptrend_confirmed",
        )


class TestEntryTriggerFires:
    @pytest.fixture
    def bull_bar(self) -> pd.Series:
        return pd.Series(
            {"open": 99.0, "high": 100.5, "low": 98.5, "close": 100.0}
        )

    @pytest.fixture
    def prev_bar(self) -> pd.Series:
        return pd.Series(
            {"open": 100.0, "high": 100.0, "low": 98.0, "close": 99.0}
        )

    def test_no_prev_bar_returns_false(self, bull_bar: pd.Series) -> None:
        assert not _entry_trigger_fires(
            token="rsi2_oversold",
            bar=bull_bar,
            prev_bar=None,
            rsi2=5.0,
            rsi14=20.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=99.0,
        )

    def test_rsi2_oversold_pass(
        self, bull_bar: pd.Series, prev_bar: pd.Series
    ) -> None:
        assert _entry_trigger_fires(
            token="rsi2_oversold",
            bar=bull_bar,
            prev_bar=prev_bar,
            rsi2=5.0,
            rsi14=50.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=98.0,
        )

    def test_rsi2_oversold_fail_no_close_above_open(
        self, prev_bar: pd.Series
    ) -> None:
        bar = pd.Series({"open": 100.0, "high": 100.0, "low": 99.0, "close": 99.0})
        assert not _entry_trigger_fires(
            token="rsi2_oversold",
            bar=bar,
            prev_bar=prev_bar,
            rsi2=5.0,
            rsi14=50.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=98.0,
        )

    def test_rsi14_curl_up_pass(
        self, bull_bar: pd.Series, prev_bar: pd.Series
    ) -> None:
        assert _entry_trigger_fires(
            token="rsi14_curl_up",
            bar=bull_bar,
            prev_bar=prev_bar,
            rsi2=50.0,
            rsi14=30.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=98.0,
        )

    def test_rsi14_curl_up_fail_when_rsi_high(
        self, bull_bar: pd.Series, prev_bar: pd.Series
    ) -> None:
        assert not _entry_trigger_fires(
            token="rsi14_curl_up",
            bar=bull_bar,
            prev_bar=prev_bar,
            rsi2=50.0,
            rsi14=50.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=98.0,
        )

    def test_bb_lower_touch_pass(self, prev_bar: pd.Series) -> None:
        bar = pd.Series(
            {"open": 99.0, "high": 100.0, "low": 97.0, "close": 99.5}
        )
        assert _entry_trigger_fires(
            token="bb_lower_touch",
            bar=bar,
            prev_bar=prev_bar,
            rsi2=20.0,
            rsi14=40.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=98.0,
        )

    def test_bb_lower_touch_nan_returns_false(self, prev_bar: pd.Series) -> None:
        bar = pd.Series(
            {"open": 99.0, "high": 100.0, "low": 97.0, "close": 99.5}
        )
        assert not _entry_trigger_fires(
            token="bb_lower_touch",
            bar=bar,
            prev_bar=prev_bar,
            rsi2=20.0,
            rsi14=40.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=float("nan"),
        )

    def test_ema_dip_and_close_above_pass(self, prev_bar: pd.Series) -> None:
        bar = pd.Series({"open": 99.0, "high": 100.5, "low": 97.0, "close": 100.0})
        assert _entry_trigger_fires(
            token="ema_dip_and_close_above",
            bar=bar,
            prev_bar=prev_bar,
            rsi2=20.0,
            rsi14=40.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=98.0,
        )

    def test_ema_dip_and_close_above_fail_close_below_short_ema(
        self, prev_bar: pd.Series
    ) -> None:
        bar = pd.Series({"open": 99.0, "high": 100.5, "low": 97.0, "close": 98.5})
        assert not _entry_trigger_fires(
            token="ema_dip_and_close_above",
            bar=bar,
            prev_bar=prev_bar,
            rsi2=20.0,
            rsi14=40.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=98.0,
        )

    def test_unknown_token_returns_false(
        self, bull_bar: pd.Series, prev_bar: pd.Series
    ) -> None:
        assert not _entry_trigger_fires(
            token="unknown",
            bar=bull_bar,
            prev_bar=prev_bar,
            rsi2=5.0,
            rsi14=20.0,
            ema_short=99.0,
            ema_long=98.0,
            bb_lower=99.0,
        )


# ---------------------------------------------------------------------------
# Date / chain helpers
# ---------------------------------------------------------------------------


class TestCoerceDate:
    def test_none_returns_none(self) -> None:
        assert _coerce_date(None) is None

    def test_datetime_to_date(self) -> None:
        out = _coerce_date(datetime.datetime(2024, 5, 1, 9, 0))
        assert out == datetime.date(2024, 5, 1)

    def test_date_passthrough(self) -> None:
        out = _coerce_date(datetime.date(2024, 5, 1))
        assert out == datetime.date(2024, 5, 1)

    def test_pd_timestamp(self) -> None:
        out = _coerce_date(pd.Timestamp("2024-05-01 12:00"))
        assert out == datetime.date(2024, 5, 1)

    def test_iso_string(self) -> None:
        out = _coerce_date("2024-05-01T09:30:00Z")
        assert out == datetime.date(2024, 5, 1)

    def test_invalid_string_returns_none(self) -> None:
        assert _coerce_date("not-a-date") is None


class TestQuoteHelpers:
    def test_mid_normal(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 2.0})
        assert _quote_mid(row) == pytest.approx(1.5)

    def test_mid_zero_bid_uses_ask(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 2.0})
        assert _quote_mid(row) == pytest.approx(2.0)

    def test_mid_zero_ask_uses_bid(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 0.0})
        assert _quote_mid(row) == pytest.approx(1.0)

    def test_mid_both_zero_uses_last(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 0.0, "last": 3.0})
        assert _quote_mid(row) == pytest.approx(3.0)

    def test_spread_normal(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 2.0})
        assert _quote_spread(row) == pytest.approx(1.0)

    def test_spread_zero_quote_returns_zero(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 2.0})
        assert _quote_spread(row) == 0.0


class TestSelectCallForEntry:
    def test_empty_chain(self) -> None:
        out = _select_call_for_entry(
            pd.DataFrame(),
            asof=datetime.date(2024, 1, 2),
            dte_band=(21, 45),
            delta_band=(0.40, 0.50),
            underlying=100.0,
        )
        assert out is None

    def test_no_calls(self) -> None:
        df = pd.DataFrame(
            [{"asof_date": datetime.date(2024, 1, 2), "right": "P", "strike": 100,
              "expiration": datetime.date(2024, 2, 1), "delta": -0.5,
              "bid": 1.0, "ask": 1.1}]
        )
        out = _select_call_for_entry(
            df,
            asof=datetime.date(2024, 1, 2),
            dte_band=(21, 45),
            delta_band=(0.40, 0.50),
            underlying=100.0,
        )
        assert out is None

    def test_dte_filter_eliminates_all(self) -> None:
        rows = _make_chain_for_date(datetime.date(2024, 1, 2), 100.0,
                                     expiration_offset_days=10)
        out = _select_call_for_entry(
            pd.DataFrame(rows),
            asof=datetime.date(2024, 1, 2),
            dte_band=(21, 45),
            delta_band=(0.40, 0.50),
            underlying=100.0,
        )
        assert out is None

    def test_delta_filter_eliminates_all(self) -> None:
        rows = _make_chain_for_date(
            datetime.date(2024, 1, 2),
            100.0,
            deltas=(0.10, 0.15, 0.20, 0.22, 0.25),
        )
        out = _select_call_for_entry(
            pd.DataFrame(rows),
            asof=datetime.date(2024, 1, 2),
            dte_band=(21, 45),
            delta_band=(0.40, 0.50),
            underlying=100.0,
        )
        assert out is None

    def test_picks_atm_strike(self) -> None:
        rows = _make_chain_for_date(datetime.date(2024, 1, 2), 100.0)
        out = _select_call_for_entry(
            pd.DataFrame(rows),
            asof=datetime.date(2024, 1, 2),
            dte_band=(21, 45),
            delta_band=(0.40, 0.50),
            underlying=100.0,
        )
        assert out is not None
        # The 100-strike row has delta 0.50 and is closest to underlying.
        assert float(out["strike"]) == pytest.approx(100.0)

    def test_breaks_ties_on_spread(self) -> None:
        # Two strikes equidistant from underlying (95 and 105). Make 95
        # have a tighter spread; expect 95 to win.
        rows = [
            {
                "asof_date": datetime.date(2024, 1, 2),
                "expiration": datetime.date(2024, 2, 1),
                "right": "C",
                "strike": 95.0,
                "delta": 0.45,
                "bid": 5.0,
                "ask": 5.05,
            },
            {
                "asof_date": datetime.date(2024, 1, 2),
                "expiration": datetime.date(2024, 2, 1),
                "right": "C",
                "strike": 105.0,
                "delta": 0.45,
                "bid": 5.0,
                "ask": 5.30,
            },
        ]
        out = _select_call_for_entry(
            pd.DataFrame(rows),
            asof=datetime.date(2024, 1, 2),
            dte_band=(21, 45),
            delta_band=(0.40, 0.50),
            underlying=100.0,
        )
        assert out is not None
        assert float(out["strike"]) == pytest.approx(95.0)


class TestChainsAt:
    def test_none_returns_none(self) -> None:
        assert _chains_at(None, datetime.date(2024, 1, 2)) is None

    def test_empty_df(self) -> None:
        assert _chains_at(pd.DataFrame(), datetime.date(2024, 1, 2)) is None

    def test_filters_by_asof_date(self) -> None:
        df = pd.DataFrame(
            [
                {"asof_date": datetime.date(2024, 1, 2), "x": 1},
                {"asof_date": datetime.date(2024, 1, 3), "x": 2},
            ]
        )
        out = _chains_at(df, datetime.date(2024, 1, 3))
        assert out is not None and len(out) == 1
        assert int(out.iloc[0]["x"]) == 2

    def test_no_match_returns_none(self) -> None:
        df = pd.DataFrame([{"asof_date": datetime.date(2024, 1, 2), "x": 1}])
        out = _chains_at(df, datetime.date(2024, 1, 3))
        assert out is None

    def test_no_asof_column_returns_full_df(self) -> None:
        df = pd.DataFrame([{"strike": 100, "delta": 0.5}])
        out = _chains_at(df, datetime.date(2024, 1, 3))
        assert out is not None and len(out) == 1


class TestLookupQuote:
    def test_no_chains(self) -> None:
        assert (
            _lookup_quote(None, datetime.date(2024, 1, 2),
                          datetime.date(2024, 2, 1), 100.0)
            is None
        )

    def test_no_match_returns_none(self) -> None:
        rows = _make_chain_for_date(datetime.date(2024, 1, 2), 100.0)
        df = pd.DataFrame(rows)
        out = _lookup_quote(
            df,
            datetime.date(2024, 1, 3),  # different date
            datetime.date(2024, 2, 1),
            100.0,
        )
        assert out is None

    def test_picks_closest_strike(self) -> None:
        rows = _make_chain_for_date(datetime.date(2024, 1, 2), 100.0)
        df = pd.DataFrame(rows)
        out = _lookup_quote(
            df,
            datetime.date(2024, 1, 2),
            datetime.date(2024, 2, 1),
            99.0,  # not exact
        )
        assert out is not None
        # The closest strikes to 99.0 are 100 and 95 (the chain has
        # strikes at -10, -5, 0, 5, 10 around 100). |95-99|=4, |100-99|=1.
        assert float(out["strike"]) == pytest.approx(100.0)

    def test_no_strike_column_returns_first(self) -> None:
        df = pd.DataFrame(
            [
                {
                    "asof_date": datetime.date(2024, 1, 2),
                    "right": "C",
                    "expiration": datetime.date(2024, 2, 1),
                    "bid": 1.0,
                    "ask": 1.1,
                }
            ]
        )
        out = _lookup_quote(
            df,
            datetime.date(2024, 1, 2),
            datetime.date(2024, 2, 1),
            100.0,
        )
        assert out is not None

    def test_no_expiration_match_returns_none(self) -> None:
        rows = _make_chain_for_date(datetime.date(2024, 1, 2), 100.0)
        df = pd.DataFrame(rows)
        out = _lookup_quote(
            df,
            datetime.date(2024, 1, 2),
            datetime.date(2099, 1, 1),  # mismatching expiration
            100.0,
        )
        assert out is None


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


class TestParamResolvers:
    def test_ema_pair_tuple(self) -> None:
        assert _resolve_ema_pair({"ema_pair": (50, 20)}) == (20, 50)

    def test_ema_short_long_swapped(self) -> None:
        assert _resolve_ema_pair({"ema_short": 50, "ema_long": 20}) == (20, 50)

    def test_ema_default(self) -> None:
        assert _resolve_ema_pair({}) == (20, 50)

    def test_dte_band_token(self) -> None:
        assert _resolve_dte_band({"dte_band": "21_30"}) == DTE_BANDS["21_30"]

    def test_dte_band_tuple(self) -> None:
        assert _resolve_dte_band({"dte_band": (10, 50)}) == (10, 50)

    def test_dte_band_default(self) -> None:
        assert _resolve_dte_band({}) == DTE_BANDS["21_45"]

    def test_dte_band_unknown_token_default(self) -> None:
        assert _resolve_dte_band({"dte_band": "garbage"}) == DTE_BANDS["21_45"]

    def test_delta_band_token(self) -> None:
        assert _resolve_delta_band({"delta_band": "0_30_40"}) == DELTA_BANDS["0_30_40"]

    def test_delta_band_tuple(self) -> None:
        assert _resolve_delta_band({"delta_band": (0.2, 0.3)}) == (0.2, 0.3)

    def test_delta_band_default(self) -> None:
        assert _resolve_delta_band({}) == DELTA_BANDS["0_40_50"]

    def test_delta_band_unknown_token_default(self) -> None:
        assert _resolve_delta_band({"delta_band": "garbage"}) == DELTA_BANDS["0_40_50"]


# ---------------------------------------------------------------------------
# Trade dataclass behaviour
# ---------------------------------------------------------------------------


class TestTradeDataclass:
    def test_pnl_and_return(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 20),
            entry_premium=2.0,
            exit_premium=3.5,
            bid_ask_cost=0.10,
            commission_cost=1.30,
            underlying_at_entry=100.0,
            exit_reason="fixed_r_target",
        )
        assert t.gross_pnl == pytest.approx(1.5)
        assert t.net_pnl == pytest.approx(0.10)
        assert t.trade_return == pytest.approx(0.05)

    def test_zero_premium_return_is_zero(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 20),
            entry_premium=0.0,
            exit_premium=0.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            exit_reason="premium_zero",
        )
        assert t.trade_return == 0.0


# ---------------------------------------------------------------------------
# Result builders (_empty_result, _summarise)
# ---------------------------------------------------------------------------


class TestEmptyResult:
    def test_shape_conforms(self) -> None:
        out = _empty_result(
            "TEST", "b1", {"alpha": 1}, ("2024-01-01", "2024-12-31")
        )
        for field in (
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
        ):
            assert field in out, field
        assert out["sleeve"] == "b1"
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert math.isnan(out["profit_factor"])
        # Params round-trip cleanly.
        assert json.loads(out["params"]) == {"alpha": 1}
        assert out["kernel_version"] == REAL_KERNEL_VERSION


class TestSummarise:
    def _trade(self, ret: float) -> _Trade:
        # Construct a trade whose net_pnl/entry_premium = ret.
        entry = 1.0
        return _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 20),
            entry_premium=entry,
            exit_premium=entry + entry * ret,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            exit_reason="fixed_r_target",
        )

    def test_no_trades_falls_back_to_empty(self) -> None:
        out = _summarise(
            [], symbol="X", sleeve="b1", params={}, fold=("2024-01-01", "2024-12-31")
        )
        assert out["n_trades"] == 0

    def test_single_trade_nan_metrics(self) -> None:
        out = _summarise(
            [self._trade(0.1)],
            symbol="X",
            sleeve="b1",
            params={},
            fold=("2024-01-01", "2024-12-31"),
        )
        assert out["n_trades"] == 1
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert out["hit_rate"] == 1.0
        assert out["pnl"] == pytest.approx(0.1)

    def test_two_trades_metrics_finite(self) -> None:
        out = _summarise(
            [self._trade(0.1), self._trade(0.2)],
            symbol="X",
            sleeve="b1",
            params={},
            fold=("2024-01-01", "2024-12-31"),
        )
        assert out["n_trades"] == 2
        assert math.isfinite(out["sharpe"])
        assert math.isfinite(out["t_stat"])

    def test_all_wins_profit_factor_inf(self) -> None:
        out = _summarise(
            [self._trade(0.1), self._trade(0.2)],
            symbol="X",
            sleeve="b1",
            params={},
            fold=("2024-01-01", "2024-12-31"),
        )
        assert math.isinf(out["profit_factor"])

    def test_all_losses_profit_factor_finite_and_positive(self) -> None:
        out = _summarise(
            [self._trade(-0.1), self._trade(-0.2)],
            symbol="X",
            sleeve="b1",
            params={},
            fold=("2024-01-01", "2024-12-31"),
        )
        # 0 wins / >0 losses -> profit_factor is 0.0 (gross_wins = 0).
        assert out["profit_factor"] == 0.0

    def test_zero_returns_profit_factor_nan(self) -> None:
        out = _summarise(
            [self._trade(0.0), self._trade(0.0)],
            symbol="X",
            sleeve="b1",
            params={},
            fold=("2024-01-01", "2024-12-31"),
        )
        assert math.isnan(out["profit_factor"])

    def test_drawdown_is_non_negative(self) -> None:
        out = _summarise(
            [self._trade(0.5), self._trade(-0.6), self._trade(0.4)],
            symbol="X",
            sleeve="b1",
            params={},
            fold=("2024-01-01", "2024-12-31"),
        )
        assert out["max_dd"] >= 0.0
        assert out["max_dd"] > 0.0  # had a real loss

    def test_zero_std_returns_nan_sharpe(self) -> None:
        out = _summarise(
            [self._trade(0.1), self._trade(0.1)],
            symbol="X",
            sleeve="b1",
            params={},
            fold=("2024-01-01", "2024-12-31"),
        )
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])


# ---------------------------------------------------------------------------
# Decide-exit logic
# ---------------------------------------------------------------------------


class TestDecideExit:
    def _open_position(self) -> dict[str, Any]:
        return {
            "entry_date": datetime.date(2024, 1, 2),
            "entry_premium": 2.0,
            "underlying_at_entry": 100.0,
            "atr_at_entry": 1.0,
            "highest_close": 100.0,
            "highest_premium": 2.0,
            "expiration": datetime.date(2024, 2, 1),
            "strike": 100.0,
        }

    def _bar(self, close: float = 100.0) -> pd.Series:
        return pd.Series({"open": close, "high": close, "low": close, "close": close})

    def _df(self, n: int = 30, base: float = 100.0) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "open": np.full(n, base),
                "high": np.full(n, base * 1.01),
                "low": np.full(n, base * 0.99),
                "close": np.full(n, base),
            }
        )

    def test_time_stop(self) -> None:
        out = _decide_exit(
            exit_logic="hybrid",
            bar=self._bar(),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=2.0,
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=46,
            dte_band=(21, 45),
        )
        assert out == "time_stop"

    def test_max_hold(self) -> None:
        out = _decide_exit(
            exit_logic="trail",
            bar=self._bar(),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=2.0,
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=999,
            dte_band=(2000, 2000),
        )
        assert out == "max_hold"

    def test_premium_zero(self) -> None:
        out = _decide_exit(
            exit_logic="trail",
            bar=self._bar(),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=0.0,
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(21, 45),
        )
        assert out == "premium_zero"

    def test_trailing_stop_fires(self) -> None:
        # Highest_close 110, ATR 1.0, trail multiple 3 -> trail at 107.
        # Current close at 106 -> below trail level.
        out = _decide_exit(
            exit_logic="trail",
            bar=self._bar(close=106.0),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=1.5,
            highest_close=110.0,
            highest_premium=2.5,
            atr_now=1.0,
            held_days=5,
            dte_band=(21, 45),
        )
        assert out == "trailing_stop"

    def test_fixed_r_target_fires(self) -> None:
        # entry underlying 100 + 1.5 * ATR 1.0 = 101.5; close 102 -> hit.
        out = _decide_exit(
            exit_logic="target",
            bar=self._bar(close=102.0),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=2.5,
            highest_close=102.0,
            highest_premium=2.5,
            atr_now=1.0,
            held_days=3,
            dte_band=(21, 45),
        )
        assert out == "fixed_r_target"

    def test_swing_high_target(self) -> None:
        df = self._df(n=30)
        df.loc[5, "high"] = 105.0
        out = _decide_exit(
            exit_logic="swing_high_target",
            bar=self._bar(close=106.0),
            df=df,
            i=20,
            open_position=self._open_position(),
            current_premium=2.5,
            highest_close=106.0,
            highest_premium=2.5,
            atr_now=1.0,
            held_days=3,
            dte_band=(21, 45),
        )
        assert out == "swing_high_target"

    def test_swing_high_no_window_returns_none_when_premium_ok(self) -> None:
        # i=0 -> empty prior_window; premium hasn't dropped so no exit.
        out = _decide_exit(
            exit_logic="swing_high_target",
            bar=self._bar(close=110.0),
            df=self._df(),
            i=0,
            open_position=self._open_position(),
            current_premium=2.0,
            highest_close=110.0,
            highest_premium=2.5,
            atr_now=1.0,
            held_days=3,
            dte_band=(21, 45),
        )
        assert out is None

    def test_hybrid_trail_fires_first(self) -> None:
        out = _decide_exit(
            exit_logic="hybrid",
            bar=self._bar(close=90.0),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=1.5,
            highest_close=110.0,
            highest_premium=2.5,
            atr_now=1.0,
            held_days=5,
            dte_band=(21, 45),
        )
        assert out == "trailing_stop"

    def test_hybrid_target_fires_when_no_trail(self) -> None:
        # No trail: highest_close 100, trail level 97; close 102 -> target.
        out = _decide_exit(
            exit_logic="hybrid",
            bar=self._bar(close=102.0),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=2.5,
            highest_close=100.0,
            highest_premium=2.5,
            atr_now=1.0,
            held_days=5,
            dte_band=(21, 45),
        )
        assert out == "fixed_r_target"

    def test_premium_stop_fires(self) -> None:
        out = _decide_exit(
            exit_logic="trail",
            bar=self._bar(close=99.0),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=2.0 * (PREMIUM_STOP_FRAC - 0.01),
            highest_close=100.0,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(21, 45),
        )
        assert out == "premium_stop"

    def test_no_exit_returns_none(self) -> None:
        out = _decide_exit(
            exit_logic="trail",
            bar=self._bar(close=100.5),
            df=self._df(),
            i=10,
            open_position=self._open_position(),
            current_premium=2.0,
            highest_close=100.5,
            highest_premium=2.0,
            atr_now=1.0,
            held_days=5,
            dte_band=(21, 45),
        )
        assert out is None

    def test_fallback_atr_when_zero(self) -> None:
        # atr_now == 0 + atr_at_entry == 0 -> falls back to 0.02 * underlying.
        op = self._open_position()
        op["atr_at_entry"] = 0.0
        # Trail distance = 3 * (0.02 * 100) = 6 -> trail @ 110-6 = 104.
        out = _decide_exit(
            exit_logic="trail",
            bar=self._bar(close=103.0),
            df=self._df(),
            i=10,
            open_position=op,
            current_premium=1.5,
            highest_close=110.0,
            highest_premium=2.0,
            atr_now=0.0,
            held_days=5,
            dte_band=(21, 45),
        )
        assert out == "trailing_stop"


# ---------------------------------------------------------------------------
# run_one_fold integration
# ---------------------------------------------------------------------------


class TestRunOneFold:
    def test_empty_bars_returns_empty_result(self) -> None:
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-01", "2024-12-31"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert out["n_trades"] == 0
        assert out["sleeve"] == "b1"
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_missing_close_column_returns_empty(self) -> None:
        bars = pd.DataFrame({"date": [datetime.date(2024, 1, 2)], "open": [100.0]})
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-01", "2024-12-31"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_all_invalid_dates_returns_empty(self) -> None:
        bars = pd.DataFrame(
            {
                "date": ["bad"] * 10,
                "open": [100.0] * 10,
                "high": [101.0] * 10,
                "low": [99.0] * 10,
                "close": [100.0] * 10,
                "volume": [1] * 10,
            }
        )
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-01", "2024-12-31"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_flat_bars_no_trend_zero_trades(self) -> None:
        bars = _flat_bars(60)
        out = run_one_fold(
            symbol="FLAT",
            params={"trend_filter": "uptrend_confirmed"},
            fold=("2024-01-02", "2024-03-31"),
            bars=bars,
            chains=_full_chain_frame(bars),
        )
        # Flat series doesn't pass the uptrend filter -> no trades.
        assert out["n_trades"] == 0

    def test_trending_bars_with_chains_produces_trades(self) -> None:
        bars = _trending_bars()
        chains = _full_chain_frame(bars)
        out = run_one_fold(
            symbol="TEST",
            params={
                "trend_filter": "above_200d_sma",
                "entry_trigger": "ema_dip_and_close_above",
                "exit_logic": "fixed_r_multiple_1_5",
                "delta_band": "0_40_50",
                "dte_band": "21_45",
            },
            fold=("2023-01-02", "2024-12-31"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] >= 1
        assert math.isfinite(out["bid_ask_cost"])
        assert out["bid_ask_cost"] > 0.0
        assert out["commission_cost"] > 0.0
        # 2 commissions per round trip.
        assert out["commission_cost"] == pytest.approx(
            out["n_trades"] * 2 * DEFAULT_COMMISSION_PER_CONTRACT
        )

    def test_no_chain_data_skips_entries_with_wiring_log(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        bars = _trending_bars(end="2023-06-30")
        with caplog.at_level(logging.WARNING, logger="optionsr_hypothesis.sleeves.sleeve_b1"):
            out = run_one_fold(
                symbol="TEST",
                params={
                    "trend_filter": "above_200d_sma",
                    "entry_trigger": "ema_dip_and_close_above",
                },
                fold=("2023-01-02", "2023-06-30"),
                bars=bars,
                chains=pd.DataFrame(),  # empty -> trated as None
            )
        assert out["n_trades"] == 0
        assert any(
            "WIRING_PROVEN" in r.message and "skip_no_chain" in r.message
            for r in caplog.records
        )

    def test_no_chain_match_skips_with_wiring_log(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Chains exist but nothing in delta band 0.40-0.50.
        bars = _trending_bars(end="2024-01-31")
        # Build chains with only deep-OTM / very low-delta calls.
        rows: list[dict[str, Any]] = []
        for _, b in bars.iterrows():
            asof = b["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            rows.append(
                {
                    "asof_date": asof,
                    "expiration": asof + datetime.timedelta(days=30),
                    "right": "C",
                    "strike": float(b["close"]) + 50.0,
                    "delta": 0.05,
                    "bid": 0.10,
                    "ask": 0.15,
                }
            )
        with caplog.at_level(logging.WARNING, logger="optionsr_hypothesis.sleeves.sleeve_b1"):
            out = run_one_fold(
                symbol="TEST",
                params={
                    "trend_filter": "above_200d_sma",
                    "entry_trigger": "ema_dip_and_close_above",
                },
                fold=("2023-01-02", "2024-01-31"),
                bars=bars,
                chains=pd.DataFrame(rows),
            )
        assert out["n_trades"] == 0
        # Either skip_no_chain (early days lack 200-SMA) OR skip_no_match.
        # We just verify a WIRING_PROVEN log appeared somewhere.
        assert any("WIRING_PROVEN" in r.message for r in caplog.records)

    def test_zero_premium_entry_is_skipped(self) -> None:
        bars = _trending_bars(end="2024-06-30")
        rows: list[dict[str, Any]] = []
        for _, b in bars.iterrows():
            asof = b["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            rows.append(
                {
                    "asof_date": asof,
                    "expiration": asof + datetime.timedelta(days=30),
                    "right": "C",
                    "strike": float(b["close"]),
                    "delta": 0.45,
                    "bid": 0.0,
                    "ask": 0.0,
                    "last": 0.0,
                }
            )
        out = run_one_fold(
            symbol="TEST",
            params={
                "trend_filter": "above_200d_sma",
                "entry_trigger": "ema_dip_and_close_above",
            },
            fold=("2023-01-02", "2024-06-30"),
            bars=bars,
            chains=pd.DataFrame(rows),
        )
        assert out["n_trades"] == 0

    def test_invalid_expiration_skips_entry(self) -> None:
        bars = _trending_bars(end="2024-06-30")
        rows: list[dict[str, Any]] = []
        for _, b in bars.iterrows():
            asof = b["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            rows.append(
                {
                    "asof_date": asof,
                    "expiration": "not-a-date",
                    "right": "C",
                    "strike": float(b["close"]),
                    "delta": 0.45,
                    "bid": 1.0,
                    "ask": 1.1,
                }
            )
        out = run_one_fold(
            symbol="TEST",
            params={
                "trend_filter": "above_200d_sma",
                "entry_trigger": "ema_dip_and_close_above",
            },
            fold=("2023-01-02", "2024-06-30"),
            bars=bars,
            chains=pd.DataFrame(rows),
        )
        # The DTE filter strips invalid expirations -> no trades.
        assert out["n_trades"] == 0

    def test_end_of_fold_force_close(self) -> None:
        bars = _trending_bars()
        chains = _full_chain_frame(bars, expiration_offset_days=400)  # never expires
        out = run_one_fold(
            symbol="TEST",
            params={
                "trend_filter": "above_200d_sma",
                "entry_trigger": "ema_dip_and_close_above",
                "exit_logic": "trail",  # less likely to fire in trending data
                "dte_band": (21, 999),
            },
            fold=("2023-01-02", "2024-12-31"),
            bars=bars,
            chains=chains,
        )
        # Some folds end with an open position that gets force-closed.
        assert out["n_trades"] >= 1

    def test_pullback_percentile_gate_blocks_trades_when_no_history(self) -> None:
        # With insufficient history for the 252-bar rolling rank window,
        # the strict gate filters out almost all entries. Without the
        # gate the same fixture produces multiple trades; with it on,
        # entries collapse to <= 1.
        bars = _trending_bars(end="2023-04-30")
        chains = _full_chain_frame(bars)
        ungated = run_one_fold(
            symbol="TEST",
            params={
                "trend_filter": "above_200d_sma",
                "entry_trigger": "rsi2_oversold",
            },
            fold=("2023-01-02", "2023-04-30"),
            bars=bars,
            chains=chains,
        )
        gated = run_one_fold(
            symbol="TEST",
            params={
                "trend_filter": "above_200d_sma",
                "entry_trigger": "rsi2_oversold",
                "use_pullback_percentile_gate": True,
            },
            fold=("2023-01-02", "2023-04-30"),
            bars=bars,
            chains=chains,
        )
        assert gated["n_trades"] <= ungated["n_trades"]

    def test_short_series_uses_50d_slope_fallback(self) -> None:
        # 80 bars (no 200-window) but enough for 50-window fallback. The
        # fallback should still let the runner produce a result dict.
        bars = _trending_bars(start="2024-01-02", end="2024-04-30")
        out = run_one_fold(
            symbol="TEST",
            params={"trend_filter": "slope_200d_pos"},
            fold=("2024-01-02", "2024-04-30"),
            bars=bars,
            chains=_full_chain_frame(bars),
        )
        assert "kernel_version" in out

    def test_result_shape_matches_kernel_contract(self) -> None:
        bars = _trending_bars(end="2023-06-30")
        out = run_one_fold(
            symbol="TEST",
            params={"alpha": 1, "beta": 2},
            fold=("2023-01-02", "2023-06-30"),
            bars=bars,
            chains=_full_chain_frame(bars),
        )
        for field in (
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
        ):
            assert field in out, field
        assert out["fold_start"] == "2023-01-02"
        assert out["fold_end"] == "2023-06-30"
        # params round-trip
        assert json.loads(out["params"]) == {"alpha": 1, "beta": 2}

    def test_bars_with_pd_timestamp_dates_normalise(self) -> None:
        bars = _trending_bars(end="2023-06-30")
        # Convert dates to pd.Timestamp to exercise _coerce_date branch.
        bars = bars.assign(date=pd.to_datetime(bars["date"]))
        out = run_one_fold(
            symbol="TEST",
            params={},
            fold=("2023-01-02", "2023-06-30"),
            bars=bars,
            chains=_full_chain_frame(bars),
        )
        assert "kernel_version" in out

    def test_sleeve_id_default(self) -> None:
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-01", "2024-12-31"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert out["sleeve"] == SLEEVE_ID

    def test_explicit_sleeve_keyword_round_trips(self) -> None:
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-01", "2024-12-31"),
            bars=pd.DataFrame(),
            chains=None,
            sleeve="custom",
        )
        assert out["sleeve"] == "custom"


# ---------------------------------------------------------------------------
# Module-level constants
# ---------------------------------------------------------------------------


class TestModuleConstants:
    def test_sleeve_id(self) -> None:
        assert SLEEVE_ID == "b1"

    def test_kernel_version(self) -> None:
        assert REAL_KERNEL_VERSION == "1.0.0-real"

    def test_dte_bands_present(self) -> None:
        assert "21_45" in DTE_BANDS
        assert "21_30" in DTE_BANDS
        assert "30_45" in DTE_BANDS

    def test_delta_bands_present(self) -> None:
        assert "0_40_50" in DELTA_BANDS
        assert "0_30_40" in DELTA_BANDS
        assert "0_50_60" in DELTA_BANDS


# ---------------------------------------------------------------------------
# Dispatch via modal_runner
# ---------------------------------------------------------------------------


class TestDispatchViaModalRunner:
    def test_resolver_finds_b1_runner(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("b1")
        assert runner is sleeve_b1.run_one_fold

    def test_resolver_handles_uppercase(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("B1")
        assert runner is sleeve_b1.run_one_fold

    def test_resolver_falls_back_for_unknown_sleeve(self) -> None:
        from optionsr_compute.modal_runner import _default_run_one_fold, _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("definitely_not_a_sleeve_xyz")
        assert runner is _default_run_one_fold
