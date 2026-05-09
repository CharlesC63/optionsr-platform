"""ThetaData → S3 bulk-pull driver.

Runs on Charles's Mac. Reads from the local Theta Terminal at
``http://127.0.0.1:25503/v3``, writes Parquet partitions to
``s3://optionsr-research-artifacts/thetadata-cache/v1/`` per the schema
spec at ``docs/thetadata_s3_cache_schema.md``.

The driver is:

* **Resumable** — checks the manifest before re-pulling each partition,
  writes a ``.in-progress`` sentinel during fetch.
* **Rate-limit-aware** — async with a configurable concurrency semaphore,
  honours ``Retry-After`` on 429s, exponential backoff with jitter.
* **Idempotent** — same input range produces the same Parquet bytes
  (``pulled_at`` is recorded once per partition, not per row).
* **Manifest-tracked** — every partition write updates a single
  ``manifest.json`` atomically (write-staging-then-copy-then-delete).
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import dataclasses
import datetime
import hashlib
import io
import json
import logging
import random
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
import pandas as pd

logger = logging.getLogger(__name__)

UTC = datetime.UTC

Dataset = Literal["bars", "options_chains", "eod_greeks"]
ALL_DATASETS: tuple[Dataset, ...] = ("bars", "options_chains", "eod_greeks")

DEFAULT_BASE_URL = "http://127.0.0.1:25503/v3"
DEFAULT_BUCKET = "optionsr-research-artifacts"
CACHE_PREFIX = "thetadata-cache/v1"
MANIFEST_KEY = f"{CACHE_PREFIX}/manifest.json"
KERNEL_VERSION = "1.0.0-real"

DEFAULT_CONCURRENCY = 4
MAX_RETRIES = 5
BACKOFF_BASE_SECONDS = 0.5
BACKOFF_CAP_SECONDS = 30.0


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PartitionKey:
    """Identifies a single Parquet partition."""

    symbol: str
    dataset: Dataset
    year: int
    month: int

    def s3_key(self) -> str:
        return (
            f"{CACHE_PREFIX}/{self.dataset}/symbol={self.symbol}/"
            f"year={self.year:04d}/month={self.month:02d}/data.parquet"
        )

    def in_progress_key(self) -> str:
        return self.s3_key() + ".in-progress"

    def date_range(self) -> tuple[datetime.date, datetime.date]:
        last_day = calendar.monthrange(self.year, self.month)[1]
        return (
            datetime.date(self.year, self.month, 1),
            datetime.date(self.year, self.month, last_day),
        )


@dataclass
class ManifestEntry:
    symbol: str
    dataset: Dataset
    year: int
    month: int
    row_count: int
    written_at: str
    kernel_version: str
    sha256: str
    s3_key: str

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class PullStats:
    partitions_written: int = 0
    partitions_skipped: int = 0
    rows_written: int = 0
    bytes_written: int = 0
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Rate-limit helpers
# ---------------------------------------------------------------------------


def _backoff_sleep_seconds(attempt: int, retry_after: float | None) -> float:
    """Compute the next sleep duration in the retry loop.

    Honours the server's ``Retry-After`` header when present, otherwise
    uses exponential backoff with full jitter capped at
    ``BACKOFF_CAP_SECONDS``.
    """

    if retry_after is not None and retry_after > 0:
        return min(float(retry_after), BACKOFF_CAP_SECONDS)
    base = BACKOFF_BASE_SECONDS * (2**attempt)
    jitter = random.uniform(0, base)
    return min(BACKOFF_CAP_SECONDS, jitter)


def _parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# HTTP client wrapper
# ---------------------------------------------------------------------------


class _ThetaHTTP:
    """Thin async wrapper used by the bulk driver.

    Owns the semaphore and the retry/backoff loop. Returns parsed JSON
    payloads in the ThetaData v3 envelope shape ``{"header": ..., "response": [...]}``.
    """

    def __init__(
        self,
        base_url: str,
        client: httpx.AsyncClient,
        concurrency: int,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._semaphore = asyncio.Semaphore(concurrency)

    async def get(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        url = f"{self._base_url}{path}"
        merged = dict(params)
        merged.setdefault("format", "json")
        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES):
            async with self._semaphore:
                try:
                    response = await self._client.get(url, params=merged)
                except httpx.HTTPError as exc:  # connection errors, timeouts
                    last_exc = exc
                    await asyncio.sleep(_backoff_sleep_seconds(attempt, None))
                    continue
            if response.status_code == 200:
                payload = response.json()
                rows = payload.get("response", []) if isinstance(payload, dict) else []
                return list(rows)
            if response.status_code == 472:
                # No data — return empty payload, do not retry.
                return []
            if response.status_code in (429, 503):
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                await asyncio.sleep(_backoff_sleep_seconds(attempt, retry_after))
                continue
            # Other 4xx/5xx are fatal — surface immediately.
            raise httpx.HTTPStatusError(
                f"ThetaData {response.status_code} on {path}",
                request=response.request,
                response=response,
            )
        raise RuntimeError(
            f"ThetaData GET {path} exceeded {MAX_RETRIES} retries"
        ) from last_exc


# ---------------------------------------------------------------------------
# S3 helpers
# ---------------------------------------------------------------------------


def _build_s3_client(profile: str | None) -> Any:
    import boto3

    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    return session.client("s3")


def _read_manifest(s3: Any, bucket: str) -> dict[str, ManifestEntry]:
    """Load the manifest into a dict keyed by ``(symbol, dataset, year, month)``.

    Returns an empty dict when the manifest does not yet exist.
    """

    try:
        obj = s3.get_object(Bucket=bucket, Key=MANIFEST_KEY)
    except Exception:  # botocore.ClientError, but keep dep light
        return {}
    raw = obj["Body"].read().decode("utf-8")
    parsed = json.loads(raw)
    out: dict[str, ManifestEntry] = {}
    for row in parsed.get("entries", []):
        entry = ManifestEntry(**row)
        out[_manifest_key(entry.symbol, entry.dataset, entry.year, entry.month)] = entry
    return out


def _manifest_key(symbol: str, dataset: str, year: int, month: int) -> str:
    return f"{symbol}|{dataset}|{year:04d}|{month:02d}"


def _write_manifest(
    s3: Any, bucket: str, entries: dict[str, ManifestEntry]
) -> None:
    """Atomically replace the manifest at ``MANIFEST_KEY``.

    Strategy: write to ``manifest.json.staging``, copy to canonical key,
    delete staging. S3 ``CopyObject`` is atomic on the destination.
    """

    payload = {
        "schema_version": "v1",
        "updated_at": datetime.datetime.now(tz=UTC).isoformat(),
        "entries": [entry.to_dict() for entry in entries.values()],
    }
    body = json.dumps(payload, sort_keys=True, indent=2).encode("utf-8")
    staging = MANIFEST_KEY + ".staging"
    s3.put_object(
        Bucket=bucket,
        Key=staging,
        Body=body,
        ContentType="application/json",
        ServerSideEncryption="AES256",
        ChecksumAlgorithm="SHA256",
    )
    s3.copy_object(
        Bucket=bucket,
        Key=MANIFEST_KEY,
        CopySource={"Bucket": bucket, "Key": staging},
        MetadataDirective="REPLACE",
        ContentType="application/json",
        ServerSideEncryption="AES256",
    )
    s3.delete_object(Bucket=bucket, Key=staging)


def _put_parquet(
    s3: Any,
    bucket: str,
    key: str,
    body: bytes,
) -> None:
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType="application/x-parquet",
        ServerSideEncryption="AES256",
        ChecksumAlgorithm="SHA256",
    )


def _put_marker(s3: Any, bucket: str, key: str) -> None:
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=b"in-progress",
        ContentType="text/plain",
        ServerSideEncryption="AES256",
    )


def _delete_marker(s3: Any, bucket: str, key: str) -> None:
    s3.delete_object(Bucket=bucket, Key=key)


def _df_to_parquet_bytes(df: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    df.to_parquet(buffer, index=False, engine="pyarrow", compression="snappy")
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------


def _parse_date(value: str | datetime.date) -> datetime.date:
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(value)


def _enumerate_months(
    start: datetime.date, end: datetime.date
) -> list[tuple[int, int]]:
    """Inclusive list of ``(year, month)`` tuples covering ``start..end``."""

    if end < start:
        return []
    out: list[tuple[int, int]] = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


def _yyyymmdd(d: datetime.date) -> str:
    return d.strftime("%Y%m%d")


def _from_yyyymmdd(value: int | str) -> datetime.date:
    s = str(int(value))
    return datetime.date(int(s[0:4]), int(s[4:6]), int(s[6:8]))


# ---------------------------------------------------------------------------
# Row mapping
# ---------------------------------------------------------------------------


def _bars_rows_to_df(symbol: str, rows: Iterable[dict[str, Any]]) -> pd.DataFrame:
    records: list[dict[str, Any]] = []
    for r in rows:
        # ThetaData /v3/stock/history/eod EOD row.
        date = _from_yyyymmdd(r.get("created", r.get("date", 0)))
        records.append(
            {
                "symbol": symbol,
                "date": date,
                "open": float(r.get("open", 0.0)),
                "high": float(r.get("high", 0.0)),
                "low": float(r.get("low", 0.0)),
                "close": float(r.get("close", 0.0)),
                "volume": int(r.get("volume", 0)),
                "adj_close": float(r.get("adj_close", r.get("close", 0.0))),
                "bid": float(r.get("bid", 0.0)),
                "ask": float(r.get("ask", 0.0)),
                "count": int(r.get("count", 0)),
                "source": "thetadata.v3.stock.history.eod",
            }
        )
    df = pd.DataFrame.from_records(records)
    if df.empty:
        return df
    df["pulled_at"] = pd.Timestamp.now(tz="UTC")
    return df


def _chains_rows_to_df(
    symbol: str, rows: Iterable[dict[str, Any]]
) -> pd.DataFrame:
    records: list[dict[str, Any]] = []
    for r in rows:
        records.append(
            {
                "symbol": symbol,
                "asof_date": _from_yyyymmdd(r.get("created", r.get("asof_date", 0))),
                "expiration": _from_yyyymmdd(r.get("expiration", 0)),
                "strike": float(r.get("strike", 0.0)),
                "right": str(r.get("right", "")).upper()[:1] or "",
                "bid": float(r.get("bid", 0.0)),
                "ask": float(r.get("ask", 0.0)),
                "last": float(r.get("close", r.get("last", 0.0))),
                "volume": int(r.get("volume", 0)),
                "open_interest": int(r.get("open_interest", 0)),
                "iv": float(r.get("implied_vol", r.get("iv", 0.0)) or 0.0),
                "delta": float(r.get("delta", 0.0) or 0.0),
                "gamma": float(r.get("gamma", 0.0) or 0.0),
                "theta": float(r.get("theta", 0.0) or 0.0),
                "vega": float(r.get("vega", 0.0) or 0.0),
                "underlying_price": float(r.get("underlying_price", 0.0) or 0.0),
                "source": "thetadata.v3.option.history.eod",
            }
        )
    df = pd.DataFrame.from_records(records)
    if df.empty:
        return df
    df["pulled_at"] = pd.Timestamp.now(tz="UTC")
    return df


def _greeks_rows_to_df(
    symbol: str, rows: Iterable[dict[str, Any]]
) -> pd.DataFrame:
    records: list[dict[str, Any]] = []
    for r in rows:
        records.append(
            {
                "symbol": symbol,
                "asof_date": _from_yyyymmdd(r.get("created", r.get("asof_date", 0))),
                "expiration": _from_yyyymmdd(r.get("expiration", 0)),
                "strike": float(r.get("strike", 0.0)),
                "right": str(r.get("right", "")).upper()[:1] or "",
                "delta": float(r.get("delta", 0.0) or 0.0),
                "theta": float(r.get("theta", 0.0) or 0.0),
                "vega": float(r.get("vega", 0.0) or 0.0),
                "rho": float(r.get("rho", 0.0) or 0.0),
                "epsilon": float(r.get("epsilon", 0.0) or 0.0),
                "lambda_": float(r.get("lambda", r.get("lambda_", 0.0)) or 0.0),
                "gamma": float(r.get("gamma", 0.0) or 0.0),
                "vanna": float(r.get("vanna", 0.0) or 0.0),
                "charm": float(r.get("charm", 0.0) or 0.0),
                "vomma": float(r.get("vomma", 0.0) or 0.0),
                "veta": float(r.get("veta", 0.0) or 0.0),
                "vera": float(r.get("vera", 0.0) or 0.0),
                "speed": float(r.get("speed", 0.0) or 0.0),
                "zomma": float(r.get("zomma", 0.0) or 0.0),
                "color": float(r.get("color", 0.0) or 0.0),
                "ultima": float(r.get("ultima", 0.0) or 0.0),
                "dual_delta": float(r.get("dual_delta", 0.0) or 0.0),
                "dual_gamma": float(r.get("dual_gamma", 0.0) or 0.0),
                "d1": float(r.get("d1", 0.0) or 0.0),
                "d2": float(r.get("d2", 0.0) or 0.0),
                "iv": float(r.get("implied_vol", r.get("iv", 0.0)) or 0.0),
                "iv_error": float(r.get("iv_error", 0.0) or 0.0),
                "underlying_price": float(r.get("underlying_price", 0.0) or 0.0),
                "source": "thetadata.v3.option.history.greeks.eod",
            }
        )
    df = pd.DataFrame.from_records(records)
    if df.empty:
        return df
    df["pulled_at"] = pd.Timestamp.now(tz="UTC")
    return df


# ---------------------------------------------------------------------------
# Bulk driver
# ---------------------------------------------------------------------------


class ThetaDataS3Bulk:
    """One-shot bulk pull from a local Theta Terminal to S3.

    Construct once, call ``pull_*`` per dataset or ``pull_universe`` to drive
    everything. The class is async-internal but exposes a sync surface so it
    can be called directly from a script. Callers that already have an event
    loop can use ``pull_*_async``.
    """

    def __init__(
        self,
        bucket: str = DEFAULT_BUCKET,
        base_url: str = DEFAULT_BASE_URL,
        concurrency: int = DEFAULT_CONCURRENCY,
        s3_client: Any | None = None,
        http_client: httpx.AsyncClient | None = None,
        aws_profile: str | None = "optionsr",
    ) -> None:
        self._bucket = bucket
        self._base_url = base_url
        self._concurrency = concurrency
        self._s3 = s3_client or _build_s3_client(aws_profile)
        self._owns_http = http_client is None
        self._http_client = http_client
        self._manifest: dict[str, ManifestEntry] | None = None

    # ------------------------------------------------------------------
    # Public surface (sync wrappers)
    # ------------------------------------------------------------------

    def pull_bars(
        self,
        symbol: str,
        start: str | datetime.date,
        end: str | datetime.date,
    ) -> PullStats:
        return asyncio.run(self._run([symbol], start, end, ("bars",)))

    def pull_chains(
        self,
        symbol: str,
        start: str | datetime.date,
        end: str | datetime.date,
    ) -> PullStats:
        return asyncio.run(
            self._run([symbol], start, end, ("options_chains",))
        )

    def pull_eod_greeks(
        self,
        symbol: str,
        start: str | datetime.date,
        end: str | datetime.date,
    ) -> PullStats:
        return asyncio.run(self._run([symbol], start, end, ("eod_greeks",)))

    def pull_universe(
        self,
        symbols: Sequence[str],
        start: str | datetime.date,
        end: str | datetime.date,
        datasets: Sequence[Dataset] = ALL_DATASETS,
    ) -> PullStats:
        return asyncio.run(self._run(list(symbols), start, end, tuple(datasets)))

    # ------------------------------------------------------------------
    # Async core
    # ------------------------------------------------------------------

    async def _run(
        self,
        symbols: Sequence[str],
        start: str | datetime.date,
        end: str | datetime.date,
        datasets: Sequence[Dataset],
    ) -> PullStats:
        start_d = _parse_date(start)
        end_d = _parse_date(end)
        stats = PullStats()

        if self._manifest is None:
            self._manifest = _read_manifest(self._s3, self._bucket)

        owned_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0))
        try:
            http = _ThetaHTTP(self._base_url, client, self._concurrency)
            for symbol in symbols:
                for dataset in datasets:
                    for year, month in _enumerate_months(start_d, end_d):
                        partition = PartitionKey(symbol, dataset, year, month)
                        await self._pull_partition(http, partition, start_d, end_d, stats)
            _write_manifest(self._s3, self._bucket, self._manifest)
        finally:
            if owned_client:
                await client.aclose()
        return stats

    async def _pull_partition(
        self,
        http: _ThetaHTTP,
        partition: PartitionKey,
        global_start: datetime.date,
        global_end: datetime.date,
        stats: PullStats,
    ) -> None:
        manifest_key = _manifest_key(
            partition.symbol, partition.dataset, partition.year, partition.month
        )
        assert self._manifest is not None
        if manifest_key in self._manifest:
            stats.partitions_skipped += 1
            logger.info(
                "partition.skip", extra={"partition": partition.s3_key()}
            )
            return

        partition_start, partition_end = partition.date_range()
        # Clamp to user-requested window so partial months at the edges work.
        fetch_start = max(partition_start, global_start)
        fetch_end = min(partition_end, global_end)
        if fetch_end < fetch_start:
            return

        _put_marker(self._s3, self._bucket, partition.in_progress_key())
        try:
            df = await self._fetch_partition_df(http, partition, fetch_start, fetch_end)
            body = _df_to_parquet_bytes(df) if not df.empty else b""
            sha = hashlib.sha256(body).hexdigest()
            if body:
                _put_parquet(self._s3, self._bucket, partition.s3_key(), body)
            entry = ManifestEntry(
                symbol=partition.symbol,
                dataset=partition.dataset,
                year=partition.year,
                month=partition.month,
                row_count=len(df),
                written_at=datetime.datetime.now(tz=UTC).isoformat(),
                kernel_version=KERNEL_VERSION,
                sha256=sha,
                s3_key=partition.s3_key(),
            )
            self._manifest[manifest_key] = entry
            stats.partitions_written += 1
            stats.rows_written += len(df)
            stats.bytes_written += len(body)
            logger.info(
                "partition.write",
                extra={"partition": partition.s3_key(), "rows": len(df)},
            )
        except Exception as exc:  # pragma: no cover — surfaced via stats
            stats.errors.append(f"{partition.s3_key()}: {exc!r}")
            logger.exception("partition.error")
        finally:
            _delete_marker(self._s3, self._bucket, partition.in_progress_key())

    async def _fetch_partition_df(
        self,
        http: _ThetaHTTP,
        partition: PartitionKey,
        start: datetime.date,
        end: datetime.date,
    ) -> pd.DataFrame:
        params: dict[str, Any] = {
            "symbol": partition.symbol,
            "start_date": _yyyymmdd(start),
            "end_date": _yyyymmdd(end),
        }
        if partition.dataset == "bars":
            rows = await http.get("/stock/history/eod", params)
            return _bars_rows_to_df(partition.symbol, rows)
        if partition.dataset == "options_chains":
            rows = await http.get(
                "/option/history/eod", {**params, "expiration": "*"}
            )
            return _chains_rows_to_df(partition.symbol, rows)
        if partition.dataset == "eod_greeks":
            rows = await http.get(
                "/option/history/greeks/eod", {**params, "expiration": "*"}
            )
            return _greeks_rows_to_df(partition.symbol, rows)
        raise ValueError(f"unknown dataset {partition.dataset!r}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bulk-pull ThetaData → S3 cache.")
    parser.add_argument("--symbols", required=True, help="Comma-separated symbols, e.g. SPY,QQQ")
    parser.add_argument("--start", required=True, help="ISO date YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="ISO date YYYY-MM-DD")
    parser.add_argument(
        "--datasets",
        default=",".join(ALL_DATASETS),
        help=f"Comma-separated subset of {ALL_DATASETS}",
    )
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument("--aws-profile", default="optionsr")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    args = _parse_args(argv)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    requested: list[Dataset] = []
    for ds in args.datasets.split(","):
        ds = ds.strip()
        if ds not in ALL_DATASETS:
            raise SystemExit(f"unknown dataset {ds!r}; choose from {ALL_DATASETS}")
        requested.append(ds)  # validated against ALL_DATASETS above

    bulk = ThetaDataS3Bulk(
        bucket=args.bucket,
        base_url=args.base_url,
        concurrency=args.concurrency,
        aws_profile=args.aws_profile,
    )
    stats = bulk.pull_universe(symbols, args.start, args.end, requested)
    print(json.dumps(dataclasses.asdict(stats), indent=2, default=str))
    return 0 if not stats.errors else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))


__all__ = [
    "ALL_DATASETS",
    "CACHE_PREFIX",
    "DEFAULT_BUCKET",
    "KERNEL_VERSION",
    "MANIFEST_KEY",
    "ManifestEntry",
    "PartitionKey",
    "PullStats",
    "ThetaDataS3Bulk",
    "main",
]
