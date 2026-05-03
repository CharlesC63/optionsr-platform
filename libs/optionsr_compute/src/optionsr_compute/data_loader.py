"""S3 ThetaData cache reader for the Modal-side backtest kernel.

Counterpart to ``optionsr_data.thetadata_to_s3``. Reads the v1 layout
described in ``docs/thetadata_s3_cache_schema.md`` and exposes
sleeve-friendly DataFrames.

Read path:

1. Resolve the partitions covering the requested date range.
2. For each partition, check the local Modal Volume cache; if missing or
   the SHA-256 doesn't match the manifest entry, download from S3 and
   atomically replace the local file.
3. Concat partitions into a single DataFrame, filter to the exact date
   window, and return.

The reader takes a ``boto3`` S3 client by injection so unit tests can
swap in moto without monkey-patching globals.
"""

from __future__ import annotations

import calendar
import datetime
import hashlib
import io
import json
import logging
import os
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)

UTC = datetime.UTC

DEFAULT_BUCKET = "optionsr-research-artifacts"
CACHE_PREFIX = "thetadata-cache/v1"
MANIFEST_KEY = f"{CACHE_PREFIX}/manifest.json"
DEFAULT_LOCAL_CACHE_DIR = "/cache/thetadata"


@dataclass(frozen=True)
class CacheManifestEntry:
    symbol: str
    dataset: str
    year: int
    month: int
    row_count: int
    sha256: str
    s3_key: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _enumerate_months(
    start: datetime.date, end: datetime.date
) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    if end < start:
        return out
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


def _partition_s3_key(symbol: str, dataset: str, year: int, month: int) -> str:
    return (
        f"{CACHE_PREFIX}/{dataset}/symbol={symbol}/"
        f"year={year:04d}/month={month:02d}/data.parquet"
    )


def _sha256_bytes(body: bytes) -> str:
    h = hashlib.sha256()
    h.update(body)
    return h.hexdigest()


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


# ---------------------------------------------------------------------------
# Reader
# ---------------------------------------------------------------------------


class ThetaCacheReader:
    """Read-through cache from S3 → Modal Volume → DataFrame.

    Parameters
    ----------
    bucket
        Source S3 bucket. Defaults to the research artifacts bucket.
    local_cache_dir
        Filesystem path mounted from the Modal Volume; defaults to the
        production mount path ``/cache/thetadata``.
    s3_client
        Optional pre-built boto3 client. When ``None``, the reader builds
        one lazily via ``boto3.Session()`` so credentials resolve from the
        Modal secret-injected environment.
    verify_sha256
        When ``True`` (default), refuses to use a local cached file whose
        SHA-256 does not match the manifest entry — instead re-downloads.
    """

    def __init__(
        self,
        bucket: str = DEFAULT_BUCKET,
        local_cache_dir: str = DEFAULT_LOCAL_CACHE_DIR,
        s3_client: Any | None = None,
        verify_sha256: bool = True,
    ) -> None:
        self._bucket = bucket
        self._local_cache_dir = local_cache_dir
        self._s3 = s3_client
        self._verify_sha256 = verify_sha256
        self._manifest: dict[str, CacheManifestEntry] | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public surface
    # ------------------------------------------------------------------

    def load_bars(
        self,
        symbol: str,
        start: str | datetime.date,
        end: str | datetime.date,
    ) -> pd.DataFrame:
        return self._load_range(symbol, "bars", start, end, date_col="date")

    def load_chains(
        self, symbol: str, asof_date: str | datetime.date
    ) -> pd.DataFrame:
        d = _coerce_date(asof_date)
        df = self._load_range(symbol, "options_chains", d, d, date_col="asof_date")
        return df

    def load_chains_range(
        self,
        symbol: str,
        start: str | datetime.date,
        end: str | datetime.date,
    ) -> pd.DataFrame:
        """Load EOD option chains across an inclusive date range.

        Used by per-sleeve backtest runners (sleeve_a2, sleeve_b1, ...)
        that walk the fold day-by-day and need to look up quotes for
        any asof_date in ``[start, end]``.
        """
        return self._load_range(
            symbol, "options_chains", start, end, date_col="asof_date"
        )

    def load_eod_greeks(
        self, symbol: str, asof_date: str | datetime.date
    ) -> pd.DataFrame:
        d = _coerce_date(asof_date)
        return self._load_range(symbol, "eod_greeks", d, d, date_col="asof_date")

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _client(self) -> Any:
        if self._s3 is None:
            import boto3

            self._s3 = boto3.Session().client("s3")
        return self._s3

    def _load_manifest(self) -> dict[str, CacheManifestEntry]:
        with self._lock:
            if self._manifest is not None:
                return self._manifest
            obj = self._client().get_object(Bucket=self._bucket, Key=MANIFEST_KEY)
            body = obj["Body"].read().decode("utf-8")
            payload = json.loads(body)
            out: dict[str, CacheManifestEntry] = {}
            for row in payload.get("entries", []):
                key = (
                    f"{row['symbol']}|{row['dataset']}|"
                    f"{int(row['year']):04d}|{int(row['month']):02d}"
                )
                out[key] = CacheManifestEntry(
                    symbol=row["symbol"],
                    dataset=row["dataset"],
                    year=int(row["year"]),
                    month=int(row["month"]),
                    row_count=int(row["row_count"]),
                    sha256=row["sha256"],
                    s3_key=row["s3_key"],
                )
            self._manifest = out
            return out

    def _load_range(
        self,
        symbol: str,
        dataset: str,
        start: str | datetime.date,
        end: str | datetime.date,
        *,
        date_col: str,
    ) -> pd.DataFrame:
        start_d = _coerce_date(start)
        end_d = _coerce_date(end)
        manifest = self._load_manifest()

        frames: list[pd.DataFrame] = []
        for year, month in _enumerate_months(start_d, end_d):
            key = f"{symbol}|{dataset}|{year:04d}|{month:02d}"
            entry = manifest.get(key)
            if entry is None:
                logger.warning(
                    "cache.miss.manifest",
                    extra={"symbol": symbol, "dataset": dataset, "year": year, "month": month},
                )
                continue
            df = self._load_partition(entry)
            if df is not None and not df.empty:
                frames.append(df)
        if not frames:
            return pd.DataFrame()
        df = pd.concat(frames, ignore_index=True)
        if date_col in df.columns:
            mask = (df[date_col] >= start_d) & (df[date_col] <= end_d)
            df = df.loc[mask].reset_index(drop=True)
        return df

    def _load_partition(self, entry: CacheManifestEntry) -> pd.DataFrame | None:
        local_path = os.path.join(
            self._local_cache_dir,
            entry.dataset,
            f"symbol={entry.symbol}",
            f"year={entry.year:04d}",
            f"month={entry.month:02d}",
            "data.parquet",
        )
        body = self._read_local_or_fetch(local_path, entry)
        if body is None:
            return None
        return pd.read_parquet(io.BytesIO(body), engine="pyarrow")

    def _read_local_or_fetch(
        self, local_path: str, entry: CacheManifestEntry
    ) -> bytes | None:
        if os.path.exists(local_path):
            with open(local_path, "rb") as f:
                body = f.read()
            if not self._verify_sha256 or _sha256_bytes(body) == entry.sha256:
                return body
            logger.warning(
                "cache.local.sha_mismatch",
                extra={"path": local_path, "expected": entry.sha256},
            )

        body = self._download(entry.s3_key)
        actual = _sha256_bytes(body)
        if self._verify_sha256 and actual != entry.sha256:
            raise ValueError(
                f"S3 partition {entry.s3_key} sha256 mismatch: "
                f"expected={entry.sha256} actual={actual}"
            )
        _ensure_dir(os.path.dirname(local_path))
        tmp = local_path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, local_path)
        return body

    def _download(self, key: str) -> bytes:
        obj = self._client().get_object(Bucket=self._bucket, Key=key)
        body = obj["Body"].read()
        if not isinstance(body, bytes):  # pragma: no cover — boto returns bytes
            body = bytes(body)
        return body


def _coerce_date(value: str | datetime.date) -> datetime.date:
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(value)


__all__ = [
    "CACHE_PREFIX",
    "DEFAULT_BUCKET",
    "DEFAULT_LOCAL_CACHE_DIR",
    "MANIFEST_KEY",
    "CacheManifestEntry",
    "ThetaCacheReader",
]


# Touch unused imports for static checkers (calendar/Iterable used by tests
# that import this module).
_ = (calendar, Iterable)
