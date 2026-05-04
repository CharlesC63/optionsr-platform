"""Unified S3 cache for OptionsR data adapters.

The cache is keyed by (provider, asset, symbol, year, month) under the
new prefix:

    s3://optionsr-research-artifacts/data-cache/v1/{provider}/{asset}/
        {symbol}/year=YYYY/month=MM/...

For backward compatibility, ``read_legacy_thetadata`` resolves the OLD
prefix used by the smoke fixture and the v0 ThetaData→S3 driver:

    s3://optionsr-research-artifacts/thetadata-cache/v1/{dataset}/
        symbol={symbol}/year=YYYY/month=MM/data.parquet

Writes ALWAYS go to the new prefix. Reads check the new prefix first
and fall back to the legacy prefix when the caller opts in via the
``allow_legacy`` flag.
"""

from __future__ import annotations

import io
import logging
import os
import threading
from dataclasses import dataclass
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)

DEFAULT_BUCKET = "optionsr-research-artifacts"
NEW_CACHE_PREFIX = "data-cache/v1"
LEGACY_CACHE_PREFIX = "thetadata-cache/v1"

Asset = str  # "stock" | "option" | "index" | "rate"
Provider = str  # "thetadata" | "massive" | "uw" | "ibkr"


@dataclass(frozen=True)
class CacheKey:
    """Resolved S3 path components for a single cache object."""

    provider: Provider
    asset: Asset
    symbol: str
    year: int
    month: int
    suffix: str

    def to_new_key(self) -> str:
        return (
            f"{NEW_CACHE_PREFIX}/{self.provider}/{self.asset}/"
            f"symbol={self.symbol}/year={self.year:04d}/month={self.month:02d}/"
            f"{self.suffix}"
        )

    def to_legacy_thetadata_key(self, dataset: str) -> str:
        """OLD ThetaData layout — reads only, never writes."""
        return (
            f"{LEGACY_CACHE_PREFIX}/{dataset}/symbol={self.symbol}/"
            f"year={self.year:04d}/month={self.month:02d}/data.parquet"
        )


class S3DataCache:
    """Reader/writer for the unified ``data-cache/v1/`` prefix.

    Pass an explicit ``s3_client`` for tests (moto). When ``None``, the
    cache lazily builds a ``boto3`` client from the ambient credentials.
    """

    def __init__(
        self,
        bucket: str = DEFAULT_BUCKET,
        s3_client: Any | None = None,
        local_cache_dir: str | None = None,
    ) -> None:
        self._bucket = bucket
        self._s3 = s3_client
        self._local_cache_dir = local_cache_dir
        self._lock = threading.Lock()

    def _client(self) -> Any:
        if self._s3 is None:
            import boto3

            self._s3 = boto3.Session().client("s3")
        return self._s3

    @staticmethod
    def _split_key(key: str) -> tuple[int, int, str]:
        """Parse a cache key like ``bars/SPY/1d/2024-01-02_2024-03-31`` and
        derive ``(year, month, suffix)``. The first dated component sets
        the partition; the suffix is the full key with ``.parquet``
        appended.
        """
        token = key.strip("/")
        year, month = 1970, 1
        for part in token.split("/"):
            if "_" in part and len(part) >= 10:
                try:
                    year = int(part[:4])
                    month = int(part[5:7])
                    break
                except ValueError:
                    continue
        suffix = f"{token}.parquet"
        return year, month, suffix

    def _resolve(self, provider: Provider, asset: Asset, symbol: str, key: str) -> CacheKey:
        year, month, suffix = self._split_key(key)
        return CacheKey(
            provider=provider,
            asset=asset,
            symbol=symbol.upper(),
            year=year,
            month=month,
            suffix=suffix,
        )

    def write_bars(
        self,
        provider: Provider,
        key: str,
        df: pd.DataFrame,
        asset: Asset = "stock",
        symbol: str | None = None,
    ) -> str:
        resolved_symbol = symbol if symbol is not None else self._symbol_from_key(key)
        ck = self._resolve(provider, asset, resolved_symbol, key)
        s3_key = ck.to_new_key()
        buf = io.BytesIO()
        df.to_parquet(buf, engine="pyarrow", index=False)
        body = buf.getvalue()
        self._client().put_object(Bucket=self._bucket, Key=s3_key, Body=body)
        if self._local_cache_dir:
            self._write_local(s3_key, body)
        return s3_key

    def read_bars(
        self,
        provider: Provider,
        key: str,
        asset: Asset = "stock",
        symbol: str | None = None,
        allow_legacy: bool = False,
        legacy_dataset: str = "bars",
    ) -> pd.DataFrame | None:
        resolved_symbol = symbol if symbol is not None else self._symbol_from_key(key)
        ck = self._resolve(provider, asset, resolved_symbol, key)
        body = self._read_key(ck.to_new_key())
        if body is None and allow_legacy:
            body = self._read_key(ck.to_legacy_thetadata_key(legacy_dataset))
        if body is None:
            return None
        return pd.read_parquet(io.BytesIO(body), engine="pyarrow")

    def read_legacy_thetadata(
        self, symbol: str, dataset: str, year: int, month: int
    ) -> pd.DataFrame | None:
        """Direct accessor for the legacy ``thetadata-cache/v1/`` prefix.

        Used by the smoke fixture and the data_loader bridge while we
        migrate fully off the v0 layout.
        """
        ck = CacheKey(
            provider="thetadata",
            asset="option",
            symbol=symbol.upper(),
            year=year,
            month=month,
            suffix="data.parquet",
        )
        body = self._read_key(ck.to_legacy_thetadata_key(dataset))
        if body is None:
            return None
        return pd.read_parquet(io.BytesIO(body), engine="pyarrow")

    def _read_key(self, s3_key: str) -> bytes | None:
        if self._local_cache_dir:
            local = self._read_local(s3_key)
            if local is not None:
                return local
        try:
            obj = self._client().get_object(Bucket=self._bucket, Key=s3_key)
        except Exception as exc:
            msg = str(exc).lower()
            if "nosuchkey" in msg or "not found" in msg or "404" in msg:
                return None
            raise
        body = obj["Body"].read()
        if not isinstance(body, bytes):
            body = bytes(body)
        if self._local_cache_dir:
            self._write_local(s3_key, body)
        return body

    def _local_path(self, s3_key: str) -> str:
        assert self._local_cache_dir is not None
        return os.path.join(self._local_cache_dir, s3_key)

    def _read_local(self, s3_key: str) -> bytes | None:
        path = self._local_path(s3_key)
        if not os.path.exists(path):
            return None
        with open(path, "rb") as fh:
            return fh.read()

    def _write_local(self, s3_key: str, body: bytes) -> None:
        path = self._local_path(s3_key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(body)
        os.replace(tmp, path)

    @staticmethod
    def _symbol_from_key(key: str) -> str:
        parts = [p for p in key.strip("/").split("/") if p]
        if len(parts) >= 2:
            return parts[1].upper()
        return parts[0].upper() if parts else "UNKNOWN"


__all__ = [
    "DEFAULT_BUCKET",
    "LEGACY_CACHE_PREFIX",
    "NEW_CACHE_PREFIX",
    "CacheKey",
    "S3DataCache",
]
