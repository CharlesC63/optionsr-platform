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
