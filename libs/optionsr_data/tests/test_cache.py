"""Tests for S3DataCache (in-memory S3 stub).

The ``FakeS3`` stub mirrors boto3's keyword-argument contract (Bucket,
Key, Body), so PEP-8 lower-case argument names do not apply.
"""

# ruff: noqa: N803

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from optionsr_data.cache import (
    LEGACY_CACHE_PREFIX,
    NEW_CACHE_PREFIX,
    CacheKey,
    S3DataCache,
)


class FakeS3:
    """Minimal in-memory stub of the boto3 S3 client surface used here."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.put_calls: list[tuple[str, str]] = []
        self.get_calls: list[tuple[str, str]] = []

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict[str, Any]:
        self.objects[(Bucket, Key)] = Body
        self.put_calls.append((Bucket, Key))
        return {"ETag": '"stub"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.get_calls.append((Bucket, Key))
        if (Bucket, Key) not in self.objects:
            raise _NoSuchKey(f"NoSuchKey: {Key}")
        body = self.objects[(Bucket, Key)]

        class _Body:
            def __init__(self, data: bytes) -> None:
                self._data = data

            def read(self) -> bytes:
                return self._data

        return {"Body": _Body(body)}


class _NoSuchKey(Exception):  # noqa: N818 — mirrors boto3.exceptions.NoSuchKey
    """In-memory analogue of botocore's NoSuchKey exception."""


@pytest.fixture
def fake_s3() -> FakeS3:
    return FakeS3()


@pytest.fixture
def cache(fake_s3: FakeS3) -> S3DataCache:
    return S3DataCache(bucket="test-bucket", s3_client=fake_s3)


def _df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": [pd.Timestamp("2024-01-02", tz="UTC")],
            "open": [470.0],
            "high": [472.0],
            "low": [469.0],
            "close": [471.0],
            "volume": [50_000],
        }
    )


def test_cache_key_to_new_key() -> None:
    ck = CacheKey(
        provider="massive", asset="stock", symbol="SPY", year=2024, month=1, suffix="x.parquet"
    )
    assert ck.to_new_key() == (
        f"{NEW_CACHE_PREFIX}/massive/stock/symbol=SPY/year=2024/month=01/x.parquet"
    )


def test_cache_key_to_legacy_thetadata_key() -> None:
    ck = CacheKey(
        provider="thetadata",
        asset="option",
        symbol="SPY",
        year=2024,
        month=1,
        suffix="x.parquet",
    )
    assert ck.to_legacy_thetadata_key("bars") == (
        f"{LEGACY_CACHE_PREFIX}/bars/symbol=SPY/year=2024/month=01/data.parquet"
    )


def test_split_key_extracts_year_month() -> None:
    year, month, suffix = S3DataCache._split_key("bars/SPY/1d/2024-03-15_2024-03-31")
    assert year == 2024
    assert month == 3
    assert suffix == "bars/SPY/1d/2024-03-15_2024-03-31.parquet"


def test_split_key_no_dates_falls_back() -> None:
    year, month, suffix = S3DataCache._split_key("misc/key")
    assert year == 1970
    assert month == 1
    assert suffix == "misc/key.parquet"


def test_write_then_read_roundtrip(cache: S3DataCache, fake_s3: FakeS3) -> None:
    key = "bars/SPY/1d/2024-01-02_2024-01-31"
    df = _df()
    s3_key = cache.write_bars(provider="massive", key=key, df=df, asset="stock")
    assert s3_key.startswith(f"{NEW_CACHE_PREFIX}/massive/stock/symbol=SPY/")
    assert ("test-bucket", s3_key) in fake_s3.objects

    out = cache.read_bars(provider="massive", key=key, asset="stock")
    assert out is not None
    pd.testing.assert_frame_equal(out, df)


def test_read_missing_returns_none(cache: S3DataCache) -> None:
    out = cache.read_bars(
        provider="massive", key="bars/AAPL/1d/2099-01-01_2099-12-31", asset="stock"
    )
    assert out is None


def test_legacy_fallback_when_allowed(cache: S3DataCache, fake_s3: FakeS3) -> None:
    df = _df()
    legacy_key = f"{LEGACY_CACHE_PREFIX}/bars/symbol=SPY/year=2024/month=01/data.parquet"
    import io

    buf = io.BytesIO()
    df.to_parquet(buf, engine="pyarrow", index=False)
    fake_s3.objects[("test-bucket", legacy_key)] = buf.getvalue()

    out = cache.read_bars(
        provider="thetadata",
        key="bars/SPY/1d/2024-01-02_2024-01-31",
        asset="option",
        allow_legacy=True,
        legacy_dataset="bars",
    )
    assert out is not None
    assert len(out) == 1


def test_legacy_fallback_off_by_default(cache: S3DataCache, fake_s3: FakeS3) -> None:
    df = _df()
    legacy_key = f"{LEGACY_CACHE_PREFIX}/bars/symbol=SPY/year=2024/month=01/data.parquet"
    import io

    buf = io.BytesIO()
    df.to_parquet(buf, engine="pyarrow", index=False)
    fake_s3.objects[("test-bucket", legacy_key)] = buf.getvalue()

    out = cache.read_bars(
        provider="thetadata",
        key="bars/SPY/1d/2024-01-02_2024-01-31",
        asset="option",
    )
    assert out is None  # legacy not consulted unless allow_legacy=True


def test_read_legacy_thetadata_direct(cache: S3DataCache, fake_s3: FakeS3) -> None:
    df = _df()
    legacy_key = f"{LEGACY_CACHE_PREFIX}/options_chains/symbol=SPY/year=2024/month=02/data.parquet"
    import io

    buf = io.BytesIO()
    df.to_parquet(buf, engine="pyarrow", index=False)
    fake_s3.objects[("test-bucket", legacy_key)] = buf.getvalue()

    out = cache.read_legacy_thetadata("SPY", "options_chains", 2024, 2)
    assert out is not None
    assert len(out) == 1


def test_read_legacy_thetadata_missing_returns_none(cache: S3DataCache) -> None:
    out = cache.read_legacy_thetadata("AAPL", "bars", 2099, 12)
    assert out is None


def test_local_disk_caching_round_trip(tmp_path: Any, fake_s3: FakeS3) -> None:
    cache = S3DataCache(
        bucket="test-bucket",
        s3_client=fake_s3,
        local_cache_dir=str(tmp_path),
    )
    df = _df()
    key = "bars/SPY/1d/2024-01-02_2024-01-31"
    cache.write_bars(provider="massive", key=key, df=df)

    # Drop S3 contents — local read should still succeed.
    fake_s3.objects.clear()
    out = cache.read_bars(provider="massive", key=key)
    assert out is not None
    pd.testing.assert_frame_equal(out, df)


def test_symbol_from_key_pulls_second_token() -> None:
    assert S3DataCache._symbol_from_key("bars/spy/1d/2024-01-02_2024-01-31") == "SPY"
    assert S3DataCache._symbol_from_key("singletoken") == "SINGLETOKEN"
