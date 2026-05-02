"""Unit tests for ``optionsr_compute.data.spx_intraday_loader`` — full coverage."""

from __future__ import annotations

import datetime as _dt
import math

import pandas as pd
import pytest
from optionsr_compute.data.spx_intraday_loader import (
    ENTRY_WINDOWS_ET,
    INTRADAY_BAR_MINUTES,
    INTRADAY_SCHEMA,
    THETADATA_DEFAULT_BASE_URL,
    THETADATA_INDEX_EOD_PATH,
    THETADATA_LIST_EXPIRATIONS_PATH,
    THETADATA_OPTION_QUOTE_PATH,
    TIME_STOP_HARD_ET,
    UNIVERSE_PREFERENCE,
    VIX9D_SYMBOL,
    VIX_SYMBOL,
    LoadRequest,
    load_spx_minute_bars,
    select_underlying,
    slice_entry_windows,
    vix_term_ratio_at,
)


def _req(symbol: str = "SPX", date: _dt.date | None = None) -> LoadRequest:
    d = date or _dt.date(2024, 6, 14)
    return LoadRequest(session_date=d, underlying=symbol, expiration_date=d)


# ---------------------------------------------------------------------------
# Locked constants
# ---------------------------------------------------------------------------


def test_locked_constants() -> None:
    assert ENTRY_WINDOWS_ET == (
        ("09:45", "10:15"),
        ("12:00", "12:30"),
        ("14:00", "14:30"),
    )
    assert TIME_STOP_HARD_ET == "15:30"
    assert INTRADAY_BAR_MINUTES == 1
    assert UNIVERSE_PREFERENCE == ("SPX", "SPXW", "SPY")
    assert THETADATA_OPTION_QUOTE_PATH.startswith("/v2/hist/option")
    assert THETADATA_INDEX_EOD_PATH.startswith("/v2/hist/index")
    assert THETADATA_LIST_EXPIRATIONS_PATH.startswith("/v2/list")
    assert THETADATA_DEFAULT_BASE_URL.startswith("http")
    assert VIX9D_SYMBOL == "VIX9D"
    assert VIX_SYMBOL == "VIX"
    assert "timestamp_et" in INTRADAY_SCHEMA
    assert "vix_term_ratio" in INTRADAY_SCHEMA


# ---------------------------------------------------------------------------
# LoadRequest validation
# ---------------------------------------------------------------------------


def test_load_request_happy_path() -> None:
    r = _req()
    assert r.underlying == "SPX"
    assert r.bar_minutes == 1


def test_load_request_rejects_unknown_symbol() -> None:
    with pytest.raises(ValueError, match="not in"):
        LoadRequest(
            session_date=_dt.date(2024, 6, 14),
            underlying="QQQ",
            expiration_date=_dt.date(2024, 6, 14),
        )


def test_load_request_rejects_mismatched_expiration() -> None:
    with pytest.raises(ValueError, match="0DTE requires"):
        LoadRequest(
            session_date=_dt.date(2024, 6, 14),
            underlying="SPX",
            expiration_date=_dt.date(2024, 6, 15),
        )


def test_load_request_rejects_zero_bar_minutes() -> None:
    with pytest.raises(ValueError, match="bar_minutes"):
        LoadRequest(
            session_date=_dt.date(2024, 6, 14),
            underlying="SPX",
            expiration_date=_dt.date(2024, 6, 14),
            bar_minutes=0,
        )


# ---------------------------------------------------------------------------
# load_spx_minute_bars — synthetic + dispatch
# ---------------------------------------------------------------------------


def test_synthetic_load_returns_full_schema() -> None:
    df = load_spx_minute_bars(_req(), mode="synthetic")
    assert list(df.columns) == list(INTRADAY_SCHEMA)
    assert len(df) == 390  # 6.5h * 60min


def test_synthetic_load_is_deterministic() -> None:
    df1 = load_spx_minute_bars(_req(), mode="synthetic")
    df2 = load_spx_minute_bars(_req(), mode="synthetic")
    pd.testing.assert_frame_equal(df1, df2)


def test_synthetic_load_spy_smaller_spot() -> None:
    df = load_spx_minute_bars(_req(symbol="SPY"), mode="synthetic")
    assert df["spot"].mean() < 1000.0


def test_synthetic_load_5min_bars() -> None:
    r = LoadRequest(
        session_date=_dt.date(2024, 6, 14),
        underlying="SPX",
        expiration_date=_dt.date(2024, 6, 14),
        bar_minutes=5,
    )
    df = load_spx_minute_bars(r, mode="synthetic")
    # 6.5h / 5min = 78 bars
    assert len(df) == 78


def test_load_thetadata_path_raises_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("THETADATA_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="THETADATA_TOKEN"):
        load_spx_minute_bars(_req(), mode="thetadata")


def test_load_thetadata_path_raises_not_implemented(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THETADATA_TOKEN", "fake-token-for-test")
    with pytest.raises(NotImplementedError, match="Wave G"):
        load_spx_minute_bars(_req(), mode="thetadata")


def test_load_thetadata_with_explicit_args(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("THETADATA_TOKEN", raising=False)
    with pytest.raises(NotImplementedError):
        load_spx_minute_bars(
            _req(),
            mode="thetadata",
            base_url="http://custom:25510",
            token="explicit-token",
        )


def test_load_unknown_mode_raises() -> None:
    with pytest.raises(ValueError, match="unknown loader mode"):
        load_spx_minute_bars(_req(), mode="bogus")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# slice_entry_windows + vix_term_ratio_at
# ---------------------------------------------------------------------------


def test_slice_entry_windows_returns_three_windows() -> None:
    df = load_spx_minute_bars(_req(), mode="synthetic")
    sliced = slice_entry_windows(df)
    assert set(sliced.keys()) == {"09:45-10:15", "12:00-12:30", "14:00-14:30"}
    for label, sub in sliced.items():
        assert not sub.empty, f"window {label} is empty"


def test_slice_entry_windows_empty_input() -> None:
    out = slice_entry_windows(pd.DataFrame())
    assert out == {}


def test_slice_entry_windows_missing_timestamp_column() -> None:
    with pytest.raises(ValueError, match="timestamp_et"):
        slice_entry_windows(pd.DataFrame({"foo": [1, 2, 3]}))


def test_vix_term_ratio_at_known_time() -> None:
    df = load_spx_minute_bars(_req(), mode="synthetic")
    ratio = vix_term_ratio_at(df, "12:00")
    assert math.isfinite(ratio)
    assert ratio > 0


def test_vix_term_ratio_at_after_close_returns_nan() -> None:
    df = load_spx_minute_bars(_req(), mode="synthetic")
    ratio = vix_term_ratio_at(df, "23:59")
    assert math.isnan(ratio)


def test_vix_term_ratio_at_empty_df() -> None:
    ratio = vix_term_ratio_at(pd.DataFrame(), "12:00")
    assert math.isnan(ratio)


# ---------------------------------------------------------------------------
# select_underlying
# ---------------------------------------------------------------------------


def test_select_underlying_picks_cash_settled_first() -> None:
    assert select_underlying(["SPY", "SPX", "SPXW"]) == "SPX"
    assert select_underlying(["SPY", "SPXW"]) == "SPXW"
    assert select_underlying(["SPY"]) == "SPY"


def test_select_underlying_empty_raises() -> None:
    with pytest.raises(ValueError, match="no preferred underlying"):
        select_underlying([])


def test_select_underlying_only_unknown_raises() -> None:
    with pytest.raises(ValueError, match="no preferred underlying"):
        select_underlying(["QQQ", "IWM"])


def test_select_underlying_custom_preference() -> None:
    assert select_underlying(["SPX", "SPY"], preference=["SPY", "SPX"]) == "SPY"


def test_synthetic_load_zero_minute_window() -> None:
    """Bar size larger than the trading window yields an empty schema-frame."""

    r = LoadRequest(
        session_date=_dt.date(2024, 6, 14),
        underlying="SPX",
        expiration_date=_dt.date(2024, 6, 14),
        bar_minutes=10_000,
    )
    df = load_spx_minute_bars(r, mode="synthetic")
    assert list(df.columns) == list(INTRADAY_SCHEMA)
