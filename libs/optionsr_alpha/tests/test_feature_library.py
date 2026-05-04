"""Tests for the feature library."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from optionsr_alpha import feature_library as fl


class TestSMAEMA:
    def test_sma_matches_pandas(self, ohlcv: pd.DataFrame) -> None:
        out = fl.sma(ohlcv["close"], 10)
        expected = ohlcv["close"].rolling(10).mean()
        pd.testing.assert_series_equal(out, expected, check_names=False)

    def test_sma_rejects_non_positive_window(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            fl.sma(pd.Series([1.0, 2.0]), 0)

    def test_ema_recursive_form(self) -> None:
        s = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
        out = fl.ema(s, span=3)
        # First two values NaN due to min_periods, then pandas seeds with the
        # adjust=False recursion ⇒ value at index 2 is the recursive accumulator
        assert out.iloc[:2].isna().all()
        # alpha = 2/(3+1) = 0.5; pandas seeds e_0 = x_0, then recurses.
        # e_2 = 0.5*3 + 0.5*(0.5*2 + 0.5*1) = 2.25
        assert pytest.approx(out.iloc[2], rel=1e-9) == 2.25
        # e_3 = alpha * x_3 + (1-alpha) * e_2 = 0.5 * 4.0 + 0.5 * 2.25
        assert pytest.approx(out.iloc[3], rel=1e-9) == 0.5 * 4.0 + 0.5 * 2.25

    def test_ema_rejects_zero_span(self) -> None:
        with pytest.raises(ValueError):
            fl.ema(pd.Series([1.0]), 0)


class TestMACD:
    def test_macd_columns_and_relations(self, ohlcv: pd.DataFrame) -> None:
        out = fl.macd(ohlcv["close"])
        assert list(out.columns) == ["macd", "signal", "hist"]
        # hist = macd - signal where both are defined
        diff = out["macd"] - out["signal"] - out["hist"]
        assert diff.dropna().abs().max() < 1e-10

    def test_macd_rejects_invalid_periods(self) -> None:
        with pytest.raises(ValueError):
            fl.macd(pd.Series([1.0]), fast=20, slow=10)


class TestADX:
    def test_adx_basic_shape(self, ohlcv: pd.DataFrame) -> None:
        out = fl.adx(ohlcv["high"], ohlcv["low"], ohlcv["close"], period=14)
        assert list(out.columns) == ["plus_di", "minus_di", "adx"]
        valid = out.dropna()
        assert (valid["plus_di"] >= 0).all()
        assert (valid["minus_di"] >= 0).all()
        assert (valid["adx"] >= 0).all()
        assert (valid["adx"] <= 100.0001).all()

    def test_adx_rejects_zero_period(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.adx(ohlcv["high"], ohlcv["low"], ohlcv["close"], period=0)


class TestAroon:
    def test_aroon_relations(self, ohlcv: pd.DataFrame) -> None:
        out = fl.aroon(ohlcv["high"], ohlcv["low"], period=14)
        valid = out.dropna()
        assert (valid["aroon_up"].between(0, 100)).all()
        assert (valid["aroon_down"].between(0, 100)).all()
        assert (valid["aroon_osc"] == valid["aroon_up"] - valid["aroon_down"]).all()

    def test_aroon_rejects_zero_period(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.aroon(ohlcv["high"], ohlcv["low"], period=0)


class TestRSI:
    def test_rsi_in_bounds(self, ohlcv: pd.DataFrame) -> None:
        out = fl.rsi(ohlcv["close"], 14)
        valid = out.dropna()
        assert valid.between(0, 100).all()

    def test_rsi_all_gains(self) -> None:
        # Strictly increasing series → loss=0, RSI should be 100
        s = pd.Series(np.arange(1, 30, dtype=float))
        out = fl.rsi(s, 14)
        assert pytest.approx(out.dropna().iloc[-1], rel=1e-6) == 100.0

    def test_rsi_rejects_zero_period(self) -> None:
        with pytest.raises(ValueError):
            fl.rsi(pd.Series([1.0]), 0)


class TestStochastic:
    def test_stoch_in_bounds(self, ohlcv: pd.DataFrame) -> None:
        out = fl.stochastic(ohlcv["high"], ohlcv["low"], ohlcv["close"])
        valid = out.dropna()
        assert valid["k"].between(-0.01, 100.01).all()
        assert valid["d"].between(-0.01, 100.01).all()

    def test_stoch_rejects_invalid(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.stochastic(ohlcv["high"], ohlcv["low"], ohlcv["close"], k_period=0)


class TestWilliamsR:
    def test_williams_r_range(self, ohlcv: pd.DataFrame) -> None:
        out = fl.williams_r(ohlcv["high"], ohlcv["low"], ohlcv["close"])
        valid = out.dropna()
        assert valid.between(-100.01, 0.01).all()

    def test_williams_r_rejects(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.williams_r(ohlcv["high"], ohlcv["low"], ohlcv["close"], period=0)


class TestROC:
    def test_roc_known_value(self) -> None:
        s = pd.Series([100.0, 101.0, 110.0, 121.0])
        out = fl.roc(s, 1)
        assert pytest.approx(out.iloc[1], rel=1e-9) == 1.0
        assert pytest.approx(out.iloc[2], rel=1e-9) == pytest.approx(8.910891, rel=1e-4)

    def test_roc_rejects(self) -> None:
        with pytest.raises(ValueError):
            fl.roc(pd.Series([1.0]), 0)


class TestATR:
    def test_atr_non_negative(self, ohlcv: pd.DataFrame) -> None:
        out = fl.atr(ohlcv["high"], ohlcv["low"], ohlcv["close"])
        assert (out.dropna() >= 0).all()

    def test_atr_rejects(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.atr(ohlcv["high"], ohlcv["low"], ohlcv["close"], period=0)


class TestBollinger:
    def test_bbw_non_negative(self, ohlcv: pd.DataFrame) -> None:
        out = fl.bollinger_band_width(ohlcv["close"], 20, 2.0)
        assert (out.dropna() >= 0).all()

    def test_bbw_rejects(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.bollinger_band_width(ohlcv["close"], period=0)


class TestRealizedVol:
    def test_close_to_close_positive(self, ohlcv: pd.DataFrame) -> None:
        out = fl.realized_vol_close_to_close(ohlcv["close"], 20)
        assert (out.dropna() > 0).all()

    def test_parkinson_positive(self, ohlcv: pd.DataFrame) -> None:
        out = fl.realized_vol_parkinson(ohlcv["high"], ohlcv["low"], 20)
        assert (out.dropna() > 0).all()

    def test_garman_klass_positive(self, ohlcv: pd.DataFrame) -> None:
        out = fl.realized_vol_garman_klass(
            ohlcv["open"], ohlcv["high"], ohlcv["low"], ohlcv["close"], 20
        )
        assert (out.dropna() >= 0).all()

    def test_rv_rejects_invalid_window(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.realized_vol_close_to_close(ohlcv["close"], 1)
        with pytest.raises(ValueError):
            fl.realized_vol_parkinson(ohlcv["high"], ohlcv["low"], 0)
        with pytest.raises(ValueError):
            fl.realized_vol_garman_klass(
                ohlcv["open"], ohlcv["high"], ohlcv["low"], ohlcv["close"], 0
            )


class TestOBV:
    def test_obv_monotone_with_uptrend(self) -> None:
        close = pd.Series([100.0, 101.0, 102.0, 103.0])
        vol = pd.Series([10.0, 10.0, 10.0, 10.0])
        out = fl.obv(close, vol)
        # Direction is 0 on first bar (diff is NaN→0), then +1
        assert out.iloc[-1] == 30.0


class TestVWAP:
    def test_vwap_session_cumulative(self, ohlcv: pd.DataFrame) -> None:
        out = fl.vwap(ohlcv["high"], ohlcv["low"], ohlcv["close"], ohlcv["volume"])
        assert out.notna().all()

    def test_vwap_rolling_window(self, ohlcv: pd.DataFrame) -> None:
        out = fl.vwap(
            ohlcv["high"], ohlcv["low"], ohlcv["close"], ohlcv["volume"], window=20
        )
        assert out.iloc[:19].isna().all()
        assert out.iloc[20:].notna().all()

    def test_vwap_rejects_invalid_window(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.vwap(
                ohlcv["high"], ohlcv["low"], ohlcv["close"], ohlcv["volume"], window=0
            )


class TestMFI:
    def test_mfi_in_bounds(self, ohlcv: pd.DataFrame) -> None:
        out = fl.mfi(ohlcv["high"], ohlcv["low"], ohlcv["close"], ohlcv["volume"])
        valid = out.dropna()
        assert valid.between(-0.01, 100.01).all()

    def test_mfi_rejects(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.mfi(ohlcv["high"], ohlcv["low"], ohlcv["close"], ohlcv["volume"], period=0)


class TestMicrostructure:
    def test_bid_ask_spread_normalized(self) -> None:
        bid = pd.Series([99.5, 100.0, 100.5])
        ask = pd.Series([100.5, 101.0, 101.5])
        out = fl.bid_ask_spread(bid, ask, normalize=True)
        assert pytest.approx(out.iloc[0], rel=1e-6) == 1.0 / 100.0

    def test_bid_ask_spread_dollar(self) -> None:
        bid = pd.Series([99.5, 100.0])
        ask = pd.Series([100.5, 101.0])
        out = fl.bid_ask_spread(bid, ask, normalize=False)
        assert (out == 1.0).all()

    def test_kyle_lambda_positive_for_positive_impact(self) -> None:
        rng = np.random.default_rng(0)
        signed_volume = pd.Series(rng.normal(0, 1, 200))
        # Strong positive impact: dp = 0.1 * signed_volume + small noise
        dp = 0.1 * signed_volume + rng.normal(0, 0.001, 200)
        price = pd.Series(dp.cumsum() + 100.0)
        out = fl.kyle_lambda(price, signed_volume, 50)
        last_valid = out.dropna().iloc[-1]
        assert 0.05 < last_valid < 0.15

    def test_kyle_lambda_rejects_short_window(self) -> None:
        with pytest.raises(ValueError):
            fl.kyle_lambda(pd.Series([1.0]), pd.Series([1.0]), 1)

    def test_amihud_non_negative(self, ohlcv: pd.DataFrame) -> None:
        out = fl.amihud_illiquidity(ohlcv["close"], ohlcv["volume"], 20)
        assert (out.dropna() >= 0).all()

    def test_amihud_rejects(self, ohlcv: pd.DataFrame) -> None:
        with pytest.raises(ValueError):
            fl.amihud_illiquidity(ohlcv["close"], ohlcv["volume"], 0)


class TestOptionsFeatures:
    def test_iv_rank_in_unit_interval(self) -> None:
        rng = np.random.default_rng(7)
        iv = pd.Series(rng.uniform(0.1, 0.5, size=400))
        out = fl.iv_rank(iv, window=252)
        valid = out.dropna()
        assert valid.between(0.0, 1.0).all()

    def test_iv_rank_extremes(self) -> None:
        n = 260
        # Linearly increasing IV — last point is the max → rank = 1
        iv = pd.Series(np.linspace(0.1, 0.5, n))
        out = fl.iv_rank(iv, window=252)
        assert pytest.approx(out.iloc[-1], rel=1e-9) == 1.0

    def test_iv_rank_rejects(self) -> None:
        with pytest.raises(ValueError):
            fl.iv_rank(pd.Series([0.1, 0.2]), window=1)

    def test_iv_percentile_in_unit_interval(self) -> None:
        rng = np.random.default_rng(13)
        iv = pd.Series(rng.uniform(0.1, 0.5, size=400))
        out = fl.iv_percentile(iv, window=252)
        valid = out.dropna()
        assert valid.between(0.0, 1.0).all()

    def test_iv_percentile_rejects(self) -> None:
        with pytest.raises(ValueError):
            fl.iv_percentile(pd.Series([0.1]), window=0)

    def test_term_structure_slope(self) -> None:
        near = pd.Series([0.20, 0.25])
        far = pd.Series([0.22, 0.20])
        out = fl.term_structure_slope(near, far)
        assert pytest.approx(out.iloc[0], rel=1e-9) == 0.10  # (0.22-0.20)/0.20
        assert pytest.approx(out.iloc[1], rel=1e-9) == -0.20

    def test_risk_reversal(self) -> None:
        call = pd.Series([0.22, 0.20])
        put = pd.Series([0.25, 0.18])
        out = fl.risk_reversal_25_delta(call, put)
        assert (out == call - put).all()
