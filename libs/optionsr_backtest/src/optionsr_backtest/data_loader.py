"""OHLCV data loader.

Phase 1 reads from local parquet/CSV fixtures or invokes the
:mod:`optionsr_backtest.fixtures` synthetic generator. There are **no
network calls** in this iteration. The Massive / IBKR historical hooks
are documented but not wired — Phase 2 plugs in real historical loaders
that return the same DataFrame shape so everything downstream is
unchanged.

Bar shape contract (matches :mod:`fixtures.generate_ohlcv`):

* DatetimeIndex named ``ts``, UTC, monotonically increasing.
* Columns ``open`` ``high`` ``low`` ``close`` ``volume``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import structlog

from optionsr_backtest.fixtures import FixtureConfig, generate_ohlcv

logger = structlog.get_logger(__name__)

REQUIRED_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class LoadRequest:
    """Spec for a load request.

    Attributes:
        symbol: Single-name ticker (or "SPY"). Required for all sources.
        source: One of ``"synthetic"``, ``"parquet"``, ``"csv"``.
        path: For parquet/csv sources; path on disk to the bar file.
        start: Optional inclusive UTC start timestamp.
        end: Optional inclusive UTC end timestamp.
        fixture_config: Config used when ``source == "synthetic"``.
    """

    symbol: str
    source: str = "synthetic"
    path: Path | None = None
    start: pd.Timestamp | None = None
    end: pd.Timestamp | None = None
    fixture_config: FixtureConfig | None = None


def _validate(df: pd.DataFrame) -> None:
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"OHLCV DataFrame missing required columns: {missing}")
    if not df.index.is_monotonic_increasing:
        raise ValueError("OHLCV index must be monotonically increasing")
    if df.index.name != "ts":
        # Force the canonical index name. Many parquet/csv writers strip it.
        df.index.name = "ts"


def load_bars(request: LoadRequest) -> pd.DataFrame:
    """Load OHLCV bars per the request.

    Phase 2 hook: when Massive / IBKR historical is wired, add a new
    branch (``request.source == "massive"``) that calls a vendor-side
    fetcher and returns the same shape. Everything downstream is
    source-agnostic.

    Args:
        request: :class:`LoadRequest` describing what to load.

    Returns:
        A DataFrame matching the bar shape contract.

    Raises:
        ValueError: On bad request inputs or invalid loaded data.
        FileNotFoundError: When ``source ∈ {parquet, csv}`` and the path
            is missing.
    """
    log = logger.bind(symbol=request.symbol, source=request.source)
    if request.source == "synthetic":
        cfg = request.fixture_config or FixtureConfig(symbol=request.symbol)
        df = generate_ohlcv(cfg)
    elif request.source == "parquet":
        if request.path is None:
            raise ValueError("parquet source requires a path")
        if not Path(request.path).exists():
            raise FileNotFoundError(f"parquet not found: {request.path}")
        df = pd.read_parquet(request.path)
    elif request.source == "csv":
        if request.path is None:
            raise ValueError("csv source requires a path")
        if not Path(request.path).exists():
            raise FileNotFoundError(f"csv not found: {request.path}")
        df = pd.read_csv(request.path)
        # Heuristic: if the CSV has a ``ts`` column, promote it to index.
        if "ts" in df.columns:
            df["ts"] = pd.to_datetime(df["ts"], utc=True)
            df = df.set_index("ts")
    else:
        raise ValueError(f"unknown source {request.source!r}; expected synthetic|parquet|csv")

    # Force UTC tz-aware DatetimeIndex regardless of source.
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index, utc=True)
    elif df.index.tz is None:
        df.index = df.index.tz_localize("UTC")

    _validate(df)

    if request.start is not None:
        df = df[df.index >= pd.Timestamp(request.start, tz="UTC")]
    if request.end is not None:
        df = df[df.index <= pd.Timestamp(request.end, tz="UTC")]

    log.info("data_loader.loaded", n_bars=len(df))
    return df

# --- M11.1 BEGIN: local-parquet chains adapter ---
"""Local-parquet chains adapter for the optionsr backtest data loader.

This block is appended verbatim to ``libs/optionsr_backtest/src/optionsr_backtest/data_loader.py``
by the M11.1 apply script. It adds a ``load_chains_from_local`` entry point that
reads month-partitioned parquet files written by the Theta Data ingestion pipeline
under ``~/optionsr-data/theta/chains_eod/{TICKER}/{YYYY}/{MM}.parquet``.

The adapter is deliberately schema-strict: any drift in the canonical 20-column
chain schema raises ``KeyError`` so we fail loud rather than silently produce
backtests on partial data.
"""

from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import structlog

logger = structlog.get_logger(__name__)

# Canonical 20-column schema for local EOD options chains parquet files.
CHAIN_COLUMNS_LOCAL: tuple[str, ...] = (
    'date',
    'ticker',
    'expiration',
    'strike',
    'right',
    'open',
    'high',
    'low',
    'close',
    'volume',
    'oi',
    'bid',
    'ask',
    'delta',
    'gamma',
    'theta',
    'vega',
    'rho',
    'iv',
    'underlying_close',
)


def _m11_default_root() -> Path:
    """Return the default local-parquet data root.

    Returns:
        Path: ``~/optionsr-data/theta/chains_eod`` resolved against the user's
        home directory. Does not check for existence.
    """
    return Path.home() / 'optionsr-data' / 'theta' / 'chains_eod'


def _m11_months_in_range(
    start: pd.Timestamp, end: pd.Timestamp
) -> list[tuple[int, int]]:
    """Enumerate every (year, month) pair overlapping ``[start, end]`` inclusive.

    Args:
        start: Inclusive start timestamp.
        end: Inclusive end timestamp.

    Returns:
        list[tuple[int, int]]: Ordered list of (year, month) tuples covering
        the closed interval. If ``end < start`` the result is empty.
    """
    if end < start:
        return []
    months: list[tuple[int, int]] = []
    y, m = int(start.year), int(start.month)
    end_y, end_m = int(end.year), int(end.month)
    while (y, m) <= (end_y, end_m):
        months.append((y, m))
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1
    return months


def _m11_read_one_month(
    path: Path, start: pd.Timestamp, end: pd.Timestamp
) -> Optional[pd.DataFrame]:
    """Read a single month-partitioned chains parquet, filtered by date.

    Attempts pyarrow predicate-pushdown for the date filter. If the pushdown
    path raises (e.g. older parquet writers, statistics missing, schema
    mismatch), falls back to a full read followed by a pandas mask.

    Args:
        path: Absolute path to the month parquet file.
        start: Inclusive lower date bound.
        end: Inclusive upper date bound.

    Returns:
        Optional[pd.DataFrame]: The filtered chain rows, or ``None`` if the
        file does not exist on disk.
    """
    if not path.exists():
        return None

    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)

    try:
        filters = [('date', '>=', start_ts), ('date', '<=', end_ts)]
        table = pq.read_table(str(path), filters=filters)
        df = table.to_pandas()
    except Exception as exc:  # pragma: no cover - fallback path
        logger.warning(
            'm11_pushdown_failed_falling_back',
            path=str(path),
            error=str(exc),
        )
        df = pd.read_parquet(path)
        if 'date' in df.columns:
            mask_dates = pd.to_datetime(df['date'])
            mask = (mask_dates >= start_ts) & (mask_dates <= end_ts)
            df = df.loc[mask].copy()

    return df


def load_chains_from_local(
    ticker: str,
    start,
    end,
    data_root: Optional[Path] = None,
) -> pd.DataFrame:
    """Load EOD option chains for ``ticker`` between ``start`` and ``end`` inclusive.

    Reads month-partitioned parquet files from
    ``{data_root}/{TICKER}/{YYYY}/{MM:02d}.parquet`` and concatenates the slices
    overlapping the requested date range. The schema is strictly validated
    against :data:`CHAIN_COLUMNS_LOCAL`; missing columns raise ``KeyError``.

    Args:
        ticker: Underlying symbol. Coerced to upper-case and stripped.
        start: Inclusive start date (anything ``pd.Timestamp`` accepts).
        end: Inclusive end date.
        data_root: Optional override for the parquet root. Defaults to
            :func:`_m11_default_root`.

    Returns:
        pd.DataFrame: Chains with columns matching :data:`CHAIN_COLUMNS_LOCAL`,
        sorted by ``(date, expiration, strike, right)``. If no months are
        available, an empty DataFrame with the canonical columns is returned.

    Raises:
        KeyError: If concatenated frames are missing any canonical column
            (loud failure on schema drift).
    """
    ticker = ticker.upper().strip()
    start = pd.Timestamp(start)
    end = pd.Timestamp(end)

    if data_root is None:
        data_root = _m11_default_root()
    data_root = Path(data_root)

    frames: list[pd.DataFrame] = []
    for (y, m) in _m11_months_in_range(start, end):
        path = data_root / ticker / f'{y:04d}' / f'{m:02d}.parquet'
        df = _m11_read_one_month(path, start, end)
        if df is None:
            logger.warning(
                'm11_month_parquet_missing',
                ticker=ticker,
                year=y,
                month=m,
                path=str(path),
            )
            continue
        frames.append(df)

    if not frames:
        logger.warning(
            'm11_no_data_in_range',
            ticker=ticker,
            start=str(start),
            end=str(end),
        )
        empty = pd.DataFrame({c: pd.Series(dtype='object') for c in CHAIN_COLUMNS_LOCAL})
        return empty

    out = pd.concat(frames, axis=0, ignore_index=True)

    # Backfill ticker column from arg if absent before schema check.
    if 'ticker' not in out.columns:
        out['ticker'] = ticker

    missing = [c for c in CHAIN_COLUMNS_LOCAL if c not in out.columns]
    if missing:
        raise KeyError(
            f'm11 local chains parquet missing canonical columns: {missing}'
        )

    # Dtype coercion ------------------------------------------------------
    float_cols = (
        'strike', 'open', 'high', 'low', 'close',
        'bid', 'ask', 'delta', 'gamma', 'theta', 'vega', 'rho',
        'iv', 'underlying_close',
    )
    for c in float_cols:
        out[c] = pd.to_numeric(out[c], errors='coerce').astype(np.float64)

    for c in ('volume', 'oi'):
        out[c] = pd.to_numeric(out[c], errors='coerce').astype('Int64')

    out['date'] = pd.to_datetime(out['date']).astype('datetime64[ns]')
    out['expiration'] = pd.to_datetime(out['expiration']).astype('datetime64[ns]')

    out['right'] = out['right'].astype(str).str.strip().str.upper().str[0]
    out['ticker'] = out['ticker'].astype(str).str.upper().str.strip()

    # Reorder to canonical schema and sort.
    out = out.loc[:, list(CHAIN_COLUMNS_LOCAL)].copy()
    out = out.sort_values(
        by=['date', 'expiration', 'strike', 'right'],
        kind='mergesort',
    ).reset_index(drop=True)

    logger.info(
        'm11_local_chains_loaded',
        ticker=ticker,
        rows=len(out),
        start=str(start),
        end=str(end),
    )
    return out

# --- M11.1 END ---
