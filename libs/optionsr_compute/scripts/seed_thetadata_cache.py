"""Bootstrap the ThetaData parquet cache on the Modal Volume.

Seeds 1-minute equity bars and end-of-day option Greeks for the smoke
universe (SPY, QQQ) over the last lookback window. Idempotent: re-runs
skip writes when the parquet target already exists in the volume.

Usage:
    uv run python libs/optionsr_compute/scripts/seed_thetadata_cache.py \
        --symbols SPY QQQ --start 2020-01-01 --end 2026-01-01

The script can run locally (writing to a host directory) or inside Modal
via ``modal run`` once the volume is mounted under ``/cache/thetadata``.

ThetaData v3 conventions enforced by the adapter (see
``libs/optionsr_data/src/optionsr_data/adapters/thetadata_adapter.py``):
- /v3/ URL prefix
- ``symbol`` query parameter (not ``root``)
- lowercase ``right`` (``c`` / ``p``)
- 3-decimal strikes (``450.000``)
- ``ivl`` interval as ``"1m"``
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

logger = logging.getLogger("seed_thetadata_cache")

DEFAULT_SYMBOLS: tuple[str, ...] = ("SPY", "QQQ")
DEFAULT_START = dt.date(2020, 1, 1)
DEFAULT_END = dt.date.today()
DEFAULT_CACHE_ROOT = Path(os.environ.get("THETADATA_CACHE_ROOT", "/cache/thetadata"))


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=list(DEFAULT_SYMBOLS),
        help="Underlying symbols to seed (default: SPY QQQ)",
    )
    parser.add_argument(
        "--start",
        type=lambda s: dt.date.fromisoformat(s),
        default=DEFAULT_START,
        help="Inclusive start date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--end",
        type=lambda s: dt.date.fromisoformat(s),
        default=DEFAULT_END,
        help="Inclusive end date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--cache-root",
        type=Path,
        default=DEFAULT_CACHE_ROOT,
        help="Root directory for the ThetaData parquet cache",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan only; do not call ThetaData or write parquet files",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-fetch and overwrite parquet shards even if present",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="Logging level (DEBUG, INFO, WARNING, ERROR)",
    )
    return parser


def _trading_days(start: dt.date, end: dt.date) -> Iterable[dt.date]:
    """Yield calendar trading days (Mon-Fri) inclusive of both endpoints.

    Holidays are not filtered — ThetaData returns empty payloads on those
    days and the adapter records zero-row shards, which is the desired
    idempotent behaviour.
    """

    cur = start
    one = dt.timedelta(days=1)
    while cur <= end:
        if cur.weekday() < 5:
            yield cur
        cur += one


def _shard_path(
    cache_root: Path,
    *,
    feed: str,
    symbol: str,
    day: dt.date,
) -> Path:
    return cache_root / feed / symbol / f"{day.isoformat()}.parquet"


def _seed_equity_bars(
    adapter: Any,
    *,
    symbol: str,
    day: dt.date,
    cache_root: Path,
    force: bool,
    dry_run: bool,
) -> bool:
    """Fetch a single trading day of 1-minute bars and write to parquet.

    Returns True when the shard was newly written.
    """

    shard = _shard_path(cache_root, feed="equity_1m", symbol=symbol, day=day)
    if shard.exists() and not force:
        logger.debug("hit cache: %s", shard)
        return False
    if dry_run:
        logger.info("dry-run plan: %s", shard)
        return False

    rows = adapter.fetch_stock_minute_bars(
        symbol=symbol,
        start=day,
        end=day,
        interval="1m",
    )
    shard.parent.mkdir(parents=True, exist_ok=True)
    _write_parquet(rows, shard)
    logger.info("wrote %s (%d rows)", shard, len(rows))
    return True


def _seed_eod_greeks(
    adapter: Any,
    *,
    symbol: str,
    day: dt.date,
    cache_root: Path,
    force: bool,
    dry_run: bool,
) -> bool:
    """Fetch the EOD Greeks chain snapshot for ``symbol`` on ``day``."""

    shard = _shard_path(cache_root, feed="greeks_eod", symbol=symbol, day=day)
    if shard.exists() and not force:
        logger.debug("hit cache: %s", shard)
        return False
    if dry_run:
        logger.info("dry-run plan: %s", shard)
        return False

    rows = adapter.fetch_eod_greeks_chain(
        symbol=symbol,
        trade_date=day,
    )
    shard.parent.mkdir(parents=True, exist_ok=True)
    _write_parquet(rows, shard)
    logger.info("wrote %s (%d rows)", shard, len(rows))
    return True


def _write_parquet(rows: list[Any], shard: Path) -> None:
    """Serialise an iterable of dataclass rows into a parquet shard."""

    import pandas as pd

    if not rows:
        df = pd.DataFrame()
    elif hasattr(rows[0], "__dataclass_fields__"):
        import dataclasses

        df = pd.DataFrame([dataclasses.asdict(r) for r in rows])
    else:
        df = pd.DataFrame(rows)
    df.to_parquet(shard, index=False)


def _build_adapter() -> Any:
    from optionsr_data.adapters.thetadata_adapter import ThetaDataAdapter

    return ThetaDataAdapter()


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logger.info(
        "seed start: symbols=%s start=%s end=%s root=%s force=%s dry_run=%s",
        args.symbols,
        args.start,
        args.end,
        args.cache_root,
        args.force,
        args.dry_run,
    )

    adapter = None if args.dry_run else _build_adapter()
    written = 0
    skipped = 0
    for symbol in args.symbols:
        for day in _trading_days(args.start, args.end):
            for seed_fn in (_seed_equity_bars, _seed_eod_greeks):
                changed = seed_fn(
                    adapter,
                    symbol=symbol,
                    day=day,
                    cache_root=args.cache_root,
                    force=args.force,
                    dry_run=args.dry_run,
                )
                if changed:
                    written += 1
                else:
                    skipped += 1

    logger.info("seed complete: wrote=%d skipped=%d", written, skipped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
