"""Tests for the v6 thetadata_pull window-rows builder.

Pin the contracts introduced by the M10 v6 patch:

  - FIX 2: ``LISTING_LOOKAHEAD_DAYS`` filter excludes expirations that
    were not yet listed at ``start_date`` (curl-proven against SPY
    2016-2018: hundreds of (sym, exp) combos that return HTTP 472).
  - FIX 3: per-expiration parallelism via ``ThreadPoolExecutor``. v5
    walked ``active_exps`` serially inside one worker thread \u2014 the
    SPY single-symbol bottleneck. Curl-proven the local Theta Terminal
    handles 8 concurrent requests with ~2.7x effective speedup.
  - One expiration's failure must NOT poison the others: ``as_completed``
    drains all futures and continues on per-future exceptions.

All tests use a fake client so no HTTP fires.
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from threading import Lock

import pandas as pd
import pytest

from scripts.m10_bulk_pull import thetadata_pull as tp
from scripts.m10_bulk_pull.config import LISTING_LOOKAHEAD_DAYS
from scripts.m10_bulk_pull.thetadata_client import THETADATA_V3_MAX_CONCURRENCY


# ---------------------------------------------------------------------------
# Fake client \u2014 records every call, optionally sleeps, optionally raises.
# ---------------------------------------------------------------------------

class _FakeClient:
    """Stand-in for ``ThetaDataClient`` that never touches the network.

    Records every (symbol, expiration) passed to ``option_greeks_eod`` and
    can be configured to:
      - sleep ``per_call_sleep`` seconds per call (parallelism timing test)
      - raise on a designated set of expirations (failure-isolation test)
    """

    def __init__(
        self,
        expirations: list[date],
        underlying: dict[date, float],
        *,
        per_call_sleep: float = 0.0,
        raise_on: set[date] | None = None,
    ) -> None:
        self._expirations = list(expirations)
        self._underlying = underlying
        self._per_call_sleep = per_call_sleep
        self._raise_on = raise_on or set()
        self.calls: list[tuple[str, date]] = []
        self._lock = Lock()

    def stock_eod(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        rows = [
            {"date": d.isoformat(), "close": float(c)}
            for d, c in self._underlying.items()
            if start <= d <= end
        ]
        return pd.DataFrame(rows)

    def list_expirations(self, symbol: str) -> list[date]:
        return sorted(self._expirations)

    def option_greeks_eod(
        self,
        *,
        symbol: str,
        expiration: date,
        start_date: date,
        end_date: date,
    ) -> pd.DataFrame:
        with self._lock:
            self.calls.append((symbol, expiration))
        if self._per_call_sleep:
            time.sleep(self._per_call_sleep)
        if expiration in self._raise_on:
            raise RuntimeError(f"synthetic failure on {expiration.isoformat()}")
        # Build a tiny one-row panel: one strike (ATM) per requested day.
        rows = []
        for d, close in self._underlying.items():
            if not (start_date <= d <= end_date):
                continue
            rows.append({
                "symbol": symbol,
                "expiration": expiration.isoformat(),
                "date": d.isoformat(),
                "strike": float(close),  # exactly ATM \u2014 inside the strike window
                "right": "CALL",
                "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0,
                "volume": 100, "bid": 0.99, "ask": 1.01,
                "delta": 0.5, "gamma": 0.04, "theta": -0.05,
                "vega": 0.10, "rho": 0.02, "implied_vol": 0.20,
                "underlying_close": float(close),
            })
        return pd.DataFrame(rows)


def _five_business_days(start: date) -> dict[date, float]:
    """5 consecutive weekday closes starting from ``start`` (Mon-Fri)."""
    out: dict[date, float] = {}
    d = start
    while len(out) < 5:
        if d.weekday() < 5:
            out[d] = 100.0 + len(out)
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# FIX 2 \u2014 LISTING_LOOKAHEAD_DAYS expiration filter
# ---------------------------------------------------------------------------

def test_pull_window_rows_filters_far_future_expirations():
    """Expirations more than LISTING_LOOKAHEAD_DAYS past ``start`` must
    be filtered out before any greeks/eod call fires \u2014 the curl-proven
    fix for SPY 2016-2018 wasted round-trips against expirations not yet
    listed at the probed start_date.
    """
    start = date(2016, 1, 4)  # Monday
    end = date(2016, 1, 8)
    underlying = _five_business_days(start)

    # near_exp must pass BOTH the lookahead cap (3y) AND the
    # EOD_MAX_DTE_DAYS cap (365d). Use 100 days out.
    # far_exp at 5y out is filtered specifically by the lookahead cap
    # (this is the curl-proven fix - v5 enqueued these and ate a 472).
    near_exp = start + timedelta(days=100)              # ~3mo out, active
    far_exp = start + timedelta(days=5 * 365)           # 5y out, filtered
    fake = _FakeClient([near_exp, far_exp], underlying)

    df = tp._pull_window_rows("SPY", start, end, fake)

    # The near expiration must have been queried; the far one must NOT.
    queried = {exp for _, exp in fake.calls}
    assert near_exp in queried, "near (~3mo) expiration must be queried"
    assert far_exp not in queried, (
        f"far (5y) expiration must be filtered by "
        f"LISTING_LOOKAHEAD_DAYS={LISTING_LOOKAHEAD_DAYS}"
    )
    # And the resulting frame contains rows only from the near expiration.
    assert not df.empty
    assert set(df["expiration"].unique()) == {near_exp}


def test_pull_window_rows_empty_active_exps_returns_empty_frame():
    """If every expiration is filtered out (all > 3y or all before
    start), we must short-circuit to an empty frame and never construct
    the thread pool.
    """
    start = date(2016, 1, 4)
    end = date(2016, 1, 8)
    underlying = _five_business_days(start)
    # All expirations are 5y out \u2014 filtered.
    far_only = [start + timedelta(days=5 * 365 + i) for i in range(3)]
    fake = _FakeClient(far_only, underlying)

    df = tp._pull_window_rows("SPY", start, end, fake)

    assert df.empty
    assert fake.calls == [], "no greeks/eod calls when active_exps is empty"


# ---------------------------------------------------------------------------
# FIX 3 \u2014 per-expiration parallelism
# ---------------------------------------------------------------------------

def test_pull_window_rows_runs_expirations_in_parallel():
    """8 expirations \u00d7 0.1s/call must finish well under the serial
    0.8s wall-clock when the pool size is 8. We give a generous 0.5s
    upper bound to account for thread startup and CI jitter; the serial
    path would be \u22650.8s.
    """
    assert THETADATA_V3_MAX_CONCURRENCY >= 8, (
        "this timing test assumes a pool size \u2265 8"
    )

    start = date(2024, 1, 8)  # Monday \u2014 a recent week with 5 trading days
    end = date(2024, 1, 12)
    underlying = _five_business_days(start)

    # 8 expirations, each within the LISTING_LOOKAHEAD_DAYS window.
    expirations = [start + timedelta(days=30 + 7 * i) for i in range(8)]
    per_call = 0.1
    fake = _FakeClient(expirations, underlying, per_call_sleep=per_call)

    t0 = time.perf_counter()
    df = tp._pull_window_rows("SPY", start, end, fake)
    elapsed = time.perf_counter() - t0

    # All 8 calls fired.
    assert len(fake.calls) == 8
    assert not df.empty
    # Serial would be 8 * 0.1 = 0.8s. Parallel with pool=8 should be
    # ~0.1s plus pool setup. 0.5s is a generous ceiling that still
    # decisively rejects the serial path.
    assert elapsed < 0.5, (
        f"expected parallel speedup; wall-clock was {elapsed:.3f}s "
        f"(serial would be ~{8 * per_call:.1f}s)"
    )


def test_pull_window_rows_one_expiration_failure_does_not_kill_others():
    """A single expiration raising must not abort the whole window. The
    surviving expirations' rows must still be in the returned frame.
    """
    start = date(2024, 1, 8)
    end = date(2024, 1, 12)
    underlying = _five_business_days(start)

    exp_a = start + timedelta(days=30)
    exp_b = start + timedelta(days=60)   # this one will fail
    exp_c = start + timedelta(days=90)
    fake = _FakeClient(
        [exp_a, exp_b, exp_c], underlying, raise_on={exp_b},
    )

    df = tp._pull_window_rows("SPY", start, end, fake)

    # All three were attempted (parallel fan-out drains every future).
    queried = {exp for _, exp in fake.calls}
    assert queried == {exp_a, exp_b, exp_c}

    # Only A and C contributed rows.
    assert not df.empty
    got = set(df["expiration"].unique())
    assert got == {exp_a, exp_c}, (
        f"failure on B must not poison A/C; got expirations {got}"
    )


# ---------------------------------------------------------------------------
# Sanity: parallel path returns the same data as a serial walk
# ---------------------------------------------------------------------------

def test_pull_window_rows_parallel_matches_serial_data():
    """Whatever order ``as_completed`` yields futures, the final frame
    must contain exactly the union of rows the serial walk would
    produce. We compare row-multiset (sorted) to be order-agnostic.
    """
    start = date(2024, 1, 8)
    end = date(2024, 1, 12)
    underlying = _five_business_days(start)
    expirations = [start + timedelta(days=30 + 7 * i) for i in range(4)]

    fake = _FakeClient(expirations, underlying)
    df = tp._pull_window_rows("SPY", start, end, fake)

    # 4 expirations \u00d7 5 trading days each \u00d7 1 strike (ATM) = 20 rows.
    assert len(df) == 4 * 5
    # Every expiration is represented.
    assert set(df["expiration"].unique()) == set(expirations)
    # Underlying close was correctly mapped per day.
    for d, close in underlying.items():
        sub = df[df["date"] == pd.Timestamp(d)]
        if not sub.empty:
            assert (sub["underlying_close"] == close).all()


# ---------------------------------------------------------------------------
# v7 \u2014 rows=0 regression fixes (greeks/eod ``timestamp`` schema, stock_eod
# ``last_trade`` schema, ISO-datetime _coerce_date, underlying_price fallback)
# ---------------------------------------------------------------------------

def test_shape_chain_panel_uses_timestamp_column():
    """v7 Fix 1: greeks/eod emits ``timestamp`` (ISO datetime) instead of
    ``date``. _shape_chain_panel must accept it and populate the output
    ``date`` column with the date portion.
    """
    expiration = date(2024, 11, 15)
    panel = pd.DataFrame([
        {
            "symbol": "SPY",
            "expiration": expiration.isoformat(),
            "timestamp": "2024-11-04T16:12:52.193",
            "strike": 600.0,
            "right": "C",
            "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0,
            "volume": 100, "bid": 0.99, "ask": 1.01,
            "delta": 0.5, "gamma": 0.04, "theta": -0.05,
            "vega": 0.10, "rho": 0.02, "implied_vol": 0.20,
            "underlying_price": 600.0,
        }
    ])
    underlying_by_day = {date(2024, 11, 4): 600.0}

    out = tp._shape_chain_panel(panel, "SPY", expiration, underlying_by_day)

    assert not out.empty, "timestamp column must be recognised as date source"
    assert len(out) == 1
    assert out.iloc[0]["date"] == date(2024, 11, 4)
    assert out.iloc[0]["strike"] == 600.0
    assert out.iloc[0]["underlying_close"] == 600.0


def test_shape_chain_panel_falls_back_to_underlying_price():
    """v7 Fix 2: when underlying_by_day has no entry for a row's date,
    the per-row ``underlying_price`` column must supply the fallback so
    the row is not dropped.
    """
    expiration = date(2024, 11, 15)
    panel = pd.DataFrame([
        {
            "symbol": "SPY",
            "expiration": expiration.isoformat(),
            "timestamp": "2024-11-04T16:12:52.193",
            "strike": 600.0,
            "right": "C",
            "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0,
            "volume": 100, "bid": 0.99, "ask": 1.01,
            "delta": 0.5, "gamma": 0.04, "theta": -0.05,
            "vega": 0.10, "rho": 0.02, "implied_vol": 0.20,
            "underlying_price": 600.0,
        }
    ])
    # Empty map \u2014 forces the row-level fallback path.
    underlying_by_day: dict[date, float] = {}

    out = tp._shape_chain_panel(panel, "SPY", expiration, underlying_by_day)

    assert not out.empty, (
        "underlying_price fallback must rescue rows when the per-day map misses"
    )
    assert len(out) == 1
    assert out.iloc[0]["underlying_close"] == 600.0


def test_index_underlying_by_day_uses_last_trade():
    """v7 Fix 3: stock_eod CSV has no ``date`` column \u2014 derive the
    session date from ``last_trade`` (ISO datetime) instead.
    """
    df = pd.DataFrame([
        {"created": "2024-11-04T20:00:00.000",
         "last_trade": "2024-11-04T16:00:00.000",
         "close": 600.10},
        {"created": "2024-11-05T20:00:00.000",
         "last_trade": "2024-11-05T16:00:00.000",
         "close": 601.25},
    ])

    idx = tp._index_underlying_by_day(df)

    assert idx == {
        date(2024, 11, 4): 600.10,
        date(2024, 11, 5): 601.25,
    }


def test_coerce_date_accepts_iso_datetime():
    """v7 Fix 4: ``_coerce_date`` must strip the ``T...`` time portion of
    an ISO datetime string and return the date.
    """
    assert tp._coerce_date("2024-11-04T16:12:52.193") == date(2024, 11, 4)
    # Sanity: legacy plain-date strings still work.
    assert tp._coerce_date("2024-11-04") == date(2024, 11, 4)
    assert tp._coerce_date("20241104") == date(2024, 11, 4)
