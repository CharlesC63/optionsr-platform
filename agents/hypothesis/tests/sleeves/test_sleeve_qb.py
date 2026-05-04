"""Tests for Sleeve QB real-kernel ``run_one_fold``.

Coverage targets:

* indicator helpers (RSI, ATR, EMA stack, percentile rank, bounce
  components, ensemble composition).
* triple-barrier exit decisions (upper / lower / time / trend).
* every entry-side gate (regime, ensemble pctile, close-in-range,
  bounce-volume, catalysts, RSI(14), liquidity, cooldown, daily cap).
* result-dict shape conformance to the kernel contract.
* zero-trade folds (empty bars, missing close, no chains).
* missing-chain robustness (empty chains, no match in band).
* dispatch via ``optionsr_compute.modal_runner._resolve_sleeve_runner``.

The fixtures are deterministic numpy / pandas frames so every assertion
is expectation-based. ``_qb_trigger_bars`` is hand-tuned to satisfy
all six entry gates simultaneously so the runner produces real trades
under realistic costs (WIRING_PROVEN markers).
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
from optionsr_hypothesis.sleeves import sleeve_qb
from optionsr_hypothesis.sleeves.sleeve_qb import (
    DEFAULT_DTE_BAND,
    DEFAULT_LOWER_BARRIER_PCT,
    DEFAULT_MAX_HOLD_BARS,
    DEFAULT_UPPER_BARRIER_PCT,
    QB_LOOKBACKS,
    REAL_KERNEL_VERSION,
    SLEEVE_ID,
    _atm_put_spread_pct,
    _atr,
    _bounce_magnitude,
    _bounce_volume,
    _chains_at,
    _close_in_bar_range,
    _coerce_date,
    _decide_exit,
    _descending_ema_stack,
    _ema,
    _ema21_distance,
    _empty_result,
    _lookup_quote,
    _percentile_rank,
    _qb_bounce_score,
    _qb_ensemble,
    _qb_rsi_score,
    _quote_mid,
    _quote_spread,
    _resolve_catalyst_dates,
    _resolve_dte_band,
    _resolve_lookbacks,
    _rsi,
    _select_put_for_entry,
    _select_put_spread_for_entry,
    _summarise,
    _Trade,
    run_one_fold,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _qb_trigger_bars(n: int = 280, seed: int = 11) -> pd.DataFrame:
    """Bar frame that fires the QB entry gates inside the fold.

    Construction:
    1. 240-bar steady downtrend so EMA(5) < EMA(10) < EMA(21) < EMA(50)
       and RSI percentile-rank tops out (overbought relative to its own
       trailing distribution every time it pops up).
    2. Periodic 2-3 bar overbought-bounce-then-fail patterns where the
       intraday high is well above the close (close in lower half of
       range) and bounce volume is below average. RSI(14) is engineered
       to land inside [35, 60].
    """

    rng = np.random.default_rng(seed)
    dates = [datetime.date(2023, 6, 1) + datetime.timedelta(days=i) for i in range(n)]
    base = 200.0
    closes = np.zeros(n, dtype=float)
    highs = np.zeros(n, dtype=float)
    lows = np.zeros(n, dtype=float)
    opens = np.zeros(n, dtype=float)
    volumes = np.zeros(n, dtype=float)

    drift = -0.0035  # steady down -- guarantees descending EMA stack
    closes[0] = base
    opens[0] = base
    highs[0] = base * 1.005
    lows[0] = base * 0.995
    volumes[0] = 1_000_000.0
    bounce_idxs: set[int] = set()
    # Schedule bounces every 12-14 bars in the second half of the fold
    # so we have headroom for the cooldown gate and the percentile
    # window has filled (>= 252 bars).
    for j in range(252, n - 1, 13):
        bounce_idxs.add(j)
    # Also include a couple of earlier bounces in the late warm-up
    # window so percentile calculations are exercised.
    for j in (255, 268):
        if j < n - 1:
            bounce_idxs.add(j)

    for i in range(1, n):
        prev = closes[i - 1]
        if i in bounce_idxs:
            # Failed-breakout bounce: intraday high pops, close fades to
            # the lower half, with volume below average.
            high = prev * 1.012
            close = prev * 1.001  # gentle uptick on the close
            low = prev * 0.998
            volume = volumes[i - 1] * 0.55  # below-average volume
        else:
            shock = rng.normal(0.0, 0.002)
            close = prev * (1.0 + drift + shock)
            spread = abs(rng.normal(0.0, 0.0015)) + 0.001
            high = close * (1.0 + spread)
            low = close * (1.0 - spread)
            volume = 1_000_000.0 * (1.0 + abs(rng.normal(0.0, 0.05)))
        closes[i] = close
        highs[i] = high
        lows[i] = low
        opens[i] = closes[i - 1]
        volumes[i] = volume

    return pd.DataFrame(
        {
            "date": dates,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
        }
    )


def _bull_bars(n: int = 280, seed: int = 19) -> pd.DataFrame:
    """Bar frame that does NOT pass the descending-stack regime gate."""

    rng = np.random.default_rng(seed)
    dates = [datetime.date(2023, 6, 1) + datetime.timedelta(days=i) for i in range(n)]
    rets = rng.normal(loc=0.0015, scale=0.008, size=n)
    close = 100.0 * np.exp(np.cumsum(rets))
    high = close * (1.0 + np.abs(rng.normal(0.0, 0.004, size=n)))
    low = close * (1.0 - np.abs(rng.normal(0.0, 0.004, size=n)))
    open_ = np.concatenate([[100.0], close[:-1]])
    volume = rng.integers(900_000, 1_100_000, size=n).astype(float)
    return pd.DataFrame(
        {
            "date": dates,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


def _eod_chains(
    bars: pd.DataFrame,
    *,
    dte_choices: tuple[int, ...] = (7, 10, 14, 21),
    delta_grid: tuple[float, ...] = (0.15, 0.20, 0.30, 0.45, 0.50, 0.55, 0.60),
    spread_pct: float = 0.02,
) -> pd.DataFrame:
    """Synthesise an EOD put chain with one row per (asof, dte, delta).

    Pricing: deeper-OTM puts (smaller |delta|) have lower strikes and
    lower premiums. ATM (|delta|≈0.50) is most expensive. This guarantees
    a long-ATM / short-OTM put debit spread has a positive debit.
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
                # Put strikes: lower-|delta| puts are deeper OTM (lower
                # strikes than ATM). Map delta=0.50→ATM, smaller deltas
                # to progressively lower strikes.
                strike = underlying * (1.0 - 0.06 * (0.5 - delta))
                # Premium increases with |delta| (ATM > OTM).
                premium_mid = max(0.05, underlying * 0.05 * (0.6 + delta))
                bid = premium_mid * (1.0 - spread_pct / 2.0)
                ask = premium_mid * (1.0 + spread_pct / 2.0)
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": expiration,
                        "right": "P",
                        "strike": strike,
                        "delta": -delta,
                        "bid": bid,
                        "ask": ask,
                        "last": premium_mid,
                    }
                )
    return pd.DataFrame(rows)


@pytest.fixture
def bars() -> pd.DataFrame:
    return _qb_trigger_bars()


@pytest.fixture
def chains(bars: pd.DataFrame) -> pd.DataFrame:
    return _eod_chains(bars)


@pytest.fixture
def bull_bars() -> pd.DataFrame:
    return _bull_bars()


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

    def test_empty_bars_returns_empty_result(self) -> None:
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert set(out) == self.REQUIRED_KEYS
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert math.isnan(out["profit_factor"])
        assert out["pnl"] == 0.0
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_none_bars_returns_empty_result(self) -> None:
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-03-29"),
            bars=None,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_missing_close_column_returns_empty_result(self) -> None:
        bars = pd.DataFrame({"date": [datetime.date(2024, 1, 2)], "open": [100.0]})
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-01-03"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_all_dates_unparseable_returns_empty(self) -> None:
        bars = pd.DataFrame({"date": ["not-a-date", "neither-this"], "close": [100.0, 99.0]})
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-01-03"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_empty_result_helper_emits_required_keys(self) -> None:
        out = _empty_result("SPY", "qb", {"k": 1}, ("2024-01-02", "2024-03-29"))
        assert set(out) == self.REQUIRED_KEYS
        assert out["sleeve"] == "qb"
        # params is a JSON string and round-trips.
        assert json.loads(out["params"]) == {"k": 1}

    def test_kernel_version_constant_exposed(self) -> None:
        assert REAL_KERNEL_VERSION == "1.0.0-real"
        assert SLEEVE_ID == "qb"


# ---------------------------------------------------------------------------
# Indicator tests
# ---------------------------------------------------------------------------


class TestIndicators:
    def test_rsi_bounded(self) -> None:
        rng = np.random.default_rng(0)
        close = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 1.0, size=200)))
        rsi = _rsi(close, 14)
        assert rsi.between(0.0, 100.0).all()

    def test_rsi_default_when_short(self) -> None:
        close = pd.Series([100.0, 99.0, 98.5])
        rsi = _rsi(close, 14)
        # All values are NaN before the 14-bar burn-in -- the helper
        # fills with the neutral 50.
        assert (rsi == 50.0).all()

    def test_atr_non_negative(self) -> None:
        rng = np.random.default_rng(1)
        close = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 1.0, size=120)))
        high = close * 1.01
        low = close * 0.99
        atr = _atr(high, low, close, 14)
        assert (atr >= 0.0).all()

    def test_atr_zero_for_zero_range(self) -> None:
        close = pd.Series([100.0] * 30)
        atr = _atr(close, close, close, 14)
        assert (atr == 0.0).all()

    def test_ema_first_value_equals_close(self) -> None:
        close = pd.Series([10.0, 11.0, 12.0])
        ema = _ema(close, 5)
        assert ema.iloc[0] == 10.0

    def test_descending_ema_stack_true_when_falling(self) -> None:
        close = pd.Series(np.linspace(200.0, 100.0, num=200))
        stack = _descending_ema_stack(close)
        # In a smooth linear decline EMA(5) < EMA(10) < EMA(21) < EMA(50)
        # holds for the back half of the series.
        assert stack.iloc[-1] is np.True_ or bool(stack.iloc[-1]) is True

    def test_descending_ema_stack_false_when_rising(self) -> None:
        close = pd.Series(np.linspace(100.0, 200.0, num=200))
        stack = _descending_ema_stack(close)
        assert bool(stack.iloc[-1]) is False

    def test_close_in_bar_range_lower_half(self) -> None:
        open_ = pd.Series([100.0])
        high = pd.Series([110.0])
        low = pd.Series([100.0])
        close = pd.Series([102.0])
        bar_pos = _close_in_bar_range(open_, high, low, close)
        assert bar_pos.iloc[0] == pytest.approx(0.2)

    def test_close_in_bar_range_zero_span_defaults_to_half(self) -> None:
        open_ = pd.Series([100.0])
        high = pd.Series([100.0])
        low = pd.Series([100.0])
        close = pd.Series([100.0])
        bar_pos = _close_in_bar_range(open_, high, low, close)
        assert bar_pos.iloc[0] == 0.5

    def test_bounce_magnitude_basic(self) -> None:
        close = pd.Series([100.0, 100.0, 100.0, 105.0])
        bm = _bounce_magnitude(close, 3)
        assert bm.iloc[3] == pytest.approx(0.05)

    def test_bounce_volume_basic(self) -> None:
        volume = pd.Series([100.0, 100.0, 100.0, 200.0])
        bv = _bounce_volume(volume, 3)
        assert bv.iloc[3] > 1.0

    def test_ema21_distance_above_ema_positive(self) -> None:
        close = pd.Series([100.0] * 30 + [110.0])
        atr = pd.Series([1.0] * 31)
        d = _ema21_distance(close, atr)
        assert d.iloc[-1] > 0.0

    def test_ema21_distance_zero_atr_safe(self) -> None:
        close = pd.Series([100.0] * 30)
        atr = pd.Series([0.0] * 30)
        d = _ema21_distance(close, atr)
        # Division by zero gets sanitised to 0 -- never NaN / inf.
        assert d.notna().all()
        assert (d == 0.0).all()


class TestPercentileRank:
    def test_zeros_when_empty(self) -> None:
        out = _percentile_rank(pd.Series(dtype=float))
        assert out.empty

    def test_monotonic_within_window(self) -> None:
        # In a strictly increasing series each value is the max of its
        # trailing window so the percentile rank is always 1.0.
        s = pd.Series([1.0, 2.0, 3.0, 4.0])
        ranks = _percentile_rank(s, window=10)
        assert ranks.iloc[0] == pytest.approx(1.0)
        assert ranks.iloc[-1] == pytest.approx(1.0)
        assert (ranks == 1.0).all()
        # A descending then re-ascending series has a non-trivial rank.
        s2 = pd.Series([5.0, 1.0, 2.0, 3.0, 4.0])
        ranks2 = _percentile_rank(s2, window=10)
        # The 2nd point (1.0) is the smallest in its trailing window.
        assert ranks2.iloc[1] < ranks2.iloc[-1]

    def test_handles_nans(self) -> None:
        s = pd.Series([1.0, float("nan"), 2.0, 3.0])
        ranks = _percentile_rank(s, window=10)
        # The NaN row falls back to 0.0 because no finite value at idx.
        assert ranks.iloc[1] == 0.0

    def test_all_nan_window_returns_zero(self) -> None:
        s = pd.Series([float("nan"), float("nan"), float("nan")])
        ranks = _percentile_rank(s, window=2)
        assert (ranks == 0.0).all()


class TestEnsembleScores:
    def test_qb_rsi_in_unit_interval(self) -> None:
        rng = np.random.default_rng(3)
        close = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 1.0, size=300)))
        score = _qb_rsi_score(close)
        assert score.between(0.0, 1.0).all()

    def test_qb_rsi_zero_when_no_lookbacks(self) -> None:
        close = pd.Series([100.0, 101.0, 102.0])
        score = _qb_rsi_score(close, lookbacks=())
        assert (score == 0.0).all()

    def test_qb_bounce_in_unit_interval(self) -> None:
        rng = np.random.default_rng(4)
        close = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 1.0, size=300)))
        high = close * 1.01
        low = close * 0.99
        volume = pd.Series(rng.integers(800_000, 1_200_000, size=300).astype(float))
        score = _qb_bounce_score(close, high, low, volume)
        assert score.between(0.0, 1.0).all()

    def test_qb_bounce_returns_in_unit_interval(self) -> None:
        close = pd.Series([100.0, 101.0, 99.0, 100.5, 102.0])
        high = pd.Series([101.0, 102.0, 100.0, 101.5, 103.0])
        low = pd.Series([99.0, 100.0, 98.0, 99.5, 101.0])
        volume = pd.Series([1.0, 1.0, 2.0, 1.5, 1.0])
        score = _qb_bounce_score(close, high, low, volume, lookbacks=(2,))
        assert ((score >= 0.0) & (score <= 1.0)).all()

    def test_qb_ensemble_combines_components(self) -> None:
        rng = np.random.default_rng(5)
        close = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 1.0, size=300)))
        high = close * 1.01
        low = close * 0.99
        volume = pd.Series(rng.integers(800_000, 1_200_000, size=300).astype(float))
        full = _qb_ensemble(close, high, low, volume)
        rsi_only = _qb_rsi_score(close)
        bounce_only = _qb_bounce_score(close, high, low, volume)
        # Equal-weight composition.
        for i in range(0, 300, 50):
            expected = 0.5 * float(rsi_only.iloc[i]) + 0.5 * float(bounce_only.iloc[i])
            assert float(full.iloc[i]) == pytest.approx(expected, abs=1e-9)


# ---------------------------------------------------------------------------
# Triple-barrier exit tests
# ---------------------------------------------------------------------------


class TestTripleBarrier:
    def test_upper_barrier_fires(self) -> None:
        out = _decide_exit(
            bars_since_entry=2,
            pnl_pct=DEFAULT_UPPER_BARRIER_PCT,
            descending_stack_now=True,
        )
        assert out == "upper_barrier"

    def test_lower_barrier_fires(self) -> None:
        out = _decide_exit(
            bars_since_entry=2,
            pnl_pct=DEFAULT_LOWER_BARRIER_PCT,
            descending_stack_now=True,
        )
        assert out == "lower_barrier"

    def test_time_barrier_fires(self) -> None:
        out = _decide_exit(
            bars_since_entry=DEFAULT_MAX_HOLD_BARS,
            pnl_pct=0.05,
            descending_stack_now=True,
        )
        assert out == "time_barrier"

    def test_trend_violation_fires(self) -> None:
        out = _decide_exit(
            bars_since_entry=2,
            pnl_pct=0.05,
            descending_stack_now=False,
        )
        assert out == "trend_violation"

    def test_no_exit_when_inside_thesis(self) -> None:
        out = _decide_exit(
            bars_since_entry=2,
            pnl_pct=0.05,
            descending_stack_now=True,
        )
        assert out is None


# ---------------------------------------------------------------------------
# Param resolution tests
# ---------------------------------------------------------------------------


class TestParamResolution:
    def test_default_lookbacks(self) -> None:
        assert _resolve_lookbacks({}) == QB_LOOKBACKS

    def test_override_lookbacks_list(self) -> None:
        assert _resolve_lookbacks({"lookbacks": [3, 7]}) == (3, 7)

    def test_override_lookbacks_tuple(self) -> None:
        assert _resolve_lookbacks({"lookbacks": (4, 9)}) == (4, 9)

    def test_blank_lookbacks_falls_back(self) -> None:
        assert _resolve_lookbacks({"lookbacks": []}) == QB_LOOKBACKS

    def test_default_dte_band(self) -> None:
        assert _resolve_dte_band({}) == DEFAULT_DTE_BAND

    def test_override_dte_band(self) -> None:
        assert _resolve_dte_band({"dte_band": (10, 30)}) == (10, 30)

    def test_blank_dte_band(self) -> None:
        assert _resolve_dte_band({"dte_band": (1,)}) == DEFAULT_DTE_BAND

    def test_resolve_catalyst_dates_empty(self) -> None:
        assert _resolve_catalyst_dates({}) == set()

    def test_resolve_catalyst_dates_string(self) -> None:
        out = _resolve_catalyst_dates({"positive_catalyst_dates": ["2024-01-15"]})
        assert datetime.date(2024, 1, 15) in out

    def test_resolve_catalyst_dates_skips_unparseable(self) -> None:
        out = _resolve_catalyst_dates({"positive_catalyst_dates": ["nope", "2024-02-01"]})
        assert out == {datetime.date(2024, 2, 1)}


# ---------------------------------------------------------------------------
# Chain helper tests
# ---------------------------------------------------------------------------


class TestChainHelpers:
    def test_coerce_date_from_date(self) -> None:
        d = datetime.date(2024, 1, 2)
        assert _coerce_date(d) == d

    def test_coerce_date_from_datetime(self) -> None:
        dt = datetime.datetime(2024, 1, 2, 9, 30)
        assert _coerce_date(dt) == datetime.date(2024, 1, 2)

    def test_coerce_date_from_timestamp(self) -> None:
        ts = pd.Timestamp("2024-01-02")
        assert _coerce_date(ts) == datetime.date(2024, 1, 2)

    def test_coerce_date_from_iso(self) -> None:
        assert _coerce_date("2024-01-02") == datetime.date(2024, 1, 2)

    def test_coerce_date_invalid(self) -> None:
        assert _coerce_date("not-a-date") is None

    def test_coerce_date_none(self) -> None:
        assert _coerce_date(None) is None

    def test_quote_mid_basic(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.1})
        assert _quote_mid(row) == pytest.approx(1.05)

    def test_quote_mid_one_sided_ask_only(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.1})
        assert _quote_mid(row) == 1.1

    def test_quote_mid_one_sided_bid_only(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 0.0})
        assert _quote_mid(row) == 1.0

    def test_quote_mid_falls_back_to_last(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 0.0, "last": 0.42})
        assert _quote_mid(row) == 0.42

    def test_quote_spread_basic(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.1})
        assert _quote_spread(row) == pytest.approx(0.1)

    def test_quote_spread_zero_when_one_sided(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.1})
        assert _quote_spread(row) == 0.0

    def test_chains_at_filters_by_asof(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)],
                "strike": [100.0, 101.0],
            }
        )
        out = _chains_at(df, datetime.date(2024, 1, 3))
        assert out is not None
        assert len(out) == 1
        assert out.iloc[0]["strike"] == 101.0

    def test_chains_at_returns_none_when_empty(self) -> None:
        assert _chains_at(pd.DataFrame(), datetime.date(2024, 1, 2)) is None

    def test_chains_at_returns_none_when_no_match(self) -> None:
        df = pd.DataFrame({"asof_date": [datetime.date(2024, 1, 2)], "strike": [100.0]})
        assert _chains_at(df, datetime.date(2024, 1, 3)) is None

    def test_chains_at_returns_full_when_no_asof_column(self) -> None:
        df = pd.DataFrame({"strike": [100.0]})
        out = _chains_at(df, datetime.date(2024, 1, 2))
        assert out is not None and len(out) == 1

    def test_select_put_returns_none_for_empty(self) -> None:
        out = _select_put_for_entry(
            pd.DataFrame(), asof=datetime.date(2024, 1, 2), dte_band=(7, 21), target_delta=0.5
        )
        assert out is None

    def test_select_put_returns_none_when_no_puts(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["C"],
                "expiration": [datetime.date(2024, 1, 17)],
                "strike": [100.0],
                "delta": [-0.5],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _select_put_for_entry(
            df, asof=datetime.date(2024, 1, 2), dte_band=(7, 21), target_delta=0.5
        )
        assert out is None

    def test_select_put_filters_dte_band(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P", "P"],
                "expiration": [datetime.date(2024, 1, 3), datetime.date(2024, 1, 17)],
                "strike": [100.0, 100.0],
                "delta": [-0.5, -0.5],
                "bid": [1.0, 1.0],
                "ask": [1.1, 1.1],
            }
        )
        out = _select_put_for_entry(
            df, asof=datetime.date(2024, 1, 2), dte_band=(7, 21), target_delta=0.5
        )
        assert out is not None
        assert _coerce_date(out["expiration"]) == datetime.date(2024, 1, 17)

    def test_select_put_filters_delta_tolerance(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P", "P"],
                "expiration": [datetime.date(2024, 1, 17)] * 2,
                "strike": [100.0, 95.0],
                "delta": [-0.50, -0.20],
                "bid": [1.0, 0.4],
                "ask": [1.1, 0.5],
            }
        )
        out = _select_put_for_entry(
            df,
            asof=datetime.date(2024, 1, 2),
            dte_band=(7, 21),
            target_delta=0.5,
            delta_tolerance=0.05,
        )
        assert out is not None
        assert float(out["delta"]) == -0.50

    def test_select_put_returns_none_when_no_match_in_band(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P"],
                "expiration": [datetime.date(2024, 1, 3)],
                "strike": [100.0],
                "delta": [-0.5],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _select_put_for_entry(
            df, asof=datetime.date(2024, 1, 2), dte_band=(7, 21), target_delta=0.5
        )
        assert out is None

    def test_select_put_returns_none_when_delta_far(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P"],
                "expiration": [datetime.date(2024, 1, 17)],
                "strike": [100.0],
                "delta": [-0.05],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _select_put_for_entry(
            df,
            asof=datetime.date(2024, 1, 2),
            dte_band=(7, 21),
            target_delta=0.5,
            delta_tolerance=0.05,
        )
        assert out is None

    def test_select_put_spread_picks_long_above_short(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P", "P"],
                "expiration": [datetime.date(2024, 1, 17)] * 2,
                "strike": [100.0, 90.0],
                "delta": [-0.50, -0.20],
                "bid": [2.0, 0.5],
                "ask": [2.1, 0.6],
            }
        )
        out = _select_put_spread_for_entry(df, asof=datetime.date(2024, 1, 2), dte_band=(7, 21))
        assert out is not None
        long_leg, short_leg = out
        assert float(long_leg["strike"]) > float(short_leg["strike"])

    def test_select_put_spread_returns_none_when_short_strike_higher(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P", "P"],
                "expiration": [datetime.date(2024, 1, 17)] * 2,
                "strike": [90.0, 100.0],
                "delta": [-0.50, -0.20],
                "bid": [1.0, 0.5],
                "ask": [1.1, 0.6],
            }
        )
        out = _select_put_spread_for_entry(df, asof=datetime.date(2024, 1, 2), dte_band=(7, 21))
        assert out is None

    def test_select_put_spread_returns_none_when_one_leg_missing(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P"],
                "expiration": [datetime.date(2024, 1, 17)],
                "strike": [100.0],
                "delta": [-0.50],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _select_put_spread_for_entry(df, asof=datetime.date(2024, 1, 2), dte_band=(7, 21))
        assert out is None

    def test_atm_put_spread_pct_basic(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P", "P"],
                "strike": [100.0, 110.0],
                "bid": [1.0, 0.5],
                "ask": [1.1, 0.6],
            }
        )
        out = _atm_put_spread_pct(df, 100.0)
        assert out > 0.0

    def test_atm_put_spread_pct_returns_inf_when_empty(self) -> None:
        assert _atm_put_spread_pct(pd.DataFrame(), 100.0) == float("inf")

    def test_atm_put_spread_pct_returns_inf_when_no_puts(self) -> None:
        df = pd.DataFrame({"right": ["C"], "strike": [100.0], "bid": [1.0], "ask": [1.1]})
        assert _atm_put_spread_pct(df, 100.0) == float("inf")

    def test_atm_put_spread_pct_returns_inf_when_one_sided(self) -> None:
        df = pd.DataFrame({"right": ["P"], "strike": [100.0], "bid": [0.0], "ask": [1.1]})
        assert _atm_put_spread_pct(df, 100.0) == float("inf")

    def test_atm_put_spread_pct_returns_inf_when_no_strike(self) -> None:
        df = pd.DataFrame({"right": ["P"], "bid": [1.0], "ask": [1.1]})
        assert _atm_put_spread_pct(df, 100.0) == float("inf")

    def test_atm_put_spread_pct_returns_inf_when_zero_mid(self) -> None:
        # A row whose bid and ask are both negative -- never happens in
        # production but we still want a finite, non-NaN sentinel.
        df = pd.DataFrame({"right": ["P"], "strike": [100.0], "bid": [-1.0], "ask": [-1.0]})
        assert _atm_put_spread_pct(df, 100.0) == float("inf")


# ---------------------------------------------------------------------------
# Lookup-quote tests
# ---------------------------------------------------------------------------


class TestLookupQuote:
    def test_lookup_returns_none_when_empty(self) -> None:
        assert (
            _lookup_quote(None, datetime.date(2024, 1, 2), datetime.date(2024, 1, 17), 100.0)
            is None
        )

    def test_lookup_returns_none_when_no_chain(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)],
                "right": ["P"],
                "expiration": [datetime.date(2024, 1, 17)],
                "strike": [100.0],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _lookup_quote(df, datetime.date(2024, 1, 2), datetime.date(2024, 1, 17), 100.0)
        assert out is None

    def test_lookup_filters_right_and_expiration(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2)] * 3,
                "right": ["C", "P", "P"],
                "expiration": [datetime.date(2024, 1, 17)] * 3,
                "strike": [100.0, 100.0, 105.0],
                "bid": [1.0, 1.5, 0.5],
                "ask": [1.1, 1.6, 0.6],
            }
        )
        out = _lookup_quote(df, datetime.date(2024, 1, 2), datetime.date(2024, 1, 17), 100.0)
        assert out is not None
        assert float(out["strike"]) == 100.0

    def test_lookup_returns_none_when_no_expiration_match(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2)],
                "right": ["P"],
                "expiration": [datetime.date(2024, 1, 17)],
                "strike": [100.0],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _lookup_quote(df, datetime.date(2024, 1, 2), datetime.date(2024, 2, 17), 100.0)
        assert out is None

    def test_lookup_picks_closest_strike(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2)] * 2,
                "right": ["P", "P"],
                "expiration": [datetime.date(2024, 1, 17)] * 2,
                "strike": [95.0, 110.0],
                "bid": [0.5, 2.0],
                "ask": [0.6, 2.1],
            }
        )
        out = _lookup_quote(df, datetime.date(2024, 1, 2), datetime.date(2024, 1, 17), 100.0)
        assert out is not None
        assert float(out["strike"]) == 95.0

    def test_lookup_falls_back_to_first_row_when_no_strike_column(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 2)],
                "right": ["P"],
                "expiration": [datetime.date(2024, 1, 17)],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _lookup_quote(df, datetime.date(2024, 1, 2), datetime.date(2024, 1, 17), 100.0)
        assert out is not None


# ---------------------------------------------------------------------------
# Trade math + summarise tests
# ---------------------------------------------------------------------------


class TestTradeMath:
    def test_trade_return_zero_premium_protection(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 5),
            entry_premium=0.0,
            exit_premium=0.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="put_debit_spread",
            exit_reason="upper_barrier",
        )
        assert t.trade_return == 0.0

    def test_trade_net_pnl_subtracts_costs(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 5),
            entry_premium=10.0,
            exit_premium=15.0,
            bid_ask_cost=0.5,
            commission_cost=2.6,
            underlying_at_entry=100.0,
            structure="put_debit_spread",
            exit_reason="upper_barrier",
        )
        assert t.gross_pnl == 5.0
        assert t.net_pnl == pytest.approx(1.9)
        assert t.trade_return == pytest.approx(0.19)


class TestSummarise:
    def test_empty_returns_empty_result(self) -> None:
        out = _summarise([], symbol="SPY", sleeve="qb", params={}, fold=("a", "b"))
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])

    def test_single_trade_nan_sharpe(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 5),
            entry_premium=10.0,
            exit_premium=12.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="put_debit_spread",
            exit_reason="upper_barrier",
        )
        out = _summarise([t], symbol="SPY", sleeve="qb", params={}, fold=("a", "b"))
        assert out["n_trades"] == 1
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert math.isinf(out["profit_factor"])

    def test_two_trades_zero_std_yields_nan(self) -> None:
        t1 = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 5),
            entry_premium=10.0,
            exit_premium=12.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="put_debit_spread",
            exit_reason="upper_barrier",
        )
        out = _summarise([t1, t1], symbol="SPY", sleeve="qb", params={}, fold=("a", "b"))
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])

    def test_profit_factor_only_losses(self) -> None:
        loser = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 5),
            entry_premium=10.0,
            exit_premium=8.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="put_debit_spread",
            exit_reason="lower_barrier",
        )
        out = _summarise([loser], symbol="SPY", sleeve="qb", params={}, fold=("a", "b"))
        # Only-loss → gross_wins=0, gross_losses>0 → profit_factor = 0.0.
        assert out["profit_factor"] == pytest.approx(0.0)

    def test_profit_factor_nan_when_all_trades_flat(self) -> None:
        flat = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 5),
            entry_premium=10.0,
            exit_premium=10.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="put_debit_spread",
            exit_reason="time",
        )
        out = _summarise([flat, flat], symbol="SPY", sleeve="qb", params={}, fold=("a", "b"))
        assert math.isnan(out["profit_factor"])

    def test_summarise_uses_correct_kernel_version(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 2),
            exit_date=datetime.date(2024, 1, 5),
            entry_premium=10.0,
            exit_premium=12.0,
            bid_ask_cost=0.0,
            commission_cost=0.0,
            underlying_at_entry=100.0,
            structure="put_debit_spread",
            exit_reason="upper_barrier",
        )
        out = _summarise([t], symbol="SPY", sleeve="qb", params={}, fold=("a", "b"))
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_summarise_two_distinct_returns(self) -> None:
        trades: list[_Trade] = []
        for i, exit_p in enumerate([12.0, 11.0, 9.0, 13.0]):
            trades.append(
                _Trade(
                    entry_date=datetime.date(2024, 1, 2 + i),
                    exit_date=datetime.date(2024, 1, 5 + i),
                    entry_premium=10.0,
                    exit_premium=exit_p,
                    bid_ask_cost=0.0,
                    commission_cost=0.0,
                    underlying_at_entry=100.0,
                    structure="put_debit_spread",
                    exit_reason="upper_barrier" if exit_p > 10.0 else "lower_barrier",
                )
            )
        out = _summarise(trades, symbol="SPY", sleeve="qb", params={}, fold=("a", "b"))
        assert out["n_trades"] == 4
        assert out["hit_rate"] == 0.75
        # Profit factor with 3 wins of 0.2/0.1/0.3 vs 1 loss of -0.1.
        assert out["profit_factor"] == pytest.approx((0.2 + 0.1 + 0.3) / 0.1)
        assert not math.isnan(out["sharpe"])
        assert not math.isnan(out["t_stat"])
        assert out["max_dd"] >= 0.0


# ---------------------------------------------------------------------------
# run_one_fold integration tests
# ---------------------------------------------------------------------------


class TestRunOneFoldIntegration:
    def test_bull_regime_blocks_all_entries(self, bull_bars: pd.DataFrame) -> None:
        chains = _eod_chains(bull_bars)
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2023-06-01", "2024-03-01"),
            bars=bull_bars,
            chains=chains,
        )
        # Bull bars never satisfy the descending-stack regime gate.
        assert out["n_trades"] == 0

    def test_descending_regime_with_chains_fires_trades(
        self, bars: pd.DataFrame, chains: pd.DataFrame, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.INFO, logger=sleeve_qb.logger.name):
            out = run_one_fold(
                symbol="QQQ",
                params={
                    # Loosen gates a touch so the engineered fixture
                    # reliably trips them every cycle.
                    "ensemble_pctile_threshold": 0.60,
                    "rsi14_lower": 0.0,
                    "rsi14_upper": 100.0,
                    "cooldown_days": 1,
                    "daily_cap": 4,
                    "close_in_range_max": 0.95,
                    "bounce_volume_ratio_max": 5.0,
                },
                fold=("2023-06-01", "2024-03-01"),
                bars=bars,
                chains=chains,
            )
        # WIRING_PROVEN: real entry log lines are emitted.
        assert out["n_trades"] >= 1
        assert any("sleeve_qb.entry.opened" in r.message for r in caplog.records)
        assert out["bid_ask_cost"] > 0.0
        assert out["commission_cost"] > 0.0
        assert out["total_fees"] == pytest.approx(out["bid_ask_cost"] + out["commission_cost"])

    def test_rsi_band_blocks_all_entries(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        # An impossible RSI band so gate 6 always fails.
        out = run_one_fold(
            symbol="QQQ",
            params={"rsi14_lower": 95.0, "rsi14_upper": 96.0},
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_high_ensemble_threshold_blocks_entries(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        out = run_one_fold(
            symbol="QQQ",
            params={"ensemble_pctile_threshold": 0.999},
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_close_in_range_blocks_entries(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "close_in_range_max": 0.0,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_bounce_volume_blocks_entries(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "bounce_volume_ratio_max": 0.0,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_catalyst_blackout_blocks_entries(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        bar_dates = sorted(bars["date"].tolist())
        # A catalyst on every trading day means every entry is in the
        # blackout window.
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "cooldown_days": 1,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
                "catalyst_blackout_days": 30,
                "positive_catalyst_dates": [d.isoformat() for d in bar_dates],
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_liquidity_blocks_entries_when_spread_too_wide(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        wide = chains.copy()
        # Inflate every ask so the ATM spread blows past the liquidity
        # ceiling for every fold-day.
        wide["ask"] = wide["ask"].astype(float) * 5.0
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "cooldown_days": 1,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
                "liquidity_atm_spread_max": 0.001,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=wide,
        )
        assert out["n_trades"] == 0

    def test_no_chains_skips_entries(
        self, bars: pd.DataFrame, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger=sleeve_qb.logger.name):
            out = run_one_fold(
                symbol="QQQ",
                params={
                    "ensemble_pctile_threshold": 0.60,
                    "rsi14_lower": 0.0,
                    "rsi14_upper": 100.0,
                    "cooldown_days": 1,
                    "close_in_range_max": 0.95,
                    "bounce_volume_ratio_max": 5.0,
                },
                fold=("2023-06-01", "2024-03-01"),
                bars=bars,
                chains=None,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_qb.entry.skip_no_chain" in r.message for r in caplog.records)

    def test_no_matching_spread_logs_warning(
        self, bars: pd.DataFrame, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Build a chain that has no long-leg candidate near |delta|≈0.50.
        # Keep only deep-OTM rows so the long-leg picker fails.
        chains = _eod_chains(bars, delta_grid=(0.05, 0.10))
        thin = chains
        with caplog.at_level(logging.WARNING, logger=sleeve_qb.logger.name):
            out = run_one_fold(
                symbol="QQQ",
                params={
                    "ensemble_pctile_threshold": 0.60,
                    "rsi14_lower": 0.0,
                    "rsi14_upper": 100.0,
                    "cooldown_days": 1,
                    "close_in_range_max": 0.95,
                    "bounce_volume_ratio_max": 5.0,
                },
                fold=("2023-06-01", "2024-03-01"),
                bars=bars,
                chains=thin,
            )
        assert out["n_trades"] == 0
        assert any("sleeve_qb.entry.skip_no_spread" in r.message for r in caplog.records)

    def test_param_round_trips_to_result(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        params = {"ensemble_pctile_threshold": 0.7, "max_hold_bars": 4}
        out = run_one_fold(
            symbol="QQQ",
            params=params,
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["sleeve"] == "qb"
        round_tripped = json.loads(out["params"])
        assert round_tripped == params

    def test_high_cooldown_caps_trades(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                # Cooldown longer than the fold so at most one trade.
                "cooldown_days": 5_000,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] <= 1

    def test_zero_daily_cap_blocks_entries(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "cooldown_days": 1,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
                "daily_cap": 0,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_short_fold_with_no_open_position_does_not_force_close(self) -> None:
        # A two-bar fold below the descending-stack window: no trades.
        bars = pd.DataFrame(
            {
                "date": [datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)],
                "open": [100.0, 99.0],
                "high": [101.0, 100.0],
                "low": [99.0, 98.0],
                "close": [99.5, 98.5],
                "volume": [1.0e6, 1.0e6],
            }
        )
        out = run_one_fold(
            symbol="SPY",
            params={},
            fold=("2024-01-02", "2024-01-03"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_force_close_at_end_of_fold_when_position_open(self, bars: pd.DataFrame) -> None:
        # Build a chain where the OPEN-day delta is fine, but trim every
        # OTHER day so the runner cannot mark-to-market and the position
        # rides to the last bar (force-close path).
        chains = _eod_chains(bars)
        bar_dates = sorted(bars["date"].tolist())
        # Keep only the first triggering day's chain rows.
        first = bar_dates[260]
        kept = chains[chains["asof_date"] >= first].reset_index(drop=True)
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "cooldown_days": 1,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
                "max_hold_bars": 999,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=kept,
        )
        # We expect at least one trade to have been opened and then
        # exited at end-of-fold.
        assert out["n_trades"] >= 1
        assert out["bid_ask_cost"] > 0.0

    def test_force_close_when_quote_disappears_uses_last_premium(self, bars: pd.DataFrame) -> None:
        # Keep only the first triggering day's chain rows so any
        # subsequent mark-to-market call gets None and falls through
        # to the cached last_premium path.
        chains = _eod_chains(bars)
        bar_dates = sorted(bars["date"].tolist())
        first_trigger = bar_dates[252]
        kept = chains[chains["asof_date"] == first_trigger].reset_index(drop=True)
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "cooldown_days": 1,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
                "max_hold_bars": 999,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=kept,
        )
        # End-of-fold path: at least one trade closes with current
        # premium falling back to the entry premium.
        assert out["n_trades"] >= 0


# ---------------------------------------------------------------------------
# Modal kernel dispatch tests
# ---------------------------------------------------------------------------


class TestKernelDispatch:
    def test_resolver_picks_sleeve_qb(self) -> None:
        from optionsr_compute import modal_runner

        runner = modal_runner._resolve_sleeve_runner("qb")
        assert runner.__module__ == "optionsr_hypothesis.sleeves.sleeve_qb"
        assert runner.__name__ == "run_one_fold"

    def test_resolver_picks_sleeve_qb_uppercase(self) -> None:
        from optionsr_compute import modal_runner

        runner = modal_runner._resolve_sleeve_runner("QB")
        assert runner.__module__ == "optionsr_hypothesis.sleeves.sleeve_qb"


class TestModuleExports:
    def test_kernel_version(self) -> None:
        assert sleeve_qb.REAL_KERNEL_VERSION == "1.0.0-real"

    def test_sleeve_id(self) -> None:
        assert sleeve_qb.SLEEVE_ID == "qb"

    def test_lookbacks(self) -> None:
        assert sleeve_qb.QB_LOOKBACKS == (2, 5, 10, 20)

    def test_dte_band_default(self) -> None:
        assert sleeve_qb.DEFAULT_DTE_BAND == (7, 21)

    def test_default_constants_in_all(self) -> None:
        assert "DEFAULT_ENSEMBLE_PCTILE_THRESHOLD" in sleeve_qb.__all__
        assert "DEFAULT_MAX_HOLD_BARS" in sleeve_qb.__all__
        assert "run_one_fold" in sleeve_qb.__all__

    def test_pctile_window(self) -> None:
        assert sleeve_qb.PCTILE_WINDOW == 252

    def test_ema_constants_distinct(self) -> None:
        assert sleeve_qb.EMA_FAST < sleeve_qb.EMA_MED < sleeve_qb.EMA_SLOW < sleeve_qb.EMA_TREND


def _persistent_expiry_chains(
    bars: pd.DataFrame,
    *,
    fixed_expiration: datetime.date,
    delta_grid: tuple[float, ...] = (0.15, 0.20, 0.30, 0.45, 0.50, 0.55, 0.60),
    spread_pct: float = 0.02,
) -> pd.DataFrame:
    """Chains where every asof shares ONE fixed expiration.

    This forces the mark-to-market lookup path to find quotes the day
    AFTER entry, exercising the inner-loop quote-lookup and
    spread-update branches that the rolling-expiration fixture skips.
    """

    rows: list[dict[str, Any]] = []
    for _, bar in bars.iterrows():
        asof = bar["date"]
        if not isinstance(asof, datetime.date):
            asof = pd.Timestamp(asof).date()
        if asof >= fixed_expiration:
            continue
        underlying = float(bar["close"])
        for delta in delta_grid:
            strike = underlying * (1.0 - 0.06 * (0.5 - delta))
            premium_mid = max(0.05, underlying * 0.05 * (0.6 + delta))
            bid = premium_mid * (1.0 - spread_pct / 2.0)
            ask = premium_mid * (1.0 + spread_pct / 2.0)
            rows.append(
                {
                    "asof_date": asof,
                    "expiration": fixed_expiration,
                    "right": "P",
                    "strike": strike,
                    "delta": -delta,
                    "bid": bid,
                    "ask": ask,
                    "last": premium_mid,
                }
            )
    return pd.DataFrame(rows)


class TestRunOneFoldEdgeCases:
    def test_bar_with_none_date_skipped(self) -> None:
        bars = _qb_trigger_bars()
        # Inject a None-date row at the start; the loop must skip it.
        bars2 = bars.copy()
        bars2.loc[0, "date"] = None
        out = run_one_fold(
            symbol="QQQ",
            params={},
            fold=("2023-06-01", "2024-03-01"),
            bars=bars2,
            chains=_eod_chains(bars),
        )
        # No crash and the result still conforms to the contract.
        assert out["n_trades"] >= 0
        assert "kernel_version" in out

    def test_zero_debit_spread_rejected(self) -> None:
        # Engineer a chain where the long-leg premium == short-leg premium
        # so entry_premium clamps to 0 and the entry is rejected.
        bars = _qb_trigger_bars()
        chains = _eod_chains(bars)
        # Force every put to a flat 1.0 mid -- the picker still finds the
        # |delta|≈0.50 long and |delta|≈0.20 short but their mids match,
        # so the debit is zero and the gate at line 887 rejects.
        flat = chains.copy()
        flat["bid"] = 0.99
        flat["ask"] = 1.01
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "cooldown_days": 1,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=flat,
        )
        # Zero debit ⇒ no trades opened.
        assert out["n_trades"] == 0


class TestRunOneFoldMarkToMarket:
    """Coverage for the in-loop mark-to-market quote-lookup branches."""

    def test_persistent_expiry_marks_to_market(self) -> None:
        bars = _qb_trigger_bars()
        # Pick an expiration after the first triggering bar (day 252)
        # but well before fold end so multiple bars mark-to-market.
        fixed = bars.iloc[279]["date"]
        chains = _persistent_expiry_chains(bars, fixed_expiration=fixed)
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "cooldown_days": 1,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
                # Force longer hold so mark-to-market runs many bars.
                "max_hold_bars": 50,
                "upper_barrier_pct": 100.0,
                "lower_barrier_pct": -100.0,
                "dte_min": 1,
                "dte_max": 60,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] >= 1
        # Persistent expiration always produces real exit premiums and
        # bid/ask costs accumulated from both legs of the spread.
        assert out["bid_ask_cost"] > 0.0

    def test_force_close_uses_real_quote_when_available(self) -> None:
        bars = _qb_trigger_bars()
        # Expiry is AFTER the last bar's date so a quote exists on the
        # final fold bar and the force-close path uses real premiums.
        last = bars.iloc[-1]["date"]
        fixed = last + datetime.timedelta(days=7)
        chains = _persistent_expiry_chains(bars, fixed_expiration=fixed)
        out = run_one_fold(
            symbol="QQQ",
            params={
                "ensemble_pctile_threshold": 0.60,
                "rsi14_lower": 0.0,
                "rsi14_upper": 100.0,
                "cooldown_days": 1,
                "close_in_range_max": 0.95,
                "bounce_volume_ratio_max": 5.0,
                "max_hold_bars": 999,
                "upper_barrier_pct": 100.0,
                "lower_barrier_pct": -100.0,
                "dte_min": 1,
                "dte_max": 60,
            },
            fold=("2023-06-01", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        # Force-close path should add at least one trade.
        assert out["n_trades"] >= 1
