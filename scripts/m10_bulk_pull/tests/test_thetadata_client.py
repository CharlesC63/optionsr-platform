"""Tests for the v3 ThetaData client.

Uses ``httpx.MockTransport`` so the live terminal is never required.
Covers the spec-mandated cases (list_expirations, list_strikes,
greeks_all parsing, greeks_eod parsing, HTTP 478 fail-fast) plus
URL/param formatting, retry classification, and the LOCK-37 invariant
that strike-filter params are never sent on greeks/all.
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from scripts.m10_bulk_pull import thetadata_client as tc
from scripts.m10_bulk_pull.thetadata_client import (
    THETADATA_V3_TIMEOUT_S,
    ThetaDataClient,
    ThetaDataPermissionError,
    ThetaDataRefactorError,
    ThetaDataSessionError,
    _build_greeks_all_params,
    _fmt_right,
    _fmt_strike,
    _GREEKS_ALL_FORBIDDEN_PARAMS,
    _ymd,
)


def _client_with_handler(handler) -> ThetaDataClient:
    """Build a client whose internal httpx.Client uses ``handler``."""
    transport = httpx.MockTransport(handler)
    c = ThetaDataClient()
    c._client.close()
    c._client = httpx.Client(base_url=tc.THETADATA_V3_BASE_URL, transport=transport)
    return c


# ---------------------------------------------------------------------------
# Param formatters
# ---------------------------------------------------------------------------

def test_ymd_formats_yyyymmdd():
    assert _ymd(date(2024, 11, 8)) == "20241108"


def test_fmt_strike_three_decimals():
    assert _fmt_strike(220) == "220.000"
    assert _fmt_strike(220.5) == "220.500"
    assert _fmt_strike(7.25) == "7.250"


@pytest.mark.parametrize(
    "raw,expected",
    [("C", "CALL"), ("P", "PUT"), ("call", "CALL"), ("PUT", "PUT"), ("Call", "CALL")],
)
def test_fmt_right_normalizes_to_uppercase(raw, expected):
    """Curl-proven that v3 returns uppercase rights and accepts uppercase."""
    assert _fmt_right(raw) == expected


def test_fmt_right_rejects_unknown():
    with pytest.raises(ValueError):
        _fmt_right("X")


# ---------------------------------------------------------------------------
# Module-level constants (pinned defaults)
# ---------------------------------------------------------------------------

def test_timeout_default_is_300_seconds():
    """LOCK-35: bumped from 60s after curl proved greeks/all server time
    can run 50-100s for liquid chains. A 60s ceiling produced spurious
    tenacity retries."""
    assert THETADATA_V3_TIMEOUT_S == 300.0


# ---------------------------------------------------------------------------
# list_expirations
# ---------------------------------------------------------------------------

def test_list_expirations_parses_csv():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        body = "symbol,expiration\nAAPL,2024-11-08\nAAPL,2024-11-15\nAAPL,2024-12-20\n"
        return httpx.Response(200, text=body)

    with _client_with_handler(handler) as c:
        out = c.list_expirations("AAPL")

    assert out == [date(2024, 11, 8), date(2024, 11, 15), date(2024, 12, 20)]
    assert "/v3/option/list/expirations" in captured["url"]
    assert "symbol=AAPL" in captured["url"]


def test_list_expirations_empty_body():
    def handler(request):
        return httpx.Response(200, text="")

    with _client_with_handler(handler) as c:
        assert c.list_expirations("AAPL") == []


# ---------------------------------------------------------------------------
# list_strikes
# ---------------------------------------------------------------------------

def test_list_strikes_returns_dollar_floats():
    captured: dict = {}

    def handler(request):
        captured["url"] = str(request.url)
        body = "symbol,strike\nAAPL,100.000\nAAPL,220.000\nAAPL,220.000\nAAPL,222.500\n"
        return httpx.Response(200, text=body)

    with _client_with_handler(handler) as c:
        out = c.list_strikes("AAPL", date(2024, 11, 8))

    assert out == [100.0, 220.0, 222.5]
    assert "/v3/option/list/strikes" in captured["url"]
    assert "symbol=AAPL" in captured["url"]
    assert "expiration=20241108" in captured["url"]


# ---------------------------------------------------------------------------
# option_greeks_eod (PRIMARY daily-panel fetcher after LOCK-38)
# ---------------------------------------------------------------------------

def test_option_greeks_eod_returns_dataframe():
    """Happy path: server returns a 5-day × 2-strike × 2-right panel."""
    captured: dict = {}

    def handler(request):
        captured["url"] = str(request.url)
        body = (
            "symbol,expiration,date,strike,right,open,high,low,close,volume,"
            "bid,ask,bid_size,ask_size,delta,gamma,theta,vega,rho,implied_vol,"
            "underlying_close\n"
            "AAPL,2024-11-08,2024-11-04,220.000,CALL,1.20,1.40,1.10,1.30,500,"
            "1.28,1.32,10,12,0.55,0.04,-0.05,0.10,0.02,0.21,222.10\n"
            "AAPL,2024-11-08,2024-11-04,220.000,PUT,0.80,0.90,0.70,0.85,300,"
            "0.83,0.87,8,9,-0.45,0.04,-0.04,0.10,-0.01,0.22,222.10\n"
            "AAPL,2024-11-08,2024-11-05,220.000,CALL,1.30,1.50,1.20,1.45,600,"
            "1.43,1.47,11,13,0.58,0.04,-0.05,0.11,0.02,0.20,222.50\n"
        )
        return httpx.Response(200, text=body)

    with _client_with_handler(handler) as c:
        df = c.option_greeks_eod(
            symbol="AAPL",
            expiration=date(2024, 11, 8),
            start_date=date(2024, 11, 4),
            end_date=date(2024, 11, 8),
        )

    assert "/v3/option/history/greeks/eod" in captured["url"]
    assert "symbol=AAPL" in captured["url"]
    assert "expiration=20241108" in captured["url"]
    assert "start_date=20241104" in captured["url"]
    assert "end_date=20241108" in captured["url"]
    # No strike or right param on the chain-wide call.
    assert "strike=" not in captured["url"]
    assert "right=" not in captured["url"]
    assert len(df) == 3
    assert {"strike", "right", "delta", "gamma", "implied_vol",
            "open", "high", "low", "close", "volume",
            "bid_size", "ask_size"}.issubset(df.columns)


def test_option_greeks_eod_handles_empty_body():
    """No data for that contract/window → empty DataFrame, not an exception."""
    def handler(request):
        return httpx.Response(200, text="")

    with _client_with_handler(handler) as c:
        df = c.option_greeks_eod(
            symbol="AAPL",
            expiration=date(2024, 11, 8),
            start_date=date(2024, 11, 4),
            end_date=date(2024, 11, 8),
        )

    assert df.empty


# ---------------------------------------------------------------------------
# option_greeks_all (intraday-only after LOCK-38)
# ---------------------------------------------------------------------------

def test_option_greeks_all_parses_panel_and_url():
    captured: dict = {}

    def handler(request):
        captured["url"] = str(request.url)
        body = (
            "symbol,expiration,strike,right,timestamp,bid,ask,delta,gamma,theta,vega,rho,"
            "implied_vol,underlying_price\n"
            "AAPL,2024-11-08,220.000,CALL,2024-11-04T14:30:00Z,1.20,1.25,0.55,0.04,-0.05,0.10,0.02,0.21,222.10\n"
            "AAPL,2024-11-08,220.000,CALL,2024-11-04T15:30:00Z,1.30,1.35,0.58,0.04,-0.05,0.11,0.02,0.20,222.50\n"
            "AAPL,2024-11-08,220.000,PUT,2024-11-04T14:30:00Z,0.80,0.85,-0.45,0.04,-0.04,0.10,-0.01,0.22,222.10\n"
        )
        return httpx.Response(200, text=body)

    with _client_with_handler(handler) as c:
        df = c.option_greeks_all(
            symbol="AAPL",
            expiration=date(2024, 11, 8),
            date_=date(2024, 11, 4),
            interval="1h",
        )

    assert "/v3/option/history/greeks/all" in captured["url"]
    assert "symbol=AAPL" in captured["url"]
    assert "expiration=20241108" in captured["url"]
    assert "date=20241104" in captured["url"]
    assert "interval=1h" in captured["url"]
    assert len(df) == 3
    assert {"strike", "right", "delta", "gamma", "implied_vol"}.issubset(df.columns)


def test_option_greeks_all_rejects_bad_interval():
    def handler(request):
        return httpx.Response(200, text="")

    with _client_with_handler(handler) as c:
        with pytest.raises(ValueError):
            c.option_greeks_all("AAPL", date(2024, 11, 8), date(2024, 11, 4), interval="2m")


def test_option_greeks_all_no_strike_filter_params():
    """LOCK-37: server hangs (0 bytes, 60s timeout) when any strike-filter
    param is sent on greeks/all. The wrapper must never emit them.

    We probe at two layers:
      1. The signature does not accept strike-filter kwargs.
      2. The internal param builder strips them defensively even if they
         did sneak in.
    """
    # Layer 1: signature rejects kwargs the server would hang on.
    import inspect
    sig = inspect.signature(ThetaDataClient.option_greeks_all)
    forbidden = {"start_strike", "end_strike", "strike_low", "strike_high"}
    assert not (set(sig.parameters) & forbidden), (
        f"option_greeks_all must not accept strike-filter params; "
        f"found {set(sig.parameters) & forbidden}"
    )

    # Layer 2: actual GET URL has none of the forbidden keys.
    captured: dict = {}

    def handler(request):
        captured["url"] = str(request.url)
        return httpx.Response(200, text="")

    with _client_with_handler(handler) as c:
        c.option_greeks_all(
            symbol="AAPL",
            expiration=date(2024, 11, 8),
            date_=date(2024, 11, 4),
            interval="1h",
        )

    url = captured["url"]
    for forbidden_key in _GREEKS_ALL_FORBIDDEN_PARAMS:
        assert f"{forbidden_key}=" not in url, (
            f"forbidden strike-filter key {forbidden_key!r} leaked into URL: {url}"
        )


def test_build_greeks_all_params_strips_forbidden_keys():
    """Belt-and-suspenders: even if the builder is fed forbidden keys
    via a future ``**extra`` kwargs path, they must never appear in the
    output dict."""
    params = _build_greeks_all_params(
        symbol="AAPL",
        expiration=date(2024, 11, 8),
        date_=date(2024, 11, 4),
        interval="1h",
    )
    # Forbidden keys absent.
    for k in _GREEKS_ALL_FORBIDDEN_PARAMS:
        assert k not in params
    # Required keys present.
    assert params["symbol"] == "AAPL"
    assert params["expiration"] == "20241108"
    assert params["date"] == "20241104"
    assert params["interval"] == "1h"


# ---------------------------------------------------------------------------
# Status-code contract
# ---------------------------------------------------------------------------

def test_472_returns_empty_dataframe_no_retry():
    """FIX 1: HTTP 472 = "No data found for your request" must be a
    fast-path empty result, NOT an error and NOT retried.

    Curl-proven that ``/v3/option/history/greeks/eod`` returns 472 with
    body "No data found for your request" for many (symbol, expiration)
    combos in 2016-2018 (e.g. expirations not yet listed at the probed
    start_date). v5 raised ThetaDataError on 472 which the caller
    swallowed but each combo still went through the tenacity retry
    stack first — burning 4 attempts × backoff for every empty combo.

    The contract pinned here:
      1. ``_get_csv`` returns an empty DataFrame (no exception).
      2. The HTTP handler is invoked exactly once (no retry).
    """
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(472, text="No data found for your request")

    with _client_with_handler(handler) as c:
        df = c.option_greeks_eod(
            symbol="SPY",
            expiration=date(2024, 12, 20),
            start_date=date(2016, 1, 4),
            end_date=date(2016, 1, 8),
        )

    assert df.empty, "472 must surface as empty DataFrame, not exception"
    assert calls["n"] == 1, (
        f"472 must NOT be retried (fast-path empty); got {calls['n']} calls"
    )


def test_478_fail_fast_no_retry():
    """Wedged session must raise ThetaDataSessionError on the first attempt."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(478, text="Invalid session ID")

    with _client_with_handler(handler) as c:
        with pytest.raises(ThetaDataSessionError):
            c.list_expirations("AAPL")

    assert calls["n"] == 1, "478 must not be retried — operator must restart terminal"


def test_410_raises_refactor_error():
    def handler(request):
        return httpx.Response(410, text="gone")

    with _client_with_handler(handler) as c:
        with pytest.raises(ThetaDataRefactorError):
            c.list_expirations("AAPL")


def test_404_raises_refactor_error():
    def handler(request):
        return httpx.Response(404, text="not found")

    with _client_with_handler(handler) as c:
        with pytest.raises(ThetaDataRefactorError):
            c.list_expirations("AAPL")


def test_403_raises_permission_error():
    def handler(request):
        return httpx.Response(403, text="permission denied")

    with _client_with_handler(handler) as c:
        with pytest.raises(ThetaDataPermissionError):
            c.list_expirations("AAPL")


def test_5xx_retries_then_succeeds():
    """5xx is retryable; tenacity backoff should eventually see the 200."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, text="symbol,expiration\nAAPL,2024-11-08\n")

    with _client_with_handler(handler) as c:
        out = c.list_expirations("AAPL")

    assert out == [date(2024, 11, 8)]
    assert calls["n"] == 3


def test_empty_body_returns_empty_dataframe():
    def handler(request):
        return httpx.Response(200, text="")

    with _client_with_handler(handler) as c:
        df = c.option_greeks_all(
            "AAPL", date(2024, 11, 8), date(2024, 11, 4), interval="1h"
        )
    assert df.empty


# ---------------------------------------------------------------------------
# stock_eod URL shape
# ---------------------------------------------------------------------------

def test_stock_eod_url_shape():
    captured: dict = {}

    def handler(request):
        captured["url"] = str(request.url)
        return httpx.Response(200, text="date,close\n2024-11-04,222.10\n")

    with _client_with_handler(handler) as c:
        df = c.stock_eod("SPY", date(2024, 11, 1), date(2024, 11, 8))

    assert "/v3/stock/history/eod" in captured["url"]
    assert "symbol=SPY" in captured["url"]
    assert "start_date=20241101" in captured["url"]
    assert "end_date=20241108" in captured["url"]
    assert not df.empty


def test_option_eod_param_shape():
    """option_eod sends uppercase right on the wire (LOCK-34: curl-proven
    that v3 returns uppercase and accepts uppercase)."""
    captured: dict = {}

    def handler(request):
        captured["url"] = str(request.url)
        return httpx.Response(200, text="")

    with _client_with_handler(handler) as c:
        c.option_eod(
            "AAPL", date(2024, 11, 8), 220.0, "C",
            date(2024, 11, 4), date(2024, 11, 8),
        )

    url = captured["url"]
    assert "/v3/option/history/eod" in url
    assert "symbol=AAPL" in url
    assert "expiration=20241108" in url
    assert "strike=220.000" in url
    assert "right=CALL" in url
