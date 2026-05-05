"""Tests for the v3 ThetaData client.

Uses ``httpx.MockTransport`` so the live terminal is never required.
Covers the four spec-mandated cases (list_expirations, list_strikes,
greeks_all parsing, HTTP 478 fail-fast) plus URL/param formatting and
retry classification.
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from scripts.m10_bulk_pull import thetadata_client as tc
from scripts.m10_bulk_pull.thetadata_client import (
    ThetaDataClient,
    ThetaDataPermissionError,
    ThetaDataRefactorError,
    ThetaDataSessionError,
    _fmt_right,
    _fmt_strike,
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
    [("C", "call"), ("P", "put"), ("call", "call"), ("PUT", "put"), ("Call", "call")],
)
def test_fmt_right_normalizes(raw, expected):
    assert _fmt_right(raw) == expected


def test_fmt_right_rejects_unknown():
    with pytest.raises(ValueError):
        _fmt_right("X")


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
# option_greeks_all (PRIMARY bulk fetcher)
# ---------------------------------------------------------------------------

def test_option_greeks_all_parses_panel_and_url():
    captured: dict = {}

    def handler(request):
        captured["url"] = str(request.url)
        body = (
            "symbol,expiration,strike,right,timestamp,bid,ask,delta,gamma,theta,vega,rho,"
            "implied_vol,underlying_price\n"
            "AAPL,2024-11-08,220.000,call,2024-11-04T14:30:00Z,1.20,1.25,0.55,0.04,-0.05,0.10,0.02,0.21,222.10\n"
            "AAPL,2024-11-08,220.000,call,2024-11-04T15:30:00Z,1.30,1.35,0.58,0.04,-0.05,0.11,0.02,0.20,222.50\n"
            "AAPL,2024-11-08,220.000,put,2024-11-04T14:30:00Z,0.80,0.85,-0.45,0.04,-0.04,0.10,-0.01,0.22,222.10\n"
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


# ---------------------------------------------------------------------------
# Status-code contract
# ---------------------------------------------------------------------------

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
    assert "right=call" in url
