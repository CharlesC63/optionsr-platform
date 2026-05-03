"""Tests for Sleeve B4 real-kernel ``run_one_fold`` (post-capitulation rebound fade).

Coverage targets:

* indicator helpers (rebound_strength, prior_drawdown_depth, rsi,
  rsi_overbought_score, vix_normalization_score, drawdown_recovery_pct,
  winsorize, rescale)
* per-lookback scoring + ensemble aggregation + agreement count
* triple-barrier exit decisions (upper / lower / time / signal_decay)
* put leg + put-debit-spread selection helpers
* every entry-side gate (earnings, ensemble, agreement, RSI, recovery,
  cooldown, daily cap)
* result-dict shape conformance to the kernel contract
* zero-trade folds (empty bars, missing close)
* missing chain robustness
* dispatch via ``optionsr_compute.modal_runner._resolve_sleeve_runner``
"""

from __future__ import annotations

import datetime
import json
import math
from typing import Any

import numpy as np
import pandas as pd
import pytest
from optionsr_hypothesis.sleeves import sleeve_b4
from optionsr_hypothesis.sleeves.sleeve_b4 import (
    B4_COMPONENT_KEYS,
    B4_LOOKBACKS,
    DEFAULT_DECAY_BAR_COUNT,
    DEFAULT_DECAY_THRESHOLD,
    DEFAULT_MAX_HOLD_BARS,
    DEFAULT_UPPER_BARRIER_PCT,
    REAL_KERNEL_VERSION,
    _agreement_count,
    _atm_spread_pct,
    _chains_at,
    _coerce_date,
    _decide_exit,
    _drawdown_recovery_pct,
    _empty_result,
    _ensemble_from_per_lookback,
    _lookup_quote,
    _per_lookback_score,
    _prior_drawdown_depth,
    _quote_mid,
    _quote_spread,
    _rebound_strength,
    _rescale_to_b4_score,
    _resolve_drop_components,
    _resolve_lookbacks,
    _resolve_vix_series,
    _rsi,
    _rsi_overbought_score,
    _select_put_for_entry,
    _select_put_spread_for_entry,
    _summarise,
    _Trade,
    _vix_normalization_score,
    _winsorize,
    run_one_fold,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _rebound_bars(n: int = 200, seed: int = 11) -> pd.DataFrame:
    """Bars that drop ~25% over 80 bars, then rebound ~60% of that drop.

    This synthesises the post-capitulation-rebound regime that B4 fades:
    a deep prior drawdown (drives prior_drawdown_depth high), followed
    by a sharp, mostly-uninterrupted rally (drives rebound_strength,
    drawdown_recovery, and RSI overbought).
    """

    rng = np.random.default_rng(seed)
    base = 100.0
    pre_n = max(1, n // 5)
    crash_n = max(1, (n - pre_n) // 3)
    rebound_n = n - pre_n - crash_n
    pre = np.cumsum(rng.normal(0.0, 0.005, size=pre_n))
    crash = np.linspace(0.0, -0.30, num=crash_n) + rng.normal(0.0, 0.004, size=crash_n)
    rebound = np.linspace(0.0, 0.20, num=rebound_n) + rng.normal(0.0, 0.004, size=rebound_n)
    crash_offset = pre[-1]
    rebound_offset = crash_offset + crash[-1]
    rets = np.concatenate([pre, crash + crash_offset, rebound + rebound_offset])
    close = base * np.exp(rets)
    high = close * (1.0 + np.abs(rng.normal(0.0, 0.003, size=n)))
    low = close * (1.0 - np.abs(rng.normal(0.0, 0.003, size=n)))
    open_px = np.concatenate([[base], close[:-1]])
    volume = rng.integers(800_000, 1_400_000, size=n).astype(float)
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


def _flat_bars(n: int = 60) -> pd.DataFrame:
    """No drawdown, no rebound -- gates should never fire."""

    base = 100.0
    close = np.full(n, base)
    start = datetime.date(2024, 1, 2)
    dates = [start + datetime.timedelta(days=i) for i in range(n)]
    return pd.DataFrame(
        {
            "date": dates,
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": np.full(n, 1_000_000.0),
        }
    )


def _put_chains(
    bars: pd.DataFrame,
    *,
    dte_choices: tuple[int, ...] = (21, 28),
    spread_pct: float = 0.02,
    monotonic: bool = True,
) -> pd.DataFrame:
    """Synthesize an EOD put chain.

    For puts: as we move higher above ATM, |delta| -> 0; as we move
    lower (deeper ITM), |delta| -> 1. So delta=0.45 long is *higher*
    strike (closer to ATM), delta=0.20 short is *lower* strike (further
    OTM). With ``monotonic=True`` the long-leg premium > short-leg
    premium so put-debit spread debit is positive.
    """

    rows: list[dict[str, Any]] = []
    deltas = (0.20, 0.30, 0.45)
    for _, bar in bars.iterrows():
        asof = bar["date"]
        if not isinstance(asof, datetime.date):
            asof = pd.Timestamp(asof).date()
        underlying = float(bar["close"])
        for dte in dte_choices:
            expiration = asof + datetime.timedelta(days=int(dte))
            for d in deltas:
                # Higher delta (0.45) -> closer to ATM -> higher strike for puts.
                strike = underlying * (1.0 - 0.05 * (0.5 - d))
                if monotonic:
                    # 0.45 -> larger premium, 0.20 -> smaller premium.
                    premium_mid = max(0.05, underlying * (0.02 + 0.06 * d))
                else:
                    premium_mid = max(0.05, underlying * 0.05 * (1.1 - d))
                bid = premium_mid * (1.0 - spread_pct / 2.0)
                ask = premium_mid * (1.0 + spread_pct / 2.0)
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": expiration,
                        "right": "P",
                        "strike": strike,
                        "delta": -d,  # puts have negative deltas
                        "bid": bid,
                        "ask": ask,
                        "last": premium_mid,
                    }
                )
    return pd.DataFrame(rows)


@pytest.fixture
def bars() -> pd.DataFrame:
    return _rebound_bars()


@pytest.fixture
def chains(bars: pd.DataFrame) -> pd.DataFrame:
    return _put_chains(bars)


def _fire_params(bars: pd.DataFrame, **overrides: Any) -> dict[str, Any]:
    """Permissive params that drive a B4 entry on the rebound fixture.

    Lowers ensemble threshold, supplies a falling VIX series (so
    vix_normalization saturates near 1.0), and relaxes the per-lookback
    agreement floor so the rebound fixture clears every gate.
    """

    idx = pd.to_datetime(bars["date"])
    vix = pd.Series(np.linspace(35.0, 14.0, num=len(bars)), index=idx)
    base: dict[str, Any] = {
        "ensemble_score_threshold": 8.0,
        "per_lookback_agreement_floor": 8.0,
        "per_lookback_agreement_count_min": 1,
        "vix_series": vix,
        "rsi_overbought_floor": 60.0,
        "drawdown_recovery_floor": 0.30,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Indicator tests
# ---------------------------------------------------------------------------


class TestIndicators:
    def test_rebound_strength_at_low_is_zero(self) -> None:
        s = pd.Series([100.0, 95.0, 90.0, 85.0, 80.0])
        out = _rebound_strength(s, 5)
        # at the rolling min, rebound = 0.
        assert out.iloc[-1] == pytest.approx(0.0)

    def test_rebound_strength_after_bounce(self) -> None:
        s = pd.Series([100.0, 95.0, 90.0, 85.0, 80.0, 90.0])
        out = _rebound_strength(s, 5)
        # last close = 90, rolling min over 5 bars = 80, rebound = 12.5%.
        # Rescaled by /0.15 -> 0.833...
        assert out.iloc[-1] == pytest.approx(0.125 / 0.15, rel=1e-3)

    def test_rebound_strength_handles_zero_min(self) -> None:
        s = pd.Series([0.0, 0.0, 1.0, 2.0])
        out = _rebound_strength(s, 4)
        # rolling_min=0, divide by zero replaced with NaN -> fillna(0).
        assert all(np.isfinite(out.values))

    def test_prior_drawdown_depth_basic(self) -> None:
        s = pd.Series([100.0, 105.0, 110.0, 90.0, 80.0])
        out = _prior_drawdown_depth(s, 5)
        # max=110, min=80 -> dd=|(80-110)/110| = 0.2727... -> /0.25 -> 1.09 -> clipped to 1.0
        assert out.iloc[-1] == pytest.approx(1.0)

    def test_prior_drawdown_depth_handles_zero_max(self) -> None:
        s = pd.Series([0.0, 0.0, 0.0])
        out = _prior_drawdown_depth(s, 3)
        assert all(np.isfinite(out.values))

    def test_rsi_neutral_for_constant(self) -> None:
        s = pd.Series([100.0] * 30)
        rsi = _rsi(s, 14)
        # constant series -> avg_gain = avg_loss = 0 -> rs = NaN -> 50.
        assert rsi.iloc[-1] == pytest.approx(50.0)

    def test_rsi_high_for_uptrend(self) -> None:
        s = pd.Series(np.linspace(100.0, 200.0, num=40))
        rsi = _rsi(s, 14)
        # All up closes -> RSI saturates near 100.
        assert rsi.iloc[-1] >= 90.0

    def test_rsi_low_for_downtrend(self) -> None:
        s = pd.Series(np.linspace(100.0, 50.0, num=40))
        rsi = _rsi(s, 14)
        assert rsi.iloc[-1] <= 10.0

    def test_rsi_overbought_score_at_50_is_zero(self) -> None:
        s = pd.Series([100.0] * 30)
        score = _rsi_overbought_score(s, 14)
        # neutral RSI=50 -> score=0.
        assert score.iloc[-1] == pytest.approx(0.0)

    def test_rsi_overbought_score_uptrend_saturates(self) -> None:
        s = pd.Series(np.linspace(100.0, 200.0, num=40))
        score = _rsi_overbought_score(s, 14)
        assert score.iloc[-1] == pytest.approx(1.0, abs=0.05)

    def test_vix_normalization_score_at_low(self) -> None:
        v = pd.Series([10.0, 20.0, 30.0, 25.0, 15.0, 10.0])
        score = _vix_normalization_score(v, lookback=6)
        # current VIX = 10 = rolling min -> pos = 0 -> score = 1.0
        assert score.iloc[-1] == pytest.approx(1.0, abs=0.01)

    def test_vix_normalization_score_at_high(self) -> None:
        v = pd.Series([10.0, 15.0, 20.0, 25.0, 30.0])
        score = _vix_normalization_score(v, lookback=5)
        # current at rolling max -> pos = 1 -> score = 0.
        assert score.iloc[-1] == pytest.approx(0.0, abs=0.05)

    def test_vix_normalization_score_zero_span(self) -> None:
        v = pd.Series([20.0] * 10)
        score = _vix_normalization_score(v, lookback=5)
        # span = 0 -> NaN -> fillna(0.5).
        assert score.iloc[-1] == pytest.approx(0.5)

    def test_drawdown_recovery_pct_at_low(self) -> None:
        s = pd.Series([100.0, 110.0, 120.0, 90.0, 80.0])
        out = _drawdown_recovery_pct(s, 5)
        # close=80, low=80, high=120 -> recovery=0.0.
        assert out.iloc[-1] == pytest.approx(0.0)

    def test_drawdown_recovery_pct_at_high(self) -> None:
        s = pd.Series([100.0, 110.0, 80.0, 90.0, 120.0])
        out = _drawdown_recovery_pct(s, 5)
        # close=120 = high -> recovery = 1.0.
        assert out.iloc[-1] == pytest.approx(1.0)

    def test_drawdown_recovery_pct_zero_span(self) -> None:
        s = pd.Series([100.0] * 10)
        out = _drawdown_recovery_pct(s, 5)
        # span = 0 -> NaN -> fillna(0).
        assert out.iloc[-1] == pytest.approx(0.0)

    def test_winsorize_clips_outliers(self) -> None:
        s = pd.Series([1.0, 2.0, 3.0, 4.0, 100.0])
        out = _winsorize(s, sigma=1.0)
        assert out.max() < 100.0

    def test_winsorize_handles_constant_series(self) -> None:
        s = pd.Series([5.0, 5.0, 5.0])
        out = _winsorize(s)
        # std=0 -> short-circuit to fillna(0).
        assert (out == 5.0).all()

    def test_winsorize_handles_empty(self) -> None:
        s = pd.Series([], dtype=float)
        out = _winsorize(s)
        assert out.empty

    def test_winsorize_handles_all_nan(self) -> None:
        s = pd.Series([np.nan, np.nan, np.nan])
        out = _winsorize(s)
        # std is NaN -> short-circuit fillna(0).
        assert (out == 0.0).all()


# ---------------------------------------------------------------------------
# Per-lookback / ensemble / agreement
# ---------------------------------------------------------------------------


class TestPerLookback:
    def test_per_lookback_score_in_range(self) -> None:
        bars = _rebound_bars()
        close = bars["close"].astype(float)
        vix = pd.Series([22.0] * len(close))
        score = _per_lookback_score(close=close, vix=vix, lookback=20)
        assert score.min() >= 0.0
        assert score.max() <= 20.0

    def test_per_lookback_score_drop_components(self) -> None:
        bars = _rebound_bars()
        close = bars["close"].astype(float)
        vix = pd.Series([22.0] * len(close))
        full = _per_lookback_score(close=close, vix=vix, lookback=20)
        dropped = _per_lookback_score(
            close=close,
            vix=vix,
            lookback=20,
            drop_components=frozenset({"rsi_overbought"}),
        )
        # different components -> different scores.
        assert not np.allclose(full.values, dropped.values)

    def test_per_lookback_score_drop_all(self) -> None:
        bars = _rebound_bars()
        close = bars["close"].astype(float)
        vix = pd.Series([22.0] * len(close))
        out = _per_lookback_score(
            close=close,
            vix=vix,
            lookback=20,
            drop_components=frozenset(B4_COMPONENT_KEYS),
        )
        # No components remaining -> zero series.
        assert (out == 0.0).all()

    def test_ensemble_from_per_lookback_means(self) -> None:
        df = pd.DataFrame(
            {
                10: [10.0, 12.0, 14.0],
                20: [12.0, 14.0, 16.0],
            }
        )
        out = _ensemble_from_per_lookback(df)
        assert out.iloc[0] == pytest.approx(11.0)
        assert out.iloc[2] == pytest.approx(15.0)

    def test_ensemble_from_per_lookback_empty(self) -> None:
        out = _ensemble_from_per_lookback(pd.DataFrame())
        assert out.empty

    def test_agreement_count_above_threshold(self) -> None:
        df = pd.DataFrame(
            {
                10: [10.0, 12.0, 14.0],
                20: [12.0, 13.0, 11.5],
                40: [9.0, 11.5, 12.0],
                60: [14.0, 11.0, 12.0],
            }
        )
        agr = _agreement_count(df, threshold=11.0)
        assert agr.iloc[0] == 2  # 12, 14
        assert agr.iloc[1] == 4

    def test_agreement_count_empty(self) -> None:
        agr = _agreement_count(pd.DataFrame(), threshold=10.0)
        assert agr.empty

    def test_rescale_to_b4_score_clips(self) -> None:
        s = pd.Series([0.5, 1.5, -0.1])
        out = _rescale_to_b4_score(s)
        assert out.iloc[0] == pytest.approx(10.0)
        assert out.iloc[1] == pytest.approx(20.0)
        assert out.iloc[2] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Triple-barrier exit
# ---------------------------------------------------------------------------


class TestTripleBarrier:
    def test_upper_barrier(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=0.45,
            current_b4_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out == "upper_barrier"

    def test_lower_barrier(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=-0.55,
            current_b4_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out == "lower_barrier"

    def test_time_barrier(self) -> None:
        out = _decide_exit(
            bars_since_entry=DEFAULT_MAX_HOLD_BARS,
            pnl_pct=0.0,
            current_b4_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out == "time_barrier"

    def test_signal_decay(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=0.0,
            current_b4_ensemble=8.0,
            bars_below_decay=DEFAULT_DECAY_BAR_COUNT,
        )
        assert out == "signal_decay"

    def test_no_exit(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=0.05,
            current_b4_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out is None

    def test_signal_decay_skipped_above_threshold(self) -> None:
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=0.0,
            current_b4_ensemble=DEFAULT_DECAY_THRESHOLD + 0.1,
            bars_below_decay=DEFAULT_DECAY_BAR_COUNT,
        )
        assert out is None

    def test_upper_takes_priority_over_lower(self) -> None:
        # not realisable but tests order of checks
        out = _decide_exit(
            bars_since_entry=3,
            pnl_pct=DEFAULT_UPPER_BARRIER_PCT,
            current_b4_ensemble=15.0,
            bars_below_decay=0,
        )
        assert out == "upper_barrier"


# ---------------------------------------------------------------------------
# Put leg / spread helpers
# ---------------------------------------------------------------------------


class TestChainHelpers:
    def test_chains_at_filters_by_date(self) -> None:
        bars = _rebound_bars(n=10)
        chains = _put_chains(bars)
        target = bars["date"].iloc[5]
        out = _chains_at(chains, target)
        assert out is not None
        assert (out["asof_date"] == target).all()

    def test_chains_at_returns_none_for_missing_date(self) -> None:
        bars = _rebound_bars(n=10)
        chains = _put_chains(bars)
        target = datetime.date(2030, 1, 1)
        out = _chains_at(chains, target)
        assert out is None

    def test_chains_at_no_asof_returns_all(self) -> None:
        df = pd.DataFrame({"strike": [100.0]})
        out = _chains_at(df, datetime.date.today())
        assert out is not None and len(out) == 1

    def test_chains_at_none_input(self) -> None:
        assert _chains_at(None, datetime.date.today()) is None

    def test_chains_at_empty(self) -> None:
        assert _chains_at(pd.DataFrame(), datetime.date.today()) is None

    def test_select_put_for_entry_picks_target_delta(self) -> None:
        bars = _rebound_bars(n=10)
        chains = _put_chains(bars)
        asof = bars["date"].iloc[5]
        chains_today = _chains_at(chains, asof)
        assert chains_today is not None
        leg = _select_put_for_entry(
            chains_today,
            asof=asof,
            dte_band=(21, 30),
            target_delta=0.45,
        )
        assert leg is not None
        assert abs(abs(leg["delta"]) - 0.45) <= 0.05

    def test_select_put_for_entry_filters_calls(self) -> None:
        # If only calls in the chain, returns None.
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)],
                "expiration": [datetime.date(2024, 1, 30)],
                "right": ["C"],
                "strike": [100.0],
                "delta": [0.45],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _select_put_for_entry(
            df, asof=datetime.date(2024, 1, 5), dte_band=(21, 30), target_delta=0.45
        )
        assert out is None

    def test_select_put_for_entry_empty(self) -> None:
        out = _select_put_for_entry(
            pd.DataFrame(),
            asof=datetime.date.today(),
            dte_band=(21, 30),
            target_delta=0.45,
        )
        assert out is None

    def test_select_put_for_entry_no_dte_match(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)],
                "expiration": [datetime.date(2024, 1, 6)],  # 1 DTE only
                "right": ["P"],
                "strike": [100.0],
                "delta": [-0.45],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _select_put_for_entry(
            df, asof=datetime.date(2024, 1, 5), dte_band=(21, 30), target_delta=0.45
        )
        assert out is None

    def test_select_put_for_entry_no_delta_match(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)],
                "expiration": [datetime.date(2024, 1, 30)],
                "right": ["P"],
                "strike": [100.0],
                "delta": [-0.05],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _select_put_for_entry(
            df, asof=datetime.date(2024, 1, 5), dte_band=(21, 30), target_delta=0.45
        )
        assert out is None

    def test_select_put_spread_for_entry_picks_two_legs(self) -> None:
        bars = _rebound_bars(n=10)
        chains = _put_chains(bars)
        asof = bars["date"].iloc[5]
        chains_today = _chains_at(chains, asof)
        assert chains_today is not None
        legs = _select_put_spread_for_entry(chains_today, asof=asof, dte_band=(21, 30))
        assert legs is not None
        long_leg, short_leg = legs
        # Long strike must be > short strike (debit positive).
        assert float(long_leg["strike"]) > float(short_leg["strike"])

    def test_select_put_spread_returns_none_when_long_leg_missing(self) -> None:
        # only short-delta puts present
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)] * 2,
                "expiration": [datetime.date(2024, 1, 28)] * 2,
                "right": ["P", "P"],
                "strike": [95.0, 90.0],
                "delta": [-0.20, -0.18],
                "bid": [1.0, 0.9],
                "ask": [1.1, 1.0],
            }
        )
        out = _select_put_spread_for_entry(df, asof=datetime.date(2024, 1, 5), dte_band=(21, 30))
        assert out is None

    def test_select_put_spread_returns_none_when_short_leg_missing(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)] * 2,
                "expiration": [datetime.date(2024, 1, 28)] * 2,
                "right": ["P", "P"],
                "strike": [100.0, 99.0],
                "delta": [-0.45, -0.43],
                "bid": [2.0, 1.9],
                "ask": [2.1, 2.0],
            }
        )
        out = _select_put_spread_for_entry(df, asof=datetime.date(2024, 1, 5), dte_band=(21, 30))
        assert out is None

    def test_select_put_spread_returns_none_when_strikes_inverted(self) -> None:
        # A degenerate chain where long strike <= short strike.
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)] * 2,
                "expiration": [datetime.date(2024, 1, 28)] * 2,
                "right": ["P", "P"],
                "strike": [90.0, 95.0],
                "delta": [-0.45, -0.20],
                "bid": [2.0, 0.4],
                "ask": [2.1, 0.5],
            }
        )
        # long_delta=0.45 -> strike=90, short_delta=0.20 -> strike=95.
        # long_strike (90) <= short_strike (95) -> reject.
        out = _select_put_spread_for_entry(df, asof=datetime.date(2024, 1, 5), dte_band=(21, 30))
        assert out is None

    def test_atm_spread_pct_typical(self) -> None:
        bars = _rebound_bars(n=10)
        chains = _put_chains(bars)
        asof = bars["date"].iloc[5]
        chains_today = _chains_at(chains, asof)
        assert chains_today is not None
        underlying = float(bars["close"].iloc[5])
        spread = _atm_spread_pct(chains_today, underlying)
        assert 0.0 <= spread < 0.10

    def test_atm_spread_pct_empty_chain(self) -> None:
        out = _atm_spread_pct(pd.DataFrame(), 100.0)
        assert math.isinf(out)

    def test_atm_spread_pct_no_strike_col(self) -> None:
        df = pd.DataFrame({"x": [1, 2]})
        out = _atm_spread_pct(df, 100.0)
        assert math.isinf(out)

    def test_atm_spread_pct_no_puts(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["C"],
                "strike": [100.0],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _atm_spread_pct(df, 100.0)
        assert math.isinf(out)

    def test_atm_spread_pct_zero_quote(self) -> None:
        df = pd.DataFrame(
            {
                "right": ["P"],
                "strike": [100.0],
                "bid": [0.0],
                "ask": [0.0],
            }
        )
        out = _atm_spread_pct(df, 100.0)
        assert math.isinf(out)

    def test_lookup_quote_finds_nearest_strike(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)] * 3,
                "expiration": [datetime.date(2024, 1, 28)] * 3,
                "right": ["P", "P", "P"],
                "strike": [95.0, 100.0, 105.0],
                "bid": [1.0, 2.0, 3.0],
                "ask": [1.1, 2.1, 3.1],
            }
        )
        out = _lookup_quote(
            df,
            datetime.date(2024, 1, 5),
            datetime.date(2024, 1, 28),
            101.0,
        )
        assert out is not None
        assert float(out["strike"]) == pytest.approx(100.0)

    def test_lookup_quote_none_when_no_chain(self) -> None:
        out = _lookup_quote(None, datetime.date.today(), datetime.date.today(), 100.0)
        assert out is None

    def test_lookup_quote_no_match_for_expiration(self) -> None:
        df = pd.DataFrame(
            {
                "asof_date": [datetime.date(2024, 1, 5)],
                "expiration": [datetime.date(2024, 1, 28)],
                "right": ["P"],
                "strike": [100.0],
                "bid": [1.0],
                "ask": [1.1],
            }
        )
        out = _lookup_quote(df, datetime.date(2024, 1, 5), datetime.date(2030, 1, 1), 100.0)
        assert out is None

    def test_quote_mid_typical(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.2})
        assert _quote_mid(row) == pytest.approx(1.1)

    def test_quote_mid_zero_quotes_falls_back_to_last(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 0.0, "last": 0.55})
        assert _quote_mid(row) == pytest.approx(0.55)

    def test_quote_mid_zero_ask(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 0.0})
        assert _quote_mid(row) == pytest.approx(1.0)

    def test_quote_mid_zero_bid(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.2})
        assert _quote_mid(row) == pytest.approx(1.2)

    def test_quote_spread_typical(self) -> None:
        row = pd.Series({"bid": 1.0, "ask": 1.2})
        assert _quote_spread(row) == pytest.approx(0.2)

    def test_quote_spread_zero(self) -> None:
        row = pd.Series({"bid": 0.0, "ask": 1.2})
        assert _quote_spread(row) == 0.0


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


class TestParamResolution:
    def test_resolve_lookbacks_default(self) -> None:
        assert _resolve_lookbacks({}) == B4_LOOKBACKS

    def test_resolve_lookbacks_explicit_list(self) -> None:
        out = _resolve_lookbacks({"lookbacks": [5, 10]})
        assert out == (5, 10)

    def test_resolve_lookbacks_empty_list_falls_back(self) -> None:
        out = _resolve_lookbacks({"lookbacks": []})
        assert out == B4_LOOKBACKS

    def test_resolve_drop_components(self) -> None:
        out = _resolve_drop_components({"drop_components": ["rsi_overbought"]})
        assert "rsi_overbought" in out

    def test_resolve_drop_components_default(self) -> None:
        out = _resolve_drop_components({})
        assert out == frozenset()

    def test_resolve_vix_series_explicit_series(self) -> None:
        dates = pd.Series([datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)])
        idx = pd.to_datetime([datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)])
        v = pd.Series([18.0, 25.0], index=idx)
        out = _resolve_vix_series({"vix_series": v}, dates)
        assert out.iloc[0] == pytest.approx(18.0)
        assert out.iloc[1] == pytest.approx(25.0)

    def test_resolve_vix_series_scalar(self) -> None:
        dates = pd.Series([datetime.date(2024, 1, 2)] * 3)
        out = _resolve_vix_series({"vix": 33.0}, dates)
        assert (out == 33.0).all()

    def test_resolve_vix_series_default(self) -> None:
        dates = pd.Series([datetime.date(2024, 1, 2)] * 2)
        out = _resolve_vix_series({}, dates)
        assert (out == 22.0).all()

    def test_resolve_vix_series_handles_indexerror(self) -> None:
        # Force an exception path inside the try by giving an invalid index type.
        dates = pd.Series([datetime.date(2024, 1, 2)] * 2)
        v = pd.Series([1.0])  # series with no datetime index
        out = _resolve_vix_series({"vix_series": v}, dates)
        # Should not raise; should fall back gracefully.
        assert len(out) == 2


# ---------------------------------------------------------------------------
# Summarise / empty result
# ---------------------------------------------------------------------------


class TestSummarise:
    def test_empty_result_shape(self) -> None:
        out = _empty_result("AAPL", "b4", {}, ("2024-01-02", "2024-03-01"))
        assert out["symbol"] == "AAPL"
        assert out["sleeve"] == "b4"
        assert out["n_trades"] == 0
        assert math.isnan(out["sharpe"])
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_empty_summarise(self) -> None:
        out = _summarise([], symbol="AAPL", sleeve="b4", params={}, fold=("a", "b"))
        assert out["n_trades"] == 0

    def test_summarise_one_trade(self) -> None:
        t = _Trade(
            entry_date=datetime.date(2024, 1, 5),
            exit_date=datetime.date(2024, 1, 10),
            entry_premium=2.0,
            exit_premium=3.0,
            bid_ask_cost=0.05,
            commission_cost=0.05,
            underlying_at_entry=100.0,
            structure="put_debit_spread",
            exit_reason="upper_barrier",
        )
        out = _summarise([t], symbol="X", sleeve="b4", params={}, fold=("a", "b"))
        assert out["n_trades"] == 1
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])
        assert out["hit_rate"] == 1.0

    def test_summarise_all_winners(self) -> None:
        ts = [
            _Trade(
                entry_date=datetime.date(2024, 1, 5),
                exit_date=datetime.date(2024, 1, 10),
                entry_premium=2.0,
                exit_premium=3.0,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="put_debit_spread",
                exit_reason="upper_barrier",
            ),
            _Trade(
                entry_date=datetime.date(2024, 2, 5),
                exit_date=datetime.date(2024, 2, 10),
                entry_premium=2.0,
                exit_premium=4.0,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="put_debit_spread",
                exit_reason="upper_barrier",
            ),
        ]
        out = _summarise(ts, symbol="X", sleeve="b4", params={}, fold=("a", "b"))
        assert math.isinf(out["profit_factor"])
        assert out["hit_rate"] == 1.0

    def test_summarise_all_losers(self) -> None:
        ts = [
            _Trade(
                entry_date=datetime.date(2024, 1, 5),
                exit_date=datetime.date(2024, 1, 10),
                entry_premium=2.0,
                exit_premium=1.0,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="put_debit_spread",
                exit_reason="lower_barrier",
            ),
            _Trade(
                entry_date=datetime.date(2024, 2, 5),
                exit_date=datetime.date(2024, 2, 10),
                entry_premium=2.0,
                exit_premium=0.5,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="put_debit_spread",
                exit_reason="lower_barrier",
            ),
        ]
        out = _summarise(ts, symbol="X", sleeve="b4", params={}, fold=("a", "b"))
        # All-losers: gross_wins=0, gross_losses>0 -> profit_factor = 0/loss = 0.
        assert out["profit_factor"] == 0.0
        assert out["hit_rate"] == 0.0

    def test_summarise_zero_entry_premium(self) -> None:
        # If trade_return = 0 due to zero entry premium, sharpe is NaN.
        ts = [
            _Trade(
                entry_date=datetime.date(2024, 1, 5),
                exit_date=datetime.date(2024, 1, 10),
                entry_premium=0.0,
                exit_premium=0.0,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="put_debit_spread",
                exit_reason="upper_barrier",
            ),
            _Trade(
                entry_date=datetime.date(2024, 1, 11),
                exit_date=datetime.date(2024, 1, 12),
                entry_premium=0.0,
                exit_premium=0.0,
                bid_ask_cost=0.0,
                commission_cost=0.0,
                underlying_at_entry=100.0,
                structure="put_debit_spread",
                exit_reason="upper_barrier",
            ),
        ]
        out = _summarise(ts, symbol="X", sleeve="b4", params={}, fold=("a", "b"))
        # Std=0 -> sharpe NaN, t_stat NaN.
        assert math.isnan(out["sharpe"])
        assert math.isnan(out["t_stat"])


# ---------------------------------------------------------------------------
# run_one_fold
# ---------------------------------------------------------------------------


class TestRunOneFold:
    def test_empty_bars(self) -> None:
        out = run_one_fold(
            symbol="AAPL",
            params={},
            fold=("2024-01-02", "2024-03-01"),
            bars=pd.DataFrame(),
            chains=None,
        )
        assert out["n_trades"] == 0
        assert out["kernel_version"] == REAL_KERNEL_VERSION

    def test_missing_close_column(self) -> None:
        df = pd.DataFrame({"date": [datetime.date(2024, 1, 2)]})
        out = run_one_fold(symbol="X", params={}, fold=("a", "b"), bars=df, chains=None)
        assert out["n_trades"] == 0

    def test_all_dates_invalid(self) -> None:
        df = pd.DataFrame({"date": ["nonsense"] * 3, "close": [100.0, 101.0, 102.0]})
        out = run_one_fold(symbol="X", params={}, fold=("a", "b"), bars=df, chains=None)
        assert out["n_trades"] == 0

    def test_flat_series_no_signal(self) -> None:
        bars = _flat_bars()
        chains = _put_chains(bars)
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-02", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_no_chains(self, bars: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=None,
        )
        assert out["n_trades"] == 0

    def test_empty_chains(self, bars: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=pd.DataFrame(),
        )
        assert out["n_trades"] == 0

    def test_ensemble_threshold_blocks(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params={"ensemble_score_threshold": 99.0},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_agreement_count_blocks(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params={"per_lookback_agreement_count_min": 999},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_rsi_floor_blocks(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params={"rsi_overbought_floor": 999.0},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_recovery_floor_blocks(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params={"drawdown_recovery_floor": 99.0},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_atm_spread_blocks(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params={"liquidity_atm_spread_max": -1.0},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_earnings_blackout_blocks(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        # Earnings on every date -> blackout always trips.
        all_dates = list(bars["date"])
        out = run_one_fold(
            symbol="X",
            params={
                "earnings_dates": all_dates,
                "earnings_blackout_days": 30,
            },
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_dispatch_via_kernel(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("b4")
        assert runner is sleeve_b4.run_one_fold


class TestRunOneFoldFiresTrades:
    def test_fires_trade_with_fire_params(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params=_fire_params(bars),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        # The rebound fixture + fire_params drive at least one B4 entry.
        assert out["n_trades"] >= 1
        assert out["kernel_version"] == REAL_KERNEL_VERSION
        assert out["sleeve"] == "b4"
        # Result fields all present and serialisable
        json.dumps(out, default=str)

    def test_force_upper_barrier_via_low_tp(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params=_fire_params(bars, upper_barrier_pct=0.0001),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] >= 1

    def test_force_lower_barrier_via_low_sl(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params=_fire_params(bars, lower_barrier_pct=-0.0001),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] >= 1

    def test_force_time_barrier(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params=_fire_params(
                bars, max_hold_bars=1, upper_barrier_pct=99.0, lower_barrier_pct=-99.0
            ),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] >= 1

    def test_force_signal_decay(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params=_fire_params(
                bars,
                decay_threshold=99.0,
                decay_bar_count=1,
                upper_barrier_pct=99.0,
                lower_barrier_pct=-99.0,
                max_hold_bars=999,
            ),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] >= 1

    def test_daily_cap(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params=_fire_params(bars, daily_cap=0),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        # daily_cap=0 blocks every entry.
        assert out["n_trades"] == 0

    def test_cooldown_blocks_subsequent(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params=_fire_params(
                bars,
                cooldown_days=999,
                max_hold_bars=1,
                upper_barrier_pct=0.0001,
            ),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] <= 1


class TestEdgeCases:
    def test_run_one_fold_with_pd_timestamp_dates(self, chains: pd.DataFrame) -> None:
        bars = _rebound_bars()
        bars["date"] = pd.to_datetime(bars["date"])
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert "n_trades" in out

    def test_run_one_fold_with_string_dates(self, chains: pd.DataFrame) -> None:
        bars = _rebound_bars()
        bars["date"] = bars["date"].apply(lambda d: d.isoformat())
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert "n_trades" in out

    def test_run_one_fold_chains_no_match_for_a_day(self, bars: pd.DataFrame) -> None:
        # Drop chains for the days the entry would normally fire so we exercise
        # the skip_no_chain branch.
        chains_full = _put_chains(bars)
        # Trim chains to first 30 dates only, so most entries find no chain.
        early_dates = set(bars["date"].iloc[:30])
        chains_partial = chains_full[chains_full["asof_date"].isin(early_dates)]
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains_partial,
        )
        assert "n_trades" in out

    def test_run_one_fold_no_spread_match(self, bars: pd.DataFrame) -> None:
        # Chains where every put has only short-side delta -> spread selection fails.
        rows: list[dict[str, Any]] = []
        for _, bar in bars.iterrows():
            asof = bar["date"]
            for dte in (21, 28):
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": asof + datetime.timedelta(days=int(dte)),
                        "right": "P",
                        "strike": float(bar["close"]) * 0.95,
                        "delta": -0.20,
                        "bid": 0.5,
                        "ask": 0.55,
                    }
                )
        chains = pd.DataFrame(rows)
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_run_one_fold_zero_premium_skipped(self, bars: pd.DataFrame) -> None:
        # Both legs at the same strike -> spread debit is 0 -> skipped.
        rows: list[dict[str, Any]] = []
        for _, bar in bars.iterrows():
            asof = bar["date"]
            for dte in (21, 28):
                for d in (0.20, 0.45):
                    rows.append(
                        {
                            "asof_date": asof,
                            "expiration": asof + datetime.timedelta(days=int(dte)),
                            "right": "P",
                            # All legs same strike -> spread debit=0 OR rejected.
                            "strike": float(bar["close"]),
                            "delta": -d,
                            "bid": 1.0,
                            "ask": 1.05,
                        }
                    )
        chains = pd.DataFrame(rows)
        out = run_one_fold(
            symbol="X",
            params={},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_run_one_fold_force_close_via_short_fold(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        # Long max_hold + extreme barriers -> position never exits inside
        # the loop -> end-of-fold force-close fires.
        out = run_one_fold(
            symbol="X",
            params=_fire_params(
                bars,
                max_hold_bars=999,
                upper_barrier_pct=99.0,
                lower_barrier_pct=-99.0,
                decay_threshold=-1.0,
            ),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        # Either triggered, or forced-close at end.
        assert out["n_trades"] >= 1

    def test_run_one_fold_force_close_no_quote_at_exit(self, bars: pd.DataFrame) -> None:
        # Build chains that exist for entry but not for the final bar.
        chains_full = _put_chains(bars)
        last_date = bars["date"].iloc[-1]
        chains_trimmed = chains_full[chains_full["asof_date"] != last_date].copy()
        out = run_one_fold(
            symbol="X",
            params=_fire_params(
                bars,
                max_hold_bars=999,
                upper_barrier_pct=99.0,
                lower_barrier_pct=-99.0,
                decay_threshold=-1.0,
            ),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains_trimmed,
        )
        assert "n_trades" in out

    def test_run_one_fold_drop_components_all(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        # All components dropped -> per-lookback score=0 always -> no trades.
        out = run_one_fold(
            symbol="X",
            params={"drop_components": list(B4_COMPONENT_KEYS)},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 0

    def test_run_one_fold_with_explicit_vix_series(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        idx = pd.to_datetime(bars["date"])
        vix = pd.Series(
            np.linspace(35.0, 14.0, num=len(bars)),  # falling VIX
            index=idx,
        )
        out = run_one_fold(
            symbol="X",
            params={"vix_series": vix},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert "n_trades" in out

    def test_run_one_fold_with_scalar_vix(self, bars: pd.DataFrame, chains: pd.DataFrame) -> None:
        out = run_one_fold(
            symbol="X",
            params={"vix": 18.0},
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert "n_trades" in out

    def test_coerce_date_handles_timestamp(self) -> None:
        ts = pd.Timestamp("2024-03-15")
        out = _coerce_date(ts)
        assert out == datetime.date(2024, 3, 15)

    def test_coerce_date_handles_datetime(self) -> None:
        dt = datetime.datetime(2024, 3, 15, 10, 30)
        out = _coerce_date(dt)
        assert out == datetime.date(2024, 3, 15)

    def test_coerce_date_handles_date(self) -> None:
        d = datetime.date(2024, 3, 15)
        out = _coerce_date(d)
        assert out == d

    def test_coerce_date_handles_string(self) -> None:
        out = _coerce_date("2024-03-15")
        assert out == datetime.date(2024, 3, 15)

    def test_coerce_date_invalid(self) -> None:
        out = _coerce_date("not-a-date")
        assert out is None

    def test_coerce_date_none(self) -> None:
        assert _coerce_date(None) is None

    def test_resolve_lookbacks_tuple(self) -> None:
        out = _resolve_lookbacks({"lookbacks": (5, 10, 20)})
        assert out == (5, 10, 20)

    def test_atm_spread_pct_zero_mid(self) -> None:
        # bid + ask both small enough that mid is 0 -- exercises the mid<=0 branch.
        df = pd.DataFrame(
            {
                "right": ["P"],
                "strike": [100.0],
                "bid": [0.0],  # zero short-circuits to inf at the bid<=0 branch
                "ask": [0.5],
            }
        )
        out = _atm_spread_pct(df, 100.0)
        assert math.isinf(out)

    def test_resolve_vix_series_falls_back_via_exception(self) -> None:
        # A pandas Series whose .reindex on a datetime-like index raises.
        class _BadSeries(pd.Series):  # type: ignore[misc]
            def reindex(self, *args: Any, **kwargs: Any) -> pd.Series:
                raise KeyError("synthetic")

        bad = _BadSeries([42.0])
        dates = pd.Series([datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)])
        out = _resolve_vix_series({"vix_series": bad}, dates)
        # Should hit the except branch and broadcast the last value.
        assert (out == 42.0).all()


class TestRunOneFoldSpreadPaths:
    def test_mid_trade_put_spread_mark_to_market(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        # Long max_hold + extreme barriers + falling VIX so an entry fires
        # and the mark-to-market block (with put_debit_spread short leg)
        # runs every subsequent bar before the end-of-fold force-close.
        out = run_one_fold(
            symbol="X",
            params=_fire_params(
                bars,
                max_hold_bars=999,
                upper_barrier_pct=99.0,
                lower_barrier_pct=-99.0,
                decay_threshold=-1.0,
            ),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        # Forced-close at end-of-fold for the open spread.
        assert out["n_trades"] == 1

    def test_skip_no_chain_warns(self, bars: pd.DataFrame) -> None:
        # Empty chains for every date in the entry window -> skip_no_chain.
        chains_empty = pd.DataFrame(
            {
                "asof_date": pd.Series([], dtype=object),
                "expiration": pd.Series([], dtype=object),
                "right": pd.Series([], dtype=str),
                "strike": pd.Series([], dtype=float),
                "delta": pd.Series([], dtype=float),
                "bid": pd.Series([], dtype=float),
                "ask": pd.Series([], dtype=float),
            }
        )
        out = run_one_fold(
            symbol="X",
            params=_fire_params(bars),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains_empty,
        )
        assert out["n_trades"] == 0

    def test_skip_no_spread_warns(self, bars: pd.DataFrame) -> None:
        # Chains exist with valid ATM puts (so atm-spread gate passes) but
        # no chain offers a long-delta + short-delta pair with the strike
        # ordering needed for a positive-debit put spread.
        rows: list[dict[str, Any]] = []
        for _, bar in bars.iterrows():
            asof = bar["date"]
            for dte in (21, 28):
                # Only short-delta puts (~0.20) -> long-leg selection fails.
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": asof + datetime.timedelta(days=int(dte)),
                        "right": "P",
                        "strike": float(bar["close"]) * 0.95,
                        "delta": -0.20,
                        "bid": 1.0,
                        "ask": 1.05,
                    }
                )
                # ATM put so atm-spread gate passes.
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": asof + datetime.timedelta(days=int(dte)),
                        "right": "P",
                        "strike": float(bar["close"]),
                        "delta": -0.50,
                        "bid": 1.0,
                        "ask": 1.02,
                    }
                )
        chains = pd.DataFrame(rows)
        out = run_one_fold(
            symbol="X",
            params=_fire_params(bars),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        # ATM gate passes, but spread selection fails.
        assert out["n_trades"] == 0

    def test_force_close_with_chain_at_last_bar(
        self, bars: pd.DataFrame, chains: pd.DataFrame
    ) -> None:
        # Entry fires, position held to fold end, chain exists at last bar
        # -> force-close uses the put-spread short-leg branch.
        out = run_one_fold(
            symbol="X",
            params=_fire_params(
                bars,
                max_hold_bars=999,
                upper_barrier_pct=99.0,
                lower_barrier_pct=-99.0,
                decay_threshold=-1.0,
            ),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        assert out["n_trades"] == 1

    def test_force_close_with_static_expiration_chain(self, bars: pd.DataFrame) -> None:
        """Chain where expiration is a fixed far date for every asof.

        At entry the algo picks (long_strike, expiration). Because the
        expiration is the same row-for-row across asof dates, the
        force-close ``_lookup_quote`` matches at the last bar, exercising
        the put_debit_spread mark-to-market and short-leg force-close
        branches.
        """
        rows: list[dict[str, Any]] = []
        far_expiration = bars["date"].iloc[-1] + datetime.timedelta(days=21)
        deltas = (0.20, 0.30, 0.45)
        for _, bar in bars.iterrows():
            asof = bar["date"]
            underlying = float(bar["close"])
            for d in deltas:
                strike = underlying * (1.0 - 0.05 * (0.5 - d))
                premium_mid = max(0.05, underlying * (0.02 + 0.06 * d))
                bid = premium_mid * 0.99
                ask = premium_mid * 1.01
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": far_expiration,
                        "right": "P",
                        "strike": strike,
                        "delta": -d,
                        "bid": bid,
                        "ask": ask,
                        "last": premium_mid,
                    }
                )
        chains = pd.DataFrame(rows)
        out = run_one_fold(
            symbol="X",
            params=_fire_params(
                bars,
                max_hold_bars=999,
                upper_barrier_pct=99.0,
                lower_barrier_pct=-99.0,
                decay_threshold=-1.0,
            ),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        # Forced-close at end-of-fold; requires the chain lookup to succeed.
        assert out["n_trades"] == 1

    def test_mark_to_market_short_leg_branch(self, bars: pd.DataFrame) -> None:
        """Same static-expiration chain, but trip the upper barrier early.

        The mark-to-market block runs at least one bar after entry, with
        a successful long-leg lookup AND short-leg lookup -> exercises
        lines 783-796 (the put-spread short-leg sub-branch in MTM).
        """
        rows: list[dict[str, Any]] = []
        far_expiration = bars["date"].iloc[-1] + datetime.timedelta(days=21)
        deltas = (0.20, 0.30, 0.45)
        for i, bar in bars.iterrows():
            asof = bar["date"]
            underlying = float(bar["close"])
            for d in deltas:
                strike = underlying * (1.0 - 0.05 * (0.5 - d))
                # Hold premiums steady so there's no drift, then crank up
                # the spread as bars progress -> after a couple bars,
                # MTM has a different premium than entry, exercising MTM.
                bump = 1.0 + 0.001 * int(i)
                premium_mid = max(0.05, underlying * (0.02 + 0.06 * d) * bump)
                bid = premium_mid * 0.99
                ask = premium_mid * 1.01
                rows.append(
                    {
                        "asof_date": asof,
                        "expiration": far_expiration,
                        "right": "P",
                        "strike": strike,
                        "delta": -d,
                        "bid": bid,
                        "ask": ask,
                        "last": premium_mid,
                    }
                )
        chains = pd.DataFrame(rows)
        out = run_one_fold(
            symbol="X",
            params=_fire_params(bars, max_hold_bars=15),
            fold=("2024-01-02", "2024-08-01"),
            bars=bars,
            chains=chains,
        )
        # At least one trade fires; with max_hold=15 it exits via time_barrier.
        assert out["n_trades"] >= 1

    def test_run_one_fold_skips_none_date(self) -> None:
        # If date coercion yields None inside the loop (after dropping
        # pre-loop NaT rows), the loop continues. Build bars where one
        # date is parseable but coerce_date returns None for an earlier
        # row that still slipped through dropna.
        bars = _rebound_bars(n=20)
        # Force one date entry to a non-coercible value via a string sentinel
        bars = bars.copy()
        bars.loc[5, "date"] = pd.NaT
        chains = _put_chains(bars)
        out = run_one_fold(
            symbol="X",
            params=_fire_params(bars),
            fold=("2024-01-02", "2024-03-01"),
            bars=bars,
            chains=chains,
        )
        assert "n_trades" in out


class TestKernelDispatch:
    def test_resolve_sleeve_runner_b4(self) -> None:
        from optionsr_compute.modal_runner import _resolve_sleeve_runner

        runner = _resolve_sleeve_runner("b4")
        assert runner is sleeve_b4.run_one_fold

    def test_run_one_fold_callable(self) -> None:
        assert callable(sleeve_b4.run_one_fold)
        assert sleeve_b4.SLEEVE_ID == "b4"
