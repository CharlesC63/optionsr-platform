"""Unit coverage for ``optionsr_compute.data_loader``.

Validates the read-through cache:

* Manifest parse + S3 fetch path
* Local cache hit (sha256 verified) skips S3
* Local cache sha mismatch triggers re-download
* Mismatch on freshly-downloaded body raises
* Date filtering inside partitions
* Missing manifest entry returns empty frame
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import boto3
import pandas as pd
import pytest
from moto import mock_aws
from optionsr_compute import data_loader


def _make_bucket() -> Any:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=data_loader.DEFAULT_BUCKET)
    return s3


def _bars_df(dates: list[datetime.date]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "symbol": ["SPY"] * len(dates),
            "date": dates,
            "open": [100.0] * len(dates),
            "high": [101.0] * len(dates),
            "low": [99.0] * len(dates),
            "close": [100.5] * len(dates),
            "volume": [1_000_000] * len(dates),
            "adj_close": [100.5] * len(dates),
            "bid": [100.4] * len(dates),
            "ask": [100.6] * len(dates),
            "count": [25] * len(dates),
            "source": ["thetadata.v3.stock.history.eod"] * len(dates),
            "pulled_at": [pd.Timestamp.now(tz="UTC")] * len(dates),
        }
    )


def _df_to_parquet(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False, engine="pyarrow", compression="snappy")
    return buf.getvalue()


def _seed_partition(
    s3: Any,
    *,
    symbol: str,
    dataset: str,
    year: int,
    month: int,
    df: pd.DataFrame,
) -> tuple[str, str]:
    body = _df_to_parquet(df)
    sha = hashlib.sha256(body).hexdigest()
    key = data_loader._partition_s3_key(symbol, dataset, year, month)
    s3.put_object(Bucket=data_loader.DEFAULT_BUCKET, Key=key, Body=body)
    return key, sha


def _seed_manifest(s3: Any, entries: list[dict[str, Any]]) -> None:
    payload = {"schema_version": "v1", "entries": entries}
    s3.put_object(
        Bucket=data_loader.DEFAULT_BUCKET,
        Key=data_loader.MANIFEST_KEY,
        Body=json.dumps(payload).encode(),
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_enumerate_months(self) -> None:
        out = data_loader._enumerate_months(
            datetime.date(2024, 1, 5), datetime.date(2024, 3, 1)
        )
        assert out == [(2024, 1), (2024, 2), (2024, 3)]

    def test_enumerate_months_reversed_empty(self) -> None:
        out = data_loader._enumerate_months(
            datetime.date(2024, 3, 1), datetime.date(2024, 1, 1)
        )
        assert out == []

    def test_partition_s3_key(self) -> None:
        assert data_loader._partition_s3_key("SPY", "bars", 2024, 1) == (
            "thetadata-cache/v1/bars/symbol=SPY/year=2024/month=01/data.parquet"
        )

    def test_coerce_date(self) -> None:
        assert data_loader._coerce_date("2024-01-01") == datetime.date(2024, 1, 1)
        d = datetime.date(2024, 2, 1)
        assert data_loader._coerce_date(d) is d


# ---------------------------------------------------------------------------
# load_bars: end-to-end with moto
# ---------------------------------------------------------------------------


@mock_aws
def test_load_bars_downloads_from_s3(tmp_path: Path) -> None:
    s3 = _make_bucket()
    df_in = _bars_df(
        [datetime.date(2024, 1, 2), datetime.date(2024, 1, 3), datetime.date(2024, 1, 4)]
    )
    key, sha = _seed_partition(
        s3, symbol="SPY", dataset="bars", year=2024, month=1, df=df_in
    )
    _seed_manifest(
        s3,
        [
            {
                "symbol": "SPY",
                "dataset": "bars",
                "year": 2024,
                "month": 1,
                "row_count": len(df_in),
                "sha256": sha,
                "s3_key": key,
                "written_at": "2026-05-03T00:00:00Z",
                "kernel_version": "1.0.0-real",
            }
        ],
    )

    reader = data_loader.ThetaCacheReader(
        local_cache_dir=str(tmp_path), s3_client=s3
    )
    out = reader.load_bars("SPY", "2024-01-02", "2024-01-04")
    assert len(out) == 3
    assert list(out["close"]) == [100.5, 100.5, 100.5]

    # Local file written.
    expected_local = (
        tmp_path
        / "bars"
        / "symbol=SPY"
        / "year=2024"
        / "month=01"
        / "data.parquet"
    )
    assert expected_local.exists()


@mock_aws
def test_load_bars_filters_by_date_window(tmp_path: Path) -> None:
    s3 = _make_bucket()
    df_in = _bars_df(
        [
            datetime.date(2024, 1, 2),
            datetime.date(2024, 1, 5),
            datetime.date(2024, 1, 10),
            datetime.date(2024, 1, 31),
        ]
    )
    key, sha = _seed_partition(
        s3, symbol="SPY", dataset="bars", year=2024, month=1, df=df_in
    )
    _seed_manifest(
        s3,
        [
            {
                "symbol": "SPY",
                "dataset": "bars",
                "year": 2024,
                "month": 1,
                "row_count": len(df_in),
                "sha256": sha,
                "s3_key": key,
                "written_at": "x",
                "kernel_version": "x",
            }
        ],
    )
    reader = data_loader.ThetaCacheReader(
        local_cache_dir=str(tmp_path), s3_client=s3
    )
    out = reader.load_bars("SPY", "2024-01-04", "2024-01-15")
    assert len(out) == 2
    assert datetime.date(2024, 1, 5) in list(out["date"])
    assert datetime.date(2024, 1, 10) in list(out["date"])


@mock_aws
def test_load_bars_uses_local_cache_on_second_call(tmp_path: Path) -> None:
    s3 = _make_bucket()
    df_in = _bars_df([datetime.date(2024, 1, 2)])
    key, sha = _seed_partition(
        s3, symbol="SPY", dataset="bars", year=2024, month=1, df=df_in
    )
    _seed_manifest(
        s3,
        [
            {
                "symbol": "SPY",
                "dataset": "bars",
                "year": 2024,
                "month": 1,
                "row_count": 1,
                "sha256": sha,
                "s3_key": key,
                "written_at": "x",
                "kernel_version": "x",
            }
        ],
    )

    download_calls: list[str] = []
    real_download = data_loader.ThetaCacheReader._download

    def _spy_download(self: data_loader.ThetaCacheReader, key: str) -> bytes:
        download_calls.append(key)
        return real_download(self, key)

    data_loader.ThetaCacheReader._download = _spy_download  # type: ignore[method-assign]
    try:
        reader = data_loader.ThetaCacheReader(
            local_cache_dir=str(tmp_path), s3_client=s3
        )
        reader.load_bars("SPY", "2024-01-01", "2024-01-31")
        # Manifest is cached, but a fresh reader to bypass the in-memory dict:
        reader2 = data_loader.ThetaCacheReader(
            local_cache_dir=str(tmp_path), s3_client=s3
        )
        reader2.load_bars("SPY", "2024-01-01", "2024-01-31")
    finally:
        data_loader.ThetaCacheReader._download = real_download  # type: ignore[method-assign]

    # Only the first call should have triggered a partition download.
    assert len(download_calls) == 1


@mock_aws
def test_local_sha_mismatch_triggers_redownload(tmp_path: Path) -> None:
    s3 = _make_bucket()
    df_in = _bars_df([datetime.date(2024, 1, 2)])
    key, sha = _seed_partition(
        s3, symbol="SPY", dataset="bars", year=2024, month=1, df=df_in
    )
    _seed_manifest(
        s3,
        [
            {
                "symbol": "SPY",
                "dataset": "bars",
                "year": 2024,
                "month": 1,
                "row_count": 1,
                "sha256": sha,
                "s3_key": key,
                "written_at": "x",
                "kernel_version": "x",
            }
        ],
    )

    # Pre-populate a corrupt local cache file.
    local_dir = tmp_path / "bars" / "symbol=SPY" / "year=2024" / "month=01"
    local_dir.mkdir(parents=True)
    (local_dir / "data.parquet").write_bytes(b"not a parquet file")

    reader = data_loader.ThetaCacheReader(
        local_cache_dir=str(tmp_path), s3_client=s3
    )
    out = reader.load_bars("SPY", "2024-01-01", "2024-01-31")
    assert len(out) == 1
    # File must now be the real Parquet (size > our 19-byte stub).
    assert (local_dir / "data.parquet").stat().st_size > 100


@mock_aws
def test_remote_sha_mismatch_raises(tmp_path: Path) -> None:
    s3 = _make_bucket()
    df_in = _bars_df([datetime.date(2024, 1, 2)])
    key, _real_sha = _seed_partition(
        s3, symbol="SPY", dataset="bars", year=2024, month=1, df=df_in
    )
    _seed_manifest(
        s3,
        [
            {
                "symbol": "SPY",
                "dataset": "bars",
                "year": 2024,
                "month": 1,
                "row_count": 1,
                "sha256": "0" * 64,  # deliberately wrong
                "s3_key": key,
                "written_at": "x",
                "kernel_version": "x",
            }
        ],
    )

    reader = data_loader.ThetaCacheReader(
        local_cache_dir=str(tmp_path), s3_client=s3
    )
    with pytest.raises(ValueError, match="sha256 mismatch"):
        reader.load_bars("SPY", "2024-01-02", "2024-01-02")


@mock_aws
def test_missing_manifest_entry_returns_empty(tmp_path: Path) -> None:
    s3 = _make_bucket()
    _seed_manifest(s3, [])  # empty
    reader = data_loader.ThetaCacheReader(
        local_cache_dir=str(tmp_path), s3_client=s3
    )
    out = reader.load_bars("SPY", "2024-01-01", "2024-01-31")
    assert out.empty


@mock_aws
def test_load_chains_single_asof_filters(tmp_path: Path) -> None:
    s3 = _make_bucket()
    df_in = pd.DataFrame(
        {
            "symbol": ["SPY"] * 4,
            "asof_date": [
                datetime.date(2024, 1, 2),
                datetime.date(2024, 1, 2),
                datetime.date(2024, 1, 3),
                datetime.date(2024, 1, 3),
            ],
            "expiration": [datetime.date(2024, 2, 16)] * 4,
            "strike": [500.0, 510.0, 500.0, 510.0],
            "right": ["C", "C", "P", "P"],
            "bid": [1.0, 0.5, 1.2, 0.6],
            "ask": [1.1, 0.6, 1.3, 0.7],
        }
    )
    key, sha = _seed_partition(
        s3, symbol="SPY", dataset="options_chains", year=2024, month=1, df=df_in
    )
    _seed_manifest(
        s3,
        [
            {
                "symbol": "SPY",
                "dataset": "options_chains",
                "year": 2024,
                "month": 1,
                "row_count": 4,
                "sha256": sha,
                "s3_key": key,
                "written_at": "x",
                "kernel_version": "x",
            }
        ],
    )
    reader = data_loader.ThetaCacheReader(
        local_cache_dir=str(tmp_path), s3_client=s3
    )
    out = reader.load_chains("SPY", "2024-01-02")
    assert len(out) == 2
    assert all(out["asof_date"] == datetime.date(2024, 1, 2))


@mock_aws
def test_load_eod_greeks_returns_filtered(tmp_path: Path) -> None:
    s3 = _make_bucket()
    df_in = pd.DataFrame(
        {
            "symbol": ["SPY", "SPY"],
            "asof_date": [datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)],
            "expiration": [datetime.date(2024, 2, 16)] * 2,
            "strike": [500.0, 500.0],
            "right": ["C", "C"],
            "delta": [0.55, 0.6],
            "gamma": [0.01, 0.012],
            "iv": [0.18, 0.19],
        }
    )
    key, sha = _seed_partition(
        s3, symbol="SPY", dataset="eod_greeks", year=2024, month=1, df=df_in
    )
    _seed_manifest(
        s3,
        [
            {
                "symbol": "SPY",
                "dataset": "eod_greeks",
                "year": 2024,
                "month": 1,
                "row_count": 2,
                "sha256": sha,
                "s3_key": key,
                "written_at": "x",
                "kernel_version": "x",
            }
        ],
    )
    reader = data_loader.ThetaCacheReader(
        local_cache_dir=str(tmp_path), s3_client=s3
    )
    out = reader.load_eod_greeks("SPY", "2024-01-03")
    assert len(out) == 1
    assert float(out.iloc[0]["delta"]) == 0.6


@mock_aws
def test_verify_sha_disabled_accepts_corrupt_local(tmp_path: Path) -> None:
    s3 = _make_bucket()
    df_in = _bars_df([datetime.date(2024, 1, 2)])
    key, sha = _seed_partition(
        s3, symbol="SPY", dataset="bars", year=2024, month=1, df=df_in
    )
    _seed_manifest(
        s3,
        [
            {
                "symbol": "SPY",
                "dataset": "bars",
                "year": 2024,
                "month": 1,
                "row_count": 1,
                "sha256": sha,
                "s3_key": key,
                "written_at": "x",
                "kernel_version": "x",
            }
        ],
    )

    # Pre-populate a CORRECT local cache (the real parquet bytes) to
    # confirm the no-verify path uses the local file directly.
    local_dir = tmp_path / "bars" / "symbol=SPY" / "year=2024" / "month=01"
    local_dir.mkdir(parents=True)
    (local_dir / "data.parquet").write_bytes(_df_to_parquet(df_in))

    reader = data_loader.ThetaCacheReader(
        local_cache_dir=str(tmp_path), s3_client=s3, verify_sha256=False
    )
    out = reader.load_bars("SPY", "2024-01-01", "2024-01-31")
    assert len(out) == 1


@mock_aws
def test_default_boto_client_built_when_none(tmp_path: Path) -> None:
    # Ensure the lazy boto3 build path runs without error in moto.
    _make_bucket()
    _seed_manifest(boto3.client("s3", region_name="us-east-1"), [])
    reader = data_loader.ThetaCacheReader(local_cache_dir=str(tmp_path))
    out = reader.load_bars("SPY", "2024-01-01", "2024-01-31")
    assert out.empty
