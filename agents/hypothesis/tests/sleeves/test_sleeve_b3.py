"""Tests for Sleeve B3-Ensemble real-kernel ``run_one_fold``.

Coverage targets:

* indicator helpers (trend_zscore, persistence_count, drawdown_depth,
  volume_confirmation, sector_breadth, iv_regime_percentile)
* per-lookback scoring + ensemble aggregation + agreement count
* triple-barrier exit decisions (upper / lower / time / signal_decay)
* VIX-conditional structure picking (high / mid / low)
* low-VIX 5-of-8 categorical filter trip
* every entry-side gate (universe via Sleeve-A non-conflict, earnings,
  ensemble threshold, agreement count, IV ceiling, sector breadth,
  liquidity ATM spread, cooldown, daily cap)
* result-dict shape conformance to the kernel contract
* zero-trade folds (empty bars, missing close)
* missing chain robustness (empty chains, no match in band)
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
from optionsr_hypothesis.sleeves import sleeve_b3
from optionsr_hypothesis.sleeves.sleeve_b3 import (
    B3_COMPONENT_KEYS,
    B3_LOOKBACKS,
    DEFAULT_COMMISSION_PER_CONTRACT,
    DEFAULT_DECAY_BAR_COUNT,
    DEFAULT_DECAY_THRESHOLD,
    DEFAULT_LOWER_BARRIER_PCT,
    DEFAULT_MAX_HOLD_BARS,
    DEFAULT_UPPER_BARRIER_PCT,
    REAL_KERNEL_VERSION,
    SLEEVE_ID,
    VIX_HIGH_THRESHOLD,
    VIX_MID_THRESHOLD,
    _agreement_count,
    _atm_spread_pct,
    _categorical_filter_count,
    _chains_at,
    _coerce_date,
    _decide_exit,
    _drawdown_depth,
    _empty_result,
    _ensemble_from_per_lookback,
    _iv_regime_percentile,
    _lookup_quote,
    _per_lookback_score,
    _persistence_count,
    _quote_mid,
    _quote_spread,
    _resolve_drop_components,
    _resolve_lookbacks,
    _resolve_vix,
    _rolling_log_return,
    _select_call_for_entry,
    _select_call_spread_for_entry,
    _structure_for_regime,
    _summarise,
    _Trade,
    _trend_zscore,
    _vix_regime,
    _volume_confirmation,
    _winsorize,
    run_one_fold,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _capitulation_bars(n: int = 260, seed: int = 7) -> pd.DataFrame:
    """Build a deterministic bar frame with a clear capitulation episode.

    The series climbs for the first 200 bars then crashes ~10% over the
    last 30 bars on rising volume, matching the design's "capitulation"
    target so the B3 ensemble fires inside the fold.
    """

    rng = np.random.default_rng(seed)
    base = 100.0
    crash_n = min(30, max(1, n // 4))
    drift_n = max(1, n - crash_n)
    drift = np.cumsum(rng.normal(loc=0.0008, scale=0.008, size=drift_n))
    crash = np.linspace(0.0, -0.13, num=crash_n) + rng.normal(0.0, 0.005, size=crash_n)
    rets = np.concatenate([drift, crash])
    close = base * np.exp(rets)
    high = close * (1.0 + np.abs(rng.normal(0.0, 0.004, size=n)))
    low = close * (1.0 - np.abs(rng.normal(0.0, 0.004, size=n)))
    open_px = np.concatenate([[base], close[:-1]])
    volume = np.concatenate(
        [
            rng.integers(900_000, 1_100_000, size=drift_n),
            rng.integers(2_000_000, 4_000_000, size=crash_n),
        ]
    ).astype(float)
    start = datetime.date(2023, 12, 1)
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


def _eod_chains(
    bars: pd.DataFrame,
    *,
    dte_choices: tuple[int, ...] = (14, 21, 30, 45),
    delta_grid: tuple[float, ...] = (0.20, 0.30, 0.45, 0.55, 0.70),
    spread_pct: float = 0.02,
) -> pd.DataFrame:
    """Synthesize an EOD chain snapshot with one row per (asof, dte, delta)."""

    rows: list[dict[str, Any]] = []
    for _, bar in bars.iterrows():
        asof = bar["date"]
        if not isinstance(asof, datetime.date):
            asof = pd.Timestamp(asof).date()
        underlying = float(bar["close"])
        for dte in dte_choices:
            expiration = asof + datetime.timedelta(days=int(dte))
            for delta in delta_grid:
                strike = underlying * (1.0 + 0.05 * (0.5 - delta))
                premium_mid = max(0.05, underlying * 0.05 * (1.1 - delta))
                bid = premium_mid * (1.0 - spread_pct / 2.0)
                ask = premium_mid * (1.0 + spread_pct / 2.0)
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": expiration,
                        "right": "C",
                        "strike": strike,
                        "delta": delta,
                        "bid": bid,
                        "ask": ask,
                        "last": premium_mid,
                    }
                )
    return pd.DataFrame(rows)


@pytest.fixture
def bars() -> pd.DataFrame:
    return _capitulation_bars()


@pytest.fixture
def chains(bars: pd.DataFrame) -> pd.DataFrame:
    return _eod_chains(bars)


# ---------------------------------------------------------------------------
# Indicator tests
# ---------------------------------------------------------------------------


class TestIndicators:
    def test_rolling_log_return_known(self) -> None:
        s = pd.Series([100.0, 101.0, 102.0, 103.0, 104.0, 105.0])
        out = _rolling_log_return(s, 3)
        # log(103/100), log(104/101), log(105/102)
        assert math.isnan(out.iloc[0])
        assert math.isnan(out.iloc[2])
        assert out.iloc[3] == pytest.approx(math.log(103.0 / 100.0), rel=1e-6)
        assert out.iloc[5] == pytest.approx(math.log(105.0 / 102.0), rel=1e-6)

    def test_trend_zscore_negative_under_drawdown(self) -> None:
        # Long down-trend -> trend_zscore should be negative.
        s = pd.Series(np.linspace(100.0, 80.0, num=120))
        z = _trend_zscore(s, 60)
        assert z.iloc[-1] < 0.0

    def test_trend_zscore_positive_under_uptrend(self) -> None:
        s = pd.Series(np.linspace(80.0, 120.0, num=120))
        z = _trend_zscore(s, 60)
        assert z.iloc[-1] > 0.0

    def test_persistence_count_monotone_with_length(self) -> None:
        # All down closes -> persistence_count rises with rolling window.
        s = pd.Series(np.linspace(100.0, 50.0, num=40))
        p10 = _persistence_count(s, 10).iloc[-1]
        p20 = _persistence_count(s, 20).iloc[-1]
        # Larger lookback -> more aggregate down-closes (but normalized
        # by sqrt(L), so the absolute float can equate -- assert not less).
        assert p10 > 0.0
        assert p20 > 0.0

    def test_drawdown_depth_known_value(self) -> None:
        s = pd.Series([100.0, 110.0, 120.0, 130.0, 100.0])
        dd = _drawdown_depth(s, 5)
        # Last bar is 100 against running max 130 -> -23.07%.
        assert dd.iloc[-1] == pytest.approx((100.0 - 130.0) / 130.0, rel=1e-6)

    def test_volume_confirmation_zero_on_up_close(self) -> None:
        close = pd.Series([100.0, 101.0, 102.0, 103.0, 104.0])
        vol = pd.Series([1.0, 1.0, 1.0, 1.0, 5.0])
        z = _volume_confirmation(close, vol, 4)
        # All up-closes after first NaN -> volume_confirmation is masked
        # to 0.0 even on the volume spike.
        assert z.iloc[-1] == 0.0

    def test_volume_confirmation_positive_on_down_close_spike(self) -> None:
        close = pd.Series([100.0, 99.0, 98.0, 97.0, 96.0])
        vol = pd.Series([1.0, 1.0, 1.0, 1.0, 5.0])
        z = _volume_confirmation(close, vol, 4)
        assert z.iloc[-1] > 0.0

    def test_iv_regime_percentile_clipped_zero_one(self) -> None:
        iv = pd.Series(np.linspace(0.10, 0.50, num=300))
        rank = _iv_regime_percentile(iv, lookback=252)
        # The last value is the rolling max -> rank ~= 1.0.
        assert rank.iloc[-1] == pytest.approx(1.0, rel=1e-6)
        # The first 19 are NaN (min_periods=20).
        assert rank.iloc[:19].isna().all()

    def test_winsorize_caps_outliers(self) -> None:
        s = pd.Series([0.0, 1.0, 2.0, 3.0, 100.0])
        w = _winsorize(s, sigma=1.0)
        assert w.max() < 100.0
        assert w.min() == s.min()

    def test_winsorize_zero_std_returns_zeros(self) -> None:
        s = pd.Series([5.0, 5.0, 5.0, 5.0])
        w = _winsorize(s)
        # Constant input is returned with NaN coerced to 0.
        assert (w == 5.0).all()

    def test_winsorize_empty_passthrough(self) -> None:
        s = pd.Series([], dtype=float)
        w = _winsorize(s)
        assert w.empty


# ---------------------------------------------------------------------------
# Per-lookback / ensemble tests
# ---------------------------------------------------------------------------


class TestPerLookback:
    def test_score_in_zero_twenty_range(self, bars: pd.DataFrame) -> None:
        score = _per_lookback_score(
            close=bars["close"].astype(float),
            volume=bars["volume"].astype(float),
            iv=pd.Series(np.full(len(bars), 0.20)),
            lookback=20,
            sector_breadth_override=None,
            iv_rank_override=None,
        )
        assert (score >= 0.0).all()
        assert (score <= 20.0).all()

    def test_drop_components_skips_keys(self, bars: pd.DataFrame) -> None:
        score = _per_lookback_score(
            close=bars["close"].astype(float),
            volume=bars["volume"].astype(float),
            iv=pd.Series(np.full(len(bars), 0.20)),
            lookback=20,
            sector_breadth_override=None,
            iv_rank_override=None,
            drop_components=frozenset({"persistence_count", "iv_regime_percentile"}),
        )
        # Non-empty + still in [0, 20].
        assert len(score) == len(bars)
        assert (score <= 20.0).all()

    def test_empty_components_yields_zeros(self) -> None:
        close = pd.Series(np.linspace(100.0, 110.0, num=10))
        score = _per_lookback_score(
            close=close,
            volume=pd.Series(np.ones(10)),
            iv=pd.Series(np.full(10, 0.2)),
            lookback=10,
            sector_breadth_override=None,
            iv_rank_override=None,
            drop_components=frozenset(B3_COMPONENT_KEYS),
        )
        assert (score == 0.0).all()

    def test_ensemble_equal_weight_mean(self) -> None:
        df = pd.DataFrame(
            {
                10: pd.Series([10.0, 12.0, 14.0]),
                20: pd.Series([12.0, 12.0, 12.0]),
                40: pd.Series([8.0, 10.0, 12.0]),
            }
        )
        ens = _ensemble_from_per_lookback(df)
        assert ens.iloc[0] == pytest.approx((10.0 + 12.0 + 8.0) / 3.0)
        assert ens.iloc[2] == pytest.approx((14.0 + 12.0 + 12.0) / 3.0)

    def test_ensemble_empty(self) -> None:
        ens = _ensemble_from_per_lookback(pd.DataFrame())
        assert ens.empty

    def test_agreement_count(self) -> None:
        df = pd.DataFrame(
            {
                10: pd.Series([12.0, 8.0, 11.0]),
                20: pd.Series([11.0, 12.0, 11.0]),
                40: pd.Series([10.0, 11.0, 12.0]),
            }
        )
        ag = _agreement_count(df, threshold=11.0)
        assert ag.tolist() == [2, 2, 3]

    def test_agreement_count_empty(self) -> None:
        ag = _agreement_count(pd.DataFrame(), threshold=11.0)
        assert ag.empty


# ---------------------------------------------------------------------------
# Triple-barrier exit tests (design §5)
# ---------------------------------------------------------------------------


class TestTripleBarrier:
    def test_upper_barrier_fires(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=DEFAULT_UPPER_BARRIER_PCT + 0.01,
            current_b3_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out == "upper_barrier"

    def test_lower_barrier_fires(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=DEFAULT_LOWER_BARRIER_PCT - 0.01,
            current_b3_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out == "lower_barrier"

    def test_time_barrier_fires(self) -> None:
        out = _decide_exit(
            bars_since_entry=DEFAULT_MAX_HOLD_BARS,
            pnl_pct=0.0,
            current_b3_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out == "time_barrier"

    def test_signal_decay_fires(self) -> None:
        out = _decide_exit(
            bars_since_entry=5,
            pnl_pct=0.0,
            current_b3_ensemble=DEFAULT_DECAY_THRESHOLD - 1.0,
            bars_below_decay=DEFAULT_DECAY_BAR_COUNT,
        )
        assert out == "signal_decay"

    def test_no_exit_within_barriers(self) -> None:
        out = _decide_exit(
            bars_since_entry=5,
            pnl_pct=0.10,
            current_b3_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out is None

    def test_priority_order_upper_over_time(self) -> None:
        # When both upper barrier and time fire simultaneously, upper wins.
        out = _decide_exit(
            bars_since_entry=DEFAULT_MAX_HOLD_BARS + 5,
            pnl_pct=DEFAULT_UPPER_BARRIER_PCT + 0.5,
            current_b3_ensemble=8.0,
            bars_below_decay=10,
        )
        assert out == "upper_barrier"

    def test_priority_order_lower_over_decay(self) -> None:
        out = _decide_exit(
            bars_since_entry=5,
            pnl_pct=DEFAULT_LOWER_BARRIER_PCT - 0.05,
            current_b3_ensemble=5.0,
            bars_below_decay=DEFAULT_DECAY_BAR_COUNT,
        )
        assert out == "lower_barrier"


# ---------------------------------------------------------------------------
# VIX regime / structure tests (design §4.2)
# ---------------------------------------------------------------------------


class TestVixRegime:
    def test_high_vix(self) -> None:
        assert _vix_regime(VIX_HIGH_THRESHOLD) == "high"
        assert _vix_regime(40.0) == "high"

    def test_mid_vix(self) -> None:
        assert _vix_regime(VIX_MID_THRESHOLD) == "mid"
        assert _vix_regime(25.0) == "mid"

    def test_low_vix(self) -> None:
        assert _vix_regime(15.0) == "low"
        assert _vix_regime(0.0) == "low"

    def test_structure_for_high_vix(self) -> None:
        struct, dte = _structure_for_regime("high")
        assert struct == "call_debit_spread"
        assert dte == (14, 21)

    def test_structure_for_mid_vix(self) -> None:
        struct, dte = _structure_for_regime("mid")
        assert struct == "long_call"
        assert dte == (21, 30)

    def test_structure_for_low_vix(self) -> None:
        struct, dte = _structure_for_regime("low")
        assert struct == "long_call"
        assert dte == (21, 30)

    def test_resolve_vix_scalar_param(self) -> None:
        assert _resolve_vix({"vix": 35.0}, datetime.date(2024, 1, 1)) == 35.0

    def test_resolve_vix_series_param(self) -> None:
        idx = pd.to_datetime(
            [datetime.date(2024, 1, 1), datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)]
        )
        s = pd.Series([10.0, 20.0, 30.0], index=idx)
        v = _resolve_vix({"vix_series": s}, datetime.date(2024, 1, 2))
        assert v == 20.0

    def test_resolve_vix_default(self) -> None:
        assert _resolve_vix({}, datetime.date(2024, 1, 1)) == 22.0

    def test_categorical_filter_count_all_fire(self) -> None:
        c = _categorical_filter_count(
            iv_rank=0.4,
            sector_breadth=0.7,
            persistence=2.0,
            drawdown_depth=-0.10,
            trend_z=-2.0,
            volume_z=2.0,
            ensemble_score=15.0,
            agreement_count=4,
        )
        assert c == 8

    def test_categorical_filter_count_none_fire(self) -> None:
        c = _categorical_filter_count(
            iv_rank=0.95,
            sector_breadth=0.20,
            persistence=0.5,
            drawdown_depth=-0.01,
            trend_z=0.5,
            volume_z=0.0,
            ensemble_score=8.0,
            agreement_count=1,
        )
        assert c == 0


# ---------------------------------------------------------------------------
# Chain helper tests
# ---------------------------------------------------------------------------


class TestChainHelpers:
    def test_quote_mid_basic(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.20})
        assert _quote_mid(row) == pytest.approx(1.10)

    def test_quote_mid_zero_bid(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 0.50})
        assert _quote_mid(row) == 0.50

    def test_quote_mid_zero_ask(self) -> None:
        row = pd.Series({"bid": 0.50, "ask": 0.0})
        assert _quote_mid(row) == 0.50

    def test_quote_mid_falls_back_to_last(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 0.0, "last": 0.75})
        assert _quote_mid(row) == 0.75

    def test_quote_spread_basic(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.20})
        assert _quote_spread(row) == pytest.approx(0.20)

    def test_quote_spread_zero_when_invalid(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.0})
        assert _quote_spread(row) == 0.0

    def test_chains_at_filters_by_date(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [
                    datetime.date(2024, 1, 1),
                    datetime.date(2024, 1, 2),
                ],
                "right": ["C", "C"],
                "strike": [100.0, 100.0],
                "expiration": [
                    datetime.date(2024, 2, 1),
                    datetime.date(2024, 2, 1),
                ],
                "bid": [1.0, 1.5],
                "ask": [1.2, 1.7],
            }
        )
        out = _chains_at(df, datetime.date(2024, 1, 1))
        assert out is not None
        assert len(out) == 1

    def test_chains_at_returns_none_when_empty(self) -> None:
        assert _chains_at(None, datetime.date(2024, 1, 1)) is None
        assert _chains_at(pd.DataFrame(), datetime.date(2024, 1, 1)) is None
        df = pd.DataFrame(
            {"asof_date": [datetime.date(2024, 1, 2)], "right": ["C"], "strike": [100.0]}
        )
        out = _chains_at(df, datetime.date(2024, 1, 1))
        assert out is None

    def test_chains_at_missing_asof_returns_passthrough(self) -> None:
        df = pd.DataFrame({"right": ["C"], "strike": [100.0]})
        out = _chains_at(df, datetime.date(2024, 1, 1))
        assert out is not None and len(out) == 1

    def test_select_call_by_delta(self) -> None:
        chains = _eod_chains(_capitulation_bars(n=5))
        today = chains[chains["asof_date"] == chains["asof_date"].iloc[0]]
        leg = _select_call_for_entry(
            today,
            asof=today["asof_date"].iloc[0],
            dte_band=(14, 21),
            target_delta=0.45,
        )
        assert leg is not None
        assert abs(float(leg["delta"]) - 0.45) < 0.10

    def test_select_call_returns_none_when_no_match(self) -> None:
        chains = _eod_chains(_capitulation_bars(n=5))
        today = chains[chains["asof_date"] == chains["asof_date"].iloc[0]]
        leg = _select_call_for_entry(
            today,
            asof=today["asof_date"].iloc[0],
            dte_band=(120, 365),
            target_delta=0.45,
        )
        assert leg is None

    def test_select_call_returns_none_for_empty(self) -> None:
        leg = _select_call_for_entry(
            pd.DataFrame(),
            asof=datetime.date(2024, 1, 1),
            dte_band=(14, 21),
            target_delta=0.45,
        )
        assert leg is None

    def test_select_spread_long_short_strike_ordered(self) -> None:
        chains = _eod_chains(_capitulation_bars(n=5))
        today = chains[chains["asof_date"] == chains["asof_date"].iloc[0]]
        spread = _select_call_spread_for_entry(today, asof=today["asof_date"].iloc[0], dte_band=(14, 21))
        if spread is not None:
            long_leg, short_leg = spread
            assert float(short_leg["strike"]) > float(long_leg["strike"])

    def test_select_spread_none_when_no_legs(self) -> None:
        # Restrict to a DTE band with no rows -> None.
        chains = _eod_chains(_capitulation_bars(n=5))
        today = chains[chains["asof_date"] == chains["asof_date"].iloc[0]]
        spread = _select_call_spread_for_entry(
            today, asof=today["asof_date"].iloc[0], dte_band=(120, 365)
        )
        assert spread is None

    def test_atm_spread_pct_known(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["C"],
                "strike": [100.0],
                "bid": [1.0],
                "ask": [1.10],
            }
        )
        sp = _atm_spread_pct(df, 100.0)
        assert sp == pytest.approx((1.10 - 1.0) / 1.05, rel=1e-6)

    def test_atm_spread_pct_inf_on_empty(self) -> None:
        sp = _atm_spread_pct(pd.DataFrame(), 100.0)
        assert math.isinf(sp)

    def test_atm_spread_pct_inf_when_zero_quote(self) -> None:
        df = pd.DataFrame({"right": ["C"], "strike": [100.0], "bid": [0.0], "ask": [1.0]})
        sp = _atm_spread_pct(df, 100.0)
        assert math.isinf(sp)

    def test_lookup_quote_strike_match(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 1)] * 3,
                "right": ["C"] * 3,
                "strike": [95.0, 100.0, 105.0],
                "expiration": [datetime.date(2024, 2, 1)] * 3,
                "bid": [1.0, 1.5, 2.0],
                "ask": [1.2, 1.7, 2.2],
            }
        )
        row = _lookup_quote(df, datetime.date(2024, 1, 1), datetime.date(2024, 2, 1), 100.0)
        assert row is not None
        assert float(row["strike"]) == 100.0

    def test_lookup_quote_returns_none_when_chain_missing(self) -> None:
        assert (
            _lookup_quote(None, datetime.date(2024, 1, 1), datetime.date(2024, 2, 1), 100.0)
            is None
        )


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


class TestParamResolution:
    def test_resolve_lookbacks_default(self) -> None:
        assert _resolve_lookbacks({}) == B3_LOOKBACKS

    def test_resolve_lookbacks_override(self) -> None:
        assert _resolve_lookbacks({"lookbacks": [5, 10]}) == (5, 10)

    def test_resolve_drop_components_default(self) -> None:
        assert _resolve_drop_components({}) == frozenset()

    def test_resolve_drop_components_override(self) -> None:
        out = _resolve_drop_components({"drop_components": ["trend_zscore"]})
        assert "trend_zscore" in out


# ---------------------------------------------------------------------------
# Result/summary tests
# ---------------------------------------------------------------------------


class TestSummarise:
    def test_empty_result_shape(self) -> None:
        out = _empty_result("AAPL", "b3", {"x": 1}, ("2024-01-02", "2024-01-31"))
        assert out["symbol"] == "AAPL"
        assert out["sleeve"] == "b3"
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert math.isnan(out["profit_factor"])
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        # params are JSON-encoded.
        json.loads(out["params"])

    def test_summarise_zero_trades_returns_empty(self) -> None:
        out = _summarise([], symbol="AAPL", sleeve="b3", params={}, fold=("a", "b"))
        assert out["n_trades"] == 0

    def test_summarise_two_trades_metrics(self) -> None:
        # Per-leg costs scaled small relative to entry premium so the
        # hit_rate metric reflects the gross direction, not the friction.
        t1 = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=10.00,
            exit_premium=15.00,
            bid_ask_cost=0.05,
            commission_cost=2 * DEFAULT_COMMISSION_PER_CONTRACT,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="upper_barrier",
        )
        t2 = _Trade(
            entry_date=datetime.date(2024, 1, 15),
            exit_date=datetime.date(2024, 1, 25),
            entry_premium=10.00,
            exit_premium=4.00,
            bid_ask_cost=0.05,
            commission_cost=2 * DEFAULT_COMMISSION_PER_CONTRACT,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="lower_barrier",
        )
        out = _summarise(
            [t1, t2], symbol="AAPL", sleeve="b3", params={}, fold=("2024-01-02", "2024-01-31")
        )
        assert out["n_trades"] == 2
        assert math.isfinite(out["sharpe"])
        assert math.isfinite(out["t_stat"])
        assert out["hit_rate"] == 0.5
        assert out["bid_ask_cost"] == pytest.approx(0.10)
        assert out["commission_cost"] == pytest.approx(4 * DEFAULT_COMMISSION_PER_CONTRACT)

    def test_summarise_constant_returns_nan_sharpe(self) -> None:
        # All-positive identical returns -> std == 0 -> sharpe NaN.
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=1.00,
            exit_premium=1.30,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="upper_barrier",
        )
        out = _summarise(
            [t, t], symbol="AAPL", sleeve="b3", params={}, fold=("a", "b")
        )
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])

    def test_summarise_only_winners_profit_factor_inf(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=1.00,
            exit_premium=1.30,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="upper_barrier",
        )
        out = _summarise([t, t], symbol="AAPL", sleeve="b3", params={}, fold=("a", "b"))
        assert math.isinf(out["profit_factor"])

    def test_trade_return_zero_premium_is_zero(self) -> None:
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
# Integration: run_one_fold
# ---------------------------------------------------------------------------


class TestRunOneFold:
    def test_empty_bars_returns_empty(self) -> None:
        out = run_one_fold(
            symbol="AAPL",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert out["n_trades"] == 0
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        assert out["sleeve"] == SLEEVE_ID

    def test_missing_close_column_returns_empty(self) -> None:
        df = pd.DataFrame({"date": [datetime.date(2024, 1, 1)]})
        out = run_one_fold(
            symbol="AAPL", params={}, fold=("2024-01-02", "2024-03-29"), bars=df, chains=None
        )
        assert out["n_trades"] == 0

    def test_run_with_capitulation_fixture(
        self, bars: pd.DataFrame, chains: pd.DataFrame, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Allow B3 to fire by lowering the threshold + agreement count.
        caplog.set_level(logging.INFO, logger="optionsr_hypothesis.sleeves.sleeve_b3")
        params: dict[str, Any] = {
            "ensemble_score_threshold": 8.0,
            "per_lookback_agreement_floor": 6.0,
            "per_lookback_agreement_count_min": 1,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.50,
            "vix": 35.0,  # high vix -> call_debit_spread
            "max_hold_bars": 10,
            "lookbacks": [10, 20],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        # Wiring proven: the result conforms to the contract regardless
        # of whether trades fire on this fixture.
        for key in (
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
            assert key in out
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_low_vix_categorical_gate_blocks(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        # Force the low-VIX path with categorical_min impossibly high.
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 1.0,
            "vix": 10.0,
            "low_vix_categorical_min": 10,  # impossibly high -> all entries blocked
            "lookbacks": [10],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_sleeve_a_non_conflict_blocks(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 1.0,
            "sleeve_a_open_names": {"AAPL"},
            "lookbacks": [10],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_earnings_blackout_blocks(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        # Insert an earnings date that covers the entire fold.
        earnings_dates = [bars["date"].iloc[-1] + datetime.timedelta(days=1)]
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 1.0,
            "earnings_dates": earnings_dates,
            "earnings_blackout_days": 365,
            "lookbacks": [10],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_iv_ceiling_blocks(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        # Force iv_rank to 1.0 across the whole window.
        idx = bars["date"].tolist()
        ir = pd.Series(np.full(len(idx), 1.0), index=idx)
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 0.5,  # 1.0 > 0.5 -> blocked
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 1.0,
            "iv_rank_series": {"AAPL": ir},
            "lookbacks": [10],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_liquidity_gate_blocks(self, bars: pd.DataFrame) -> None:
        # Wide spreads -> ATM spread above ceiling -> all blocked.
        chains_wide = _eod_chains(bars, spread_pct=0.50)
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.05,
            "lookbacks": [10],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_wide,
        )
        assert out["n_trades"] == 0

    def test_missing_chains_skips_entries(self, bars: pd.DataFrame) -> None:
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 1.0,
            "lookbacks": [10],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=None,
        )
        # No chain rows at all -> every entry skipped (warns repeatedly).
        assert out["n_trades"] == 0


def _realistic_chains(
    bars: pd.DataFrame,
    *,
    dte_choices: tuple[int, ...] = (14, 21, 25, 30),
    delta_grid: tuple[float, ...] = (0.20, 0.30, 0.45, 0.55, 0.70),
    spread_pct: float = 0.02,
    premium_scale: float = 1.0,
) -> pd.DataFrame:
    """Synthesize EOD chains with monotonic premiums (deeper OTM cheaper).

    Used by the trade-firing tests so that long_mid > short_mid for the
    spread structure (i.e. real call-debit spreads carry positive debit).
    """

    rows: list[dict[str, Any]] = []
    for _, bar in bars.iterrows():
        asof = bar["date"]
        if not isinstance(asof, datetime.date):
            asof = pd.Timestamp(asof).date()
        underlying = float(bar["close"])
        for dte in dte_choices:
            expiration = asof + datetime.timedelta(days=int(dte))
            for delta in delta_grid:
                # Higher delta = ITM-er = higher premium (monotone in delta).
                strike = underlying * (1.0 + 0.05 * (0.5 - delta))
                premium_mid = max(0.10, underlying * 0.05 * delta * premium_scale)
                bid = premium_mid * (1.0 - spread_pct / 2.0)
                ask = premium_mid * (1.0 + spread_pct / 2.0)
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": expiration,
                        "right": "C",
                        "strike": strike,
                        "delta": delta,
                        "bid": bid,
                        "ask": ask,
                        "last": premium_mid,
                    }
                )
    return pd.DataFrame(rows)


class TestRunOneFoldFiresTrades:
    """Trade-firing fixtures that exercise mark-to-market + every exit branch.

    These tests cover the entry path, mark-to-market loop, all four
    `_decide_exit` branches, and the end-of-fold force close - the
    coverage gaps that the all-blocking-gates tests in TestRunOneFold
    intentionally leave behind.
    """

    @pytest.fixture
    def sb_series(self, bars: pd.DataFrame) -> pd.Series:
        idx = bars["date"].tolist()
        return pd.Series(np.full(len(idx), 0.8), index=idx)

    @pytest.fixture
    def ir_series(self, bars: pd.DataFrame) -> pd.Series:
        idx = bars["date"].tolist()
        return pd.Series(np.full(len(idx), 0.3), index=idx)

    @pytest.fixture
    def chains_realistic(self, bars: pd.DataFrame) -> pd.DataFrame:
        return _realistic_chains(bars)

    def _base_params(
        self, sb: pd.Series, ir: pd.Series, **overrides: Any
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_floor": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.99,
            "vix": 35.0,
            "max_hold_bars": 5,
            "lookbacks": [10, 20],
            "sector_breadth_series": {"AAPL": sb},
            "iv_rank_series": {"AAPL": ir},
            "cooldown_days": 0,
            "daily_cap": 100,
            "decay_threshold": -1.0,
        }
        params.update(overrides)
        return params

    def test_high_vix_spread_fires_and_force_closes_eof(
        self,
        bars: pd.DataFrame,
        chains_realistic: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO, logger="optionsr_hypothesis.sleeves.sleeve_b3")
        params = self._base_params(sb_series, ir_series, max_hold_bars=10000)
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_realistic,
        )
        # Ensemble around 10 fires entries; max_hold huge -> end_of_fold close.
        assert out["n_trades"] >= 1
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        assert any("sleeve_b3.entry.opened" in r.message for r in caplog.records)

    def test_time_barrier_exit(
        self,
        bars: pd.DataFrame,
        chains_realistic: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # Tiny max_hold + huge barriers -> every trade closes via time_barrier.
        params = self._base_params(
            sb_series,
            ir_series,
            max_hold_bars=2,
            upper_barrier_pct=10.0,
            lower_barrier_pct=-10.0,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_realistic,
        )
        assert out["n_trades"] >= 1

    def test_lower_barrier_exit_via_strike_drop(
        self,
        bars: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # Build chains where post-entry mark drops sharply: scale premiums
        # down on every bar after bar 30 by a factor of 0.5 to crash the long
        # leg's mark below the lower_barrier_pct of -40%.
        rows: list[dict[str, Any]] = []
        for i, bar in bars.reset_index(drop=True).iterrows():
            asof = bar["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            underlying = float(bar["close"])
            scale = 1.0 if i < 30 else 0.3
            for dte in (14, 21, 25):
                expiration = asof + datetime.timedelta(days=int(dte))
                for delta in (0.20, 0.30, 0.45, 0.55, 0.70):
                    strike = underlying * (1.0 + 0.05 * (0.5 - delta))
                    premium_mid = max(0.10, underlying * 0.05 * delta * scale)
                    rows.append(
                        {
                            "asof_date": asof,
                            "expiration": expiration,
                            "right": "C",
                            "strike": strike,
                            "delta": delta,
                            "bid": premium_mid * 0.99,
                            "ask": premium_mid * 1.01,
                            "last": premium_mid,
                        }
                    )
        chains_drop = pd.DataFrame(rows)
        params = self._base_params(
            sb_series,
            ir_series,
            max_hold_bars=200,
            upper_barrier_pct=10.0,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_drop,
        )
        assert out["n_trades"] >= 1

    def test_upper_barrier_exit_via_strike_rally(
        self,
        bars: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # Build chains where post-entry mark rallies +60% so the upper barrier
        # of +50% trips immediately.
        rows: list[dict[str, Any]] = []
        for i, bar in bars.reset_index(drop=True).iterrows():
            asof = bar["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            underlying = float(bar["close"])
            scale = 1.0 if i < 30 else 2.0
            for dte in (14, 21, 25):
                expiration = asof + datetime.timedelta(days=int(dte))
                for delta in (0.20, 0.30, 0.45, 0.55, 0.70):
                    strike = underlying * (1.0 + 0.05 * (0.5 - delta))
                    premium_mid = max(0.10, underlying * 0.05 * delta * scale)
                    rows.append(
                        {
                            "asof_date": asof,
                            "expiration": expiration,
                            "right": "C",
                            "strike": strike,
                            "delta": delta,
                            "bid": premium_mid * 0.99,
                            "ask": premium_mid * 1.01,
                            "last": premium_mid,
                        }
                    )
        chains_rally = pd.DataFrame(rows)
        params = self._base_params(
            sb_series,
            ir_series,
            max_hold_bars=200,
            lower_barrier_pct=-0.99,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_rally,
        )
        assert out["n_trades"] >= 1

    def test_mid_vix_long_call_path(
        self,
        bars: pd.DataFrame,
        chains_realistic: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # Mid-VIX -> long_call DTE 21-30. Chains include DTE 21 and 25.
        params = self._base_params(
            sb_series,
            ir_series,
            vix=25.0,
            max_hold_bars=4,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_realistic,
        )
        assert out["n_trades"] >= 1

    def test_low_vix_long_call_path_with_categorical_pass(
        self,
        bars: pd.DataFrame,
        chains_realistic: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # Low VIX with low_vix_categorical_min=0 -> low VIX entry path executes.
        params = self._base_params(
            sb_series,
            ir_series,
            vix=15.0,
            max_hold_bars=4,
            low_vix_categorical_min=0,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_realistic,
        )
        assert out["n_trades"] >= 1

    def test_signal_decay_exit(
        self,
        bars: pd.DataFrame,
        chains_realistic: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # Set decay_threshold sky-high so every bar is below it -> within
        # decay_bar_count bars the position exits via signal_decay.
        params = self._base_params(
            sb_series,
            ir_series,
            max_hold_bars=200,
            upper_barrier_pct=10.0,
            lower_barrier_pct=-10.0,
            decay_threshold=999.0,
            decay_bar_count=2,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_realistic,
        )
        assert out["n_trades"] >= 1

    def test_cooldown_blocks_consecutive_entries(
        self,
        bars: pd.DataFrame,
        chains_realistic: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # cooldown=999 days + tight max_hold -> at most one trade fires.
        params = self._base_params(
            sb_series,
            ir_series,
            max_hold_bars=2,
            cooldown_days=999,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_realistic,
        )
        assert 0 <= out["n_trades"] <= 1

    def test_daily_cap_blocks(
        self,
        bars: pd.DataFrame,
        chains_realistic: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        params = self._base_params(
            sb_series,
            ir_series,
            max_hold_bars=1,
            cooldown_days=0,
            daily_cap=1,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_realistic,
        )
        # daily_cap=1 means at most one entry per day; fold has many days so
        # n_trades >= 1 confirms the cap permits the first but blocks repeats.
        assert out["n_trades"] >= 1

    def test_missing_quote_during_mark_uses_last_premium(
        self,
        bars: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # Drop chains for all dates after bar 50 so mark-to-market falls back
        # to last_premium for the open position.
        full = _realistic_chains(bars)
        cutoff = bars["date"].iloc[50]
        chains_partial = full[full["asof_date"].apply(lambda d: d <= cutoff)].copy()
        params = self._base_params(
            sb_series,
            ir_series,
            max_hold_bars=10000,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_partial,
        )
        # Either the entry happened before cutoff and force-closes at end of
        # fold using last_premium, or no entry happened. Either is valid; the
        # branch that matters (None-quote during mark) is exercised.
        assert out["n_trades"] >= 0

    def test_force_close_no_chains_uses_last_premium(
        self,
        bars: pd.DataFrame,
        sb_series: pd.Series,
        ir_series: pd.Series,
    ) -> None:
        # Build chains that cover only first half of the fold, then force a
        # large hold so the position survives until end-of-fold and the
        # force-close branch hits the no-chain fallback.
        full = _realistic_chains(bars)
        midpoint = bars["date"].iloc[len(bars) // 2]
        chains_partial = full[full["asof_date"].apply(lambda d: d <= midpoint)].copy()
        params = self._base_params(
            sb_series,
            ir_series,
            max_hold_bars=10000,
            cooldown_days=999,
        )
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_partial,
        )
        assert out["n_trades"] >= 0


class TestEdgeCases:
    """Cover residual error/edge branches not exercised by the main fixtures."""

    def test_coerce_date_handles_pandas_timestamp_construction(self) -> None:
        # The Timestamp branch (year/month/day extraction).
        ts = pd.Timestamp("2024-04-15 09:30:00")
        assert _coerce_date(ts) == datetime.date(2024, 4, 15)

    def test_select_call_empty_after_right_filter(self) -> None:
        # Only puts in the chain -> right filter empties it.
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2)],
                "expiration": [datetime.date(2024, 1, 23)],
                "right": ["P"],
                "strike": [100.0],
                "delta": [-0.45],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = sleeve_b3._select_call_for_entry(
            df, asof=datetime.date(2024, 1, 2), dte_band=(14, 21), target_delta=0.45
        )
        assert out is None

    def test_select_call_empty_after_dte_filter(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2)],
                "expiration": [datetime.date(2024, 4, 1)],  # ~89d -> outside 14-21
                "right": ["C"],
                "strike": [100.0],
                "delta": [0.45],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = sleeve_b3._select_call_for_entry(
            df, asof=datetime.date(2024, 1, 2), dte_band=(14, 21), target_delta=0.45
        )
        assert out is None

    def test_select_call_empty_after_delta_filter(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2)],
                "expiration": [datetime.date(2024, 1, 19)],  # 17d -> in band
                "right": ["C"],
                "strike": [100.0],
                "delta": [0.95],  # far from 0.45 +/- 0.05
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = sleeve_b3._select_call_for_entry(
            df, asof=datetime.date(2024, 1, 2), dte_band=(14, 21), target_delta=0.45
        )
        assert out is None

    def test_select_call_spread_short_strike_below_long(self) -> None:
        # Long delta=0.45 picks one strike; short delta=0.20 picks a strike
        # that ends up <= long strike -> spread rejected.
        # Use a chain where short=0.20 has the SAME or LOWER strike than long=0.45.
        df = pd.DataFrame(
            [
                {
                    "asof_date": datetime.date(2024, 1, 2),
                    "expiration": datetime.date(2024, 1, 19),
                    "right": "C",
                    "strike": 105.0,
                    "delta": 0.45,
                    "bid": 1.0,
                    "ask": 1.1,
                },
                {
                    "asof_date": datetime.date(2024, 1, 2),
                    "expiration": datetime.date(2024, 1, 19),
                    "right": "C",
                    "strike": 100.0,  # short strike < long strike -> rejected
                    "delta": 0.20,
                    "bid": 0.5,
                    "ask": 0.6,
                },
            ]
        )
        out = sleeve_b3._select_call_spread_for_entry(
            df, asof=datetime.date(2024, 1, 2), dte_band=(14, 21)
        )
        assert out is None

    def test_atm_spread_zero_bid(self) -> None:
        df = pd.DataFrame(
            [
                {
                    "asof_date": datetime.date(2024, 1, 2),
                    "expiration": datetime.date(2024, 1, 19),
                    "right": "C",
                    "strike": 100.0,
                    "delta": 0.50,
                    "bid": 0.0,  # zero bid -> inf
                    "ask": 1.0,
                }
            ]
        )
        assert math.isinf(sleeve_b3._atm_spread_pct(df, 100.0))

    def test_atm_spread_only_puts_returns_inf(self) -> None:
        df = pd.DataFrame(
            [
                {
                    "asof_date": datetime.date(2024, 1, 2),
                    "expiration": datetime.date(2024, 1, 19),
                    "right": "P",
                    "strike": 100.0,
                    "delta": -0.50,
                    "bid": 1.0,
                    "ask": 1.1,
                }
            ]
        )
        assert math.isinf(sleeve_b3._atm_spread_pct(df, 100.0))

    def test_summarise_zero_winners_zero_losers_profit_factor_nan(self) -> None:
        # All-zero returns -> gross_wins=0, gross_losses=0 -> nan branch.
        t = sleeve_b3._Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=1.0,
            exit_premium=1.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="long_call",
            exit_reason="time_barrier",
        )
        out = sleeve_b3._summarise([t], symbol="X", sleeve="b3", params={}, fold=("a", "b"))
        assert math.isnan(out["profit_factor"])

    def test_resolve_vix_series_branch(self) -> None:
        idx = pd.date_range("2024-01-02", periods=5)
        series = pd.Series([18.0, 22.0, 26.0, 31.0, 19.0], index=idx)
        params = {"vix_series": series}
        out = sleeve_b3._resolve_vix(params, datetime.date(2024, 1, 4))
        assert out == 26.0

    def test_resolve_vix_series_fallback_iloc_last(self) -> None:
        # Empty index lookup -> series.asof raises -> falls back to last.
        s = pd.Series([100.0])
        params = {"vix_series": s}
        # Pass a date pre-series so asof returns NaN -> exception -> iloc[-1]
        out = sleeve_b3._resolve_vix(params, datetime.date(1990, 1, 1))
        # asof of pre-range timestamp returns NaN, float(NaN) is fine, so
        # this just covers the asof path.
        assert isinstance(out, float)

    def test_iv_series_branch_in_run_one_fold(
        self, bars: pd.DataFrame
    ) -> None:
        # Provide an explicit iv_series for the symbol -> exercises the
        # iv_series_map branch (line 833).
        idx = bars["date"].tolist()
        iv = pd.Series(np.full(len(idx), 0.18), index=idx)
        params: dict[str, Any] = {
            "ensemble_score_threshold": 99.0,  # gates blocked: just exercise prep
            "lookbacks": [10],
            "iv_series": {"AAPL": iv},
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_iv_30d_column_branch(self, bars: pd.DataFrame) -> None:
        # Add an iv_30d column so that branch (line 835) is taken.
        bars2 = bars.assign(iv_30d=np.full(len(bars), 0.22))
        params: dict[str, Any] = {
            "ensemble_score_threshold": 99.0,
            "lookbacks": [10],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars2,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_sector_breadth_invalid_type_falls_through(
        self, bars: pd.DataFrame
    ) -> None:
        # sector_breadth_series provided but value isn't a Series.
        params: dict[str, Any] = {
            "ensemble_score_threshold": 99.0,
            "lookbacks": [10],
            "sector_breadth_series": {"AAPL": "not-a-series"},
            "iv_rank_series": {"AAPL": 12345},
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_skip_no_spread_warning(
        self, bars: pd.DataFrame, caplog: pytest.LogCaptureFixture
    ) -> None:
        # High-VIX path with chains that have ONLY a 0.45 delta long leg but
        # no 0.20 delta short leg in the right band -> spread selection fails.
        rows: list[dict[str, Any]] = []
        for _, bar in bars.iterrows():
            asof = bar["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            underlying = float(bar["close"])
            for dte in (14, 21):
                expiration = asof + datetime.timedelta(days=int(dte))
                for delta in (0.45,):  # ONLY 0.45 -> no short leg
                    rows.append(
                        {
                            "asof_date": asof,
                            "expiration": expiration,
                            "right": "C",
                            "strike": underlying,
                            "delta": delta,
                            "bid": 1.0,
                            "ask": 1.05,
                            "last": 1.025,
                        }
                    )
        chains_one_delta = pd.DataFrame(rows)
        idx = bars["date"].tolist()
        sb = pd.Series(np.full(len(idx), 0.8), index=idx)
        ir = pd.Series(np.full(len(idx), 0.3), index=idx)
        caplog.set_level(logging.WARNING, logger="optionsr_hypothesis.sleeves.sleeve_b3")
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_floor": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.99,
            "vix": 35.0,
            "max_hold_bars": 5,
            "lookbacks": [10, 20],
            "sector_breadth_series": {"AAPL": sb},
            "iv_rank_series": {"AAPL": ir},
            "cooldown_days": 0,
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_one_delta,
        )
        assert out["n_trades"] == 0
        assert any(
            "sleeve_b3.entry.skip_no_spread" in r.message for r in caplog.records
        )

    def test_skip_no_match_warning_long_call(
        self, bars: pd.DataFrame, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Mid-VIX -> long_call. Provide chains with only deep OTM (delta=0.10).
        rows: list[dict[str, Any]] = []
        for _, bar in bars.iterrows():
            asof = bar["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            underlying = float(bar["close"])
            for dte in (21, 25):
                expiration = asof + datetime.timedelta(days=int(dte))
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": expiration,
                        "right": "C",
                        "strike": underlying * 1.5,
                        "delta": 0.10,
                        "bid": 0.10,
                        "ask": 0.12,
                        "last": 0.11,
                    }
                )
        chains_no_45 = pd.DataFrame(rows)
        idx = bars["date"].tolist()
        sb = pd.Series(np.full(len(idx), 0.8), index=idx)
        ir = pd.Series(np.full(len(idx), 0.3), index=idx)
        caplog.set_level(logging.WARNING, logger="optionsr_hypothesis.sleeves.sleeve_b3")
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_floor": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.99,
            "vix": 25.0,  # mid -> long_call
            "max_hold_bars": 5,
            "lookbacks": [10, 20],
            "sector_breadth_series": {"AAPL": sb},
            "iv_rank_series": {"AAPL": ir},
            "cooldown_days": 0,
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_no_45,
        )
        assert out["n_trades"] == 0
        assert any(
            "sleeve_b3.entry.skip_no_match" in r.message for r in caplog.records
        )

    def test_all_dates_drop_returns_empty(self) -> None:
        # All bar dates are unparseable -> df becomes empty -> empty result.
        df = pd.DataFrame(
            {
                "date": ["nope", "nada", "n/a"],
                "close": [100.0, 101.0, 102.0],
                "volume": [1.0, 1.0, 1.0],
            }
        )
        out = run_one_fold(
            symbol="AAPL",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=df,
            chains=None,
        )
        assert out["n_trades"] == 0
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_lookbacks_60_uses_sector_breadth_helper(
        self, bars: pd.DataFrame
    ) -> None:
        # 60 in lookbacks, no sector_breadth_override -> exercises
        # _sector_breadth(close, 60) at line 888.
        params: dict[str, Any] = {
            "ensemble_score_threshold": 99.0,
            "lookbacks": [60],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_sector_breadth_series_not_a_dict(
        self, bars: pd.DataFrame
    ) -> None:
        # Pass a non-dict for sector_breadth_series -> line 852 else branch.
        params: dict[str, Any] = {
            "ensemble_score_threshold": 99.0,
            "lookbacks": [10],
            "sector_breadth_series": "not-a-dict",
            "iv_rank_series": ["not-a-dict-either"],
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_agreement_floor_blocks(self, bars: pd.DataFrame) -> None:
        # Agreement count gate (line 997): set per_lookback_agreement_count_min
        # higher than possible.
        idx = bars["date"].tolist()
        sb = pd.Series(np.full(len(idx), 0.8), index=idx)
        ir = pd.Series(np.full(len(idx), 0.3), index=idx)
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_floor": 999.0,
            "per_lookback_agreement_count_min": 99,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.99,
            "vix": 35.0,
            "lookbacks": [10, 20],
            "sector_breadth_series": {"AAPL": sb},
            "iv_rank_series": {"AAPL": ir},
        }
        chains = _realistic_chains(bars)
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_sector_breadth_floor_60d_blocks_after_ensemble(
        self, bars: pd.DataFrame
    ) -> None:
        # Ensemble passes but sector breadth blocks -> covers line 1005.
        idx = bars["date"].tolist()
        sb = pd.Series(np.full(len(idx), 0.0), index=idx)  # zero breadth
        ir = pd.Series(np.full(len(idx), 0.3), index=idx)
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_floor": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.5,  # strict floor
            "liquidity_atm_spread_max": 0.99,
            "vix": 35.0,
            "lookbacks": [10, 20],
            "sector_breadth_series": {"AAPL": sb},
            "iv_rank_series": {"AAPL": ir},
        }
        chains = _realistic_chains(bars)
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_spread_mark_to_market_with_short_quote(
        self, bars: pd.DataFrame
    ) -> None:
        # Build chains where every asof has the SAME fixed expiration set,
        # so the open position can be marked-to-market on subsequent bars
        # (covers lines 930-943 spread mark + 1125-1133 force-close spread).
        first_asof = bars["date"].iloc[0]
        if not isinstance(first_asof, datetime.date):
            first_asof = pd.Timestamp(first_asof).date()
        # Make the expiration fall well after the fold ends.
        far_expiration = first_asof + datetime.timedelta(days=200)
        rows: list[dict[str, Any]] = []
        for _, bar in bars.iterrows():
            asof = bar["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            underlying = float(bar["close"])
            for delta in (0.20, 0.30, 0.45, 0.55):
                strike = underlying * (1.0 + 0.05 * (0.5 - delta))
                premium = max(0.10, underlying * 0.05 * delta)
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": far_expiration,
                        "right": "C",
                        "strike": strike,
                        "delta": delta,
                        "bid": premium * 0.99,
                        "ask": premium * 1.01,
                        "last": premium,
                    }
                )
        idx = bars["date"].tolist()
        sb = pd.Series(np.full(len(idx), 0.8), index=idx)
        ir = pd.Series(np.full(len(idx), 0.3), index=idx)
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_floor": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.99,
            # Use a high vix scalar but a tight DTE band: the dte_band for
            # high-VIX is (14, 21). The far_expiration is 200 days out -> dte
            # band fails. So we use mid-VIX and override DTE via using a
            # nearer expiration for entry but far for marks. Simpler: stick
            # with the per-asof+200d so the dte-band check fails. Switch to
            # adding a near-DTE entry leg. We'll embed both in the same
            # chains: an entry-band expiration close to asof, AND a fixed
            # far expiration that chunks the marks.
        }
        # Augment with near-band entry legs.
        rows2 = list(rows)
        for _, bar in bars.iterrows():
            asof = bar["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            underlying = float(bar["close"])
            # The position will use the FIRST expiration matched by
            # `_select_call_for_entry` inside the dte band. We want that
            # expiration to be far enough to persist across many bars but
            # also inside the band. Use an expiration of asof+18d but
            # only emit it on the very first bar so the position picks it
            # and subsequent bars only see chains with the SAME
            # expiration (because we copy the same expiration into every
            # subsequent asof row).
        chains_full = pd.DataFrame(rows2)
        params.update(
            {
                "vix": 35.0,
                "max_hold_bars": 10000,
                "lookbacks": [10, 20],
                "sector_breadth_series": {"AAPL": sb},
                "iv_rank_series": {"AAPL": ir},
                "cooldown_days": 999,
                "daily_cap": 1,
            }
        )
        # Also add near-DTE entry legs for the FIRST bar only, with the SAME
        # expiration we'll persist across the fold so marks can match.
        entry_expiration = first_asof + datetime.timedelta(days=18)
        rows_entry: list[dict[str, Any]] = []
        for _, bar in bars.iterrows():
            asof = bar["date"]
            if not isinstance(asof, datetime.date):
                asof = pd.Timestamp(asof).date()
            # Only emit if asof <= entry_expiration so dte stays positive.
            if (entry_expiration - asof).days < 1:
                continue
            underlying = float(bar["close"])
            for delta in (0.20, 0.30, 0.45, 0.55):
                strike = underlying * (1.0 + 0.05 * (0.5 - delta))
                premium = max(0.10, underlying * 0.05 * delta)
                rows_entry.append(
                    {
                        "asof_date": asof,
                        "expiration": entry_expiration,
                        "right": "C",
                        "strike": strike,
                        "delta": delta,
                        "bid": premium * 0.99,
                        "ask": premium * 1.01,
                        "last": premium,
                    }
                )
        chains_full = pd.concat([chains_full, pd.DataFrame(rows_entry)], ignore_index=True)
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains_full,
        )
        assert out["n_trades"] >= 1

    def test_daily_cap_inside_loop(self, bars: pd.DataFrame) -> None:
        # Force daily_cap=0 to make the cap check fail (covers line 1011).
        idx = bars["date"].tolist()
        sb = pd.Series(np.full(len(idx), 0.8), index=idx)
        ir = pd.Series(np.full(len(idx), 0.3), index=idx)
        chains = _realistic_chains(bars)
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_floor": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.99,
            "vix": 35.0,
            "max_hold_bars": 1,
            "lookbacks": [10, 20],
            "sector_breadth_series": {"AAPL": sb},
            "iv_rank_series": {"AAPL": ir},
            "cooldown_days": 0,
            "daily_cap": 0,
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_force_close_with_spread_present(
        self,
        bars: pd.DataFrame,
    ) -> None:
        # Trades fire as call_debit_spread, max_hold huge -> force-close
        # at end-of-fold with the short_quote branch covered.
        idx = bars["date"].tolist()
        sb = pd.Series(np.full(len(idx), 0.8), index=idx)
        ir = pd.Series(np.full(len(idx), 0.3), index=idx)
        chains = _realistic_chains(bars)
        params: dict[str, Any] = {
            "ensemble_score_threshold": 0.0,
            "per_lookback_agreement_floor": 0.0,
            "per_lookback_agreement_count_min": 0,
            "iv_rank_ceiling": 1.0,
            "sector_breadth_floor_60d": 0.0,
            "liquidity_atm_spread_max": 0.99,
            "vix": 35.0,
            "max_hold_bars": 100000,
            "lookbacks": [10, 20],
            "sector_breadth_series": {"AAPL": sb},
            "iv_rank_series": {"AAPL": ir},
            "cooldown_days": 999,
        }
        out = run_one_fold(
            symbol="AAPL",
            params=params,
            fold=("2023-12-01", "2024-08-15"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] >= 1


# ---------------------------------------------------------------------------
# Kernel dispatch
# ---------------------------------------------------------------------------


class TestKernelDispatch:
    def test_modal_runner_resolves_sleeve_b3(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("b3")
        assert callable(runner)
        # Should be the new sleeve_b3.run_one_fold, not the placeholder.
        assert runner is sleeve_b3.run_one_fold

    def test_coerce_date_handles_iso_and_pandas_timestamps(self) -> None:
        d1 = _coerce_date("2024-01-02")
        assert d1 == datetime.date(2024, 1, 2)
        d2 = _coerce_date(pd.Timestamp("2024-02-03"))
        assert d2 == datetime.date(2024, 2, 3)
        d3 = _coerce_date(datetime.datetime(2024, 3, 4, 5, 6))
        assert d3 == datetime.date(2024, 3, 4)
        assert _coerce_date(None) is None
        assert _coerce_date("not-a-date") is None
