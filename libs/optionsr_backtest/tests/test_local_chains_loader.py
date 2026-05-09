"""Tests for the M11.1 local-parquet chains adapter.

These tests target the additive ``load_chains_from_local`` block appended to
``libs/optionsr_backtest/src/optionsr_backtest/data_loader.py``. They are
designed to run from the optionsr-platform repo root via:

    PYTHONPATH=libs/optionsr_backtest/src python -m pytest \
        libs/optionsr_backtest/tests/test_local_chains_loader.py -v
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

# Make the data_loader importable when the test runs from the repo root.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_DATA_LOADER_SRC = _REPO_ROOT / 'libs' / 'optionsr_backtest' / 'src'
if str(_DATA_LOADER_SRC) not in sys.path:
    sys.path.insert(0, str(_DATA_LOADER_SRC))

from optionsr_backtest.data_loader import (  # noqa: E402
    CHAIN_COLUMNS_LOCAL,
    load_chains_from_local,
)


def _make_synth_chain(dates: list[pd.Timestamp], ticker: str = 'SPY') -> pd.DataFrame:
    """Build a synthetic 20-column chains frame for the given trading dates."""
    rows = []
    for d in dates:
        for strike in (400.0, 410.0, 420.0):
            for right in ('C', 'P'):
                rows.append({
                    'date': d,
                    'ticker': ticker,
                    'expiration': d + pd.Timedelta(days=30),
                    'strike': strike,
                    'right': right,
                    'open': 1.0, 'high': 1.2, 'low': 0.9, 'close': 1.1,
                    'volume': 100, 'oi': 500,
                    'bid': 1.05, 'ask': 1.15,
                    'delta': 0.5, 'gamma': 0.01, 'theta': -0.02,
                    'vega': 0.10, 'rho': 0.05,
                    'iv': 0.20, 'underlying_close': 410.0,
                })
    df = pd.DataFrame(rows)
    return df.loc[:, list(CHAIN_COLUMNS_LOCAL)]


def _write_month_parquet(
    root: Path, ticker: str, year: int, month: int, df: pd.DataFrame
) -> Path:
    out_dir = root / ticker / f'{year:04d}'
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f'{month:02d}.parquet'
    df.to_parquet(path, index=False)
    return path


def test_returns_canonical_columns(tmp_path: Path) -> None:
    dates = pd.bdate_range('2024-01-02', '2024-01-05')
    df = _make_synth_chain(list(dates))
    _write_month_parquet(tmp_path, 'SPY', 2024, 1, df)

    out = load_chains_from_local(
        'SPY', '2024-01-02', '2024-01-05', data_root=tmp_path
    )
    assert tuple(out.columns) == CHAIN_COLUMNS_LOCAL


def test_missing_month_returns_empty(tmp_path: Path) -> None:
    out = load_chains_from_local(
        'ZZZX', '2015-01-01', '2015-01-31', data_root=tmp_path
    )
    assert out.empty
    assert tuple(out.columns) == CHAIN_COLUMNS_LOCAL


def test_date_filter_inclusive_no_leakage(tmp_path: Path) -> None:
    dates = pd.bdate_range('2024-01-02', periods=60)
    df = _make_synth_chain(list(dates))
    # The 60 business days span Jan and Feb and possibly Mar; write per-month.
    df['_ym'] = df['date'].dt.to_period('M')
    for period, sub in df.groupby('_ym'):
        sub = sub.drop(columns=['_ym'])
        _write_month_parquet(
            tmp_path, 'SPY', period.year, period.month, sub
        )

    # Pick a 10-business-day window starting at the 11th business day.
    win_start = dates[10]
    win_end = dates[19]
    out = load_chains_from_local(
        'SPY', win_start, win_end, data_root=tmp_path
    )
    unique_dates = pd.to_datetime(out['date']).dt.normalize().unique()
    assert len(unique_dates) == 10
    assert pd.Timestamp(win_start).normalize() in unique_dates
    assert pd.Timestamp(win_end).normalize() in unique_dates


def test_ticker_uppercased_and_sorted(tmp_path: Path) -> None:
    dates = pd.bdate_range('2024-02-01', '2024-02-05')
    df = _make_synth_chain(list(dates), ticker='SPY')
    _write_month_parquet(tmp_path, 'SPY', 2024, 2, df)

    out = load_chains_from_local(
        'spy', '2024-02-01', '2024-02-05', data_root=tmp_path
    )
    assert (out['ticker'] == 'SPY').all()

    sort_cols = ['date', 'expiration', 'strike', 'right']
    expected = out.sort_values(by=sort_cols, kind='mergesort').reset_index(drop=True)
    pd.testing.assert_frame_equal(out.reset_index(drop=True), expected)


def test_loads_spy_january_2024_real() -> None:
    real_path = (
        Path.home() / 'optionsr-data' / 'theta' / 'chains_eod'
        / 'SPY' / '2024' / '01.parquet'
    )
    if not real_path.exists():
        pytest.skip(f'real SPY 2024-01 parquet not found at {real_path}')

    out = load_chains_from_local('SPY', '2024-01-01', '2024-01-31')
    assert len(out) > 50_000
    for c in CHAIN_COLUMNS_LOCAL:
        assert c in out.columns
