"""Coverage for the dual-mode backtest kernel in ``modal_runner``.

Covers:

* synthetic mode determinism + version stamp
* real mode loads from a moto-backed S3 cache and produces the
  expected schema (with cost fields)
* real mode resolves a per-sleeve ``run_one_fold`` when one exists
* default runner returns a zeroed result on empty bars
* ``run_local_sweep`` plumbs the kernel mode through
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import sys
import types
from pathlib import Path
from typing import Any

import boto3
import pandas as pd
import pytest
from moto import mock_aws
from optionsr_compute import data_loader, modal_runner


def _df_to_parquet(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False, engine="pyarrow", compression="snappy")
    return buf.getvalue()


def _seed_bars_partition(s3: Any) -> str:
    df = pd.DataFrame(
        {
            "symbol": ["SPY"] * 10,
            "date": [datetime.date(2024, 1, d + 2) for d in range(10)],
            "open": [100.0 + d for d in range(10)],
            "high": [101.0 + d for d in range(10)],
            "low": [99.0 + d for d in range(10)],
            "close": [100.0 + d * 0.5 for d in range(10)],
            "volume": [1_000_000] * 10,
            "adj_close": [100.0 + d * 0.5 for d in range(10)],
            "bid": [100.0 + d * 0.5 - 0.05 for d in range(10)],
            "ask": [100.0 + d * 0.5 + 0.05 for d in range(10)],
            "count": [25] * 10,
            "source": ["thetadata.v3.stock.history.eod"] * 10,
            "pulled_at": [pd.Timestamp.now(tz="UTC")] * 10,
        }
    )
    body = _df_to_parquet(df)
    sha = hashlib.sha256(body).hexdigest()
    key = data_loader._partition_s3_key("SPY", "bars", 2024, 1)
    s3.put_object(Bucket=data_loader.DEFAULT_BUCKET, Key=key, Body=body)
    return sha


def _seed_chains_partition(s3: Any) -> str:
    df = pd.DataFrame(
        {
            "symbol": ["SPY"] * 2,
            "asof_date": [datetime.date(2024, 1, 11)] * 2,
            "expiration": [datetime.date(2024, 2, 16)] * 2,
            "strike": [500.0, 510.0],
            "right": ["C", "P"],
            "bid": [1.0, 1.5],
            "ask": [1.1, 1.6],
        }
    )
    body = _df_to_parquet(df)
    sha = hashlib.sha256(body).hexdigest()
    key = data_loader._partition_s3_key("SPY", "options_chains", 2024, 1)
    s3.put_object(Bucket=data_loader.DEFAULT_BUCKET, Key=key, Body=body)
    return sha


def _seed_full_cache(s3: Any) -> None:
    s3.create_bucket(Bucket=data_loader.DEFAULT_BUCKET)
    bars_sha = _seed_bars_partition(s3)
    chains_sha = _seed_chains_partition(s3)
    payload = {
        "schema_version": "v1",
        "entries": [
            {
                "symbol": "SPY",
                "dataset": "bars",
                "year": 2024,
                "month": 1,
                "row_count": 10,
                "sha256": bars_sha,
                "s3_key": data_loader._partition_s3_key("SPY", "bars", 2024, 1),
                "written_at": "x",
                "kernel_version": "x",
            },
            {
                "symbol": "SPY",
                "dataset": "options_chains",
                "year": 2024,
                "month": 1,
                "row_count": 2,
                "sha256": chains_sha,
                "s3_key": data_loader._partition_s3_key(
                    "SPY", "options_chains", 2024, 1
                ),
                "written_at": "x",
                "kernel_version": "x",
            },
        ],
    }
    s3.put_object(
        Bucket=data_loader.DEFAULT_BUCKET,
        Key=data_loader.MANIFEST_KEY,
        Body=json.dumps(payload).encode(),
    )


# ---------------------------------------------------------------------------
# Synthetic mode (preserved behavior)
# ---------------------------------------------------------------------------


class TestSyntheticMode:
    def test_synthetic_kernel_version(self) -> None:
        out = modal_runner._backtest_kernel(
            "SPY", "a2", {}, ("2024-01-01", "2024-03-31"), kernel_mode="synthetic"
        )
        assert out["kernel_version"] == modal_runner.SYNTHETIC_KERNEL_VERSION
        assert {"sharpe", "hit_rate", "pnl", "max_dd", "n_trades"} <= out.keys()

    def test_synthetic_is_deterministic(self) -> None:
        a = modal_runner._backtest_kernel(
            "SPY", "a2", {"x": 1}, ("2024-01-01", "2024-03-31"), kernel_mode="synthetic"
        )
        b = modal_runner._backtest_kernel(
            "SPY", "a2", {"x": 1}, ("2024-01-01", "2024-03-31"), kernel_mode="synthetic"
        )
        assert a == b


# ---------------------------------------------------------------------------
# Real mode end-to-end
# ---------------------------------------------------------------------------


@mock_aws
def test_real_kernel_with_seeded_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = boto3.client("s3", region_name="us-east-1")
    _seed_full_cache(s3)

    monkeypatch.setattr(
        modal_runner,
        "_build_reader",
        lambda: data_loader.ThetaCacheReader(
            local_cache_dir=str(tmp_path), s3_client=s3
        ),
    )

    out = modal_runner._backtest_kernel(
        "SPY", "default", {}, ("2024-01-02", "2024-01-11"), kernel_mode="real"
    )
    assert out["kernel_version"] == modal_runner.REAL_KERNEL_VERSION
    # Required real-kernel cost fields present.
    for k in ("bid_ask_cost", "commission_cost", "total_fees"):
        assert k in out
    assert out["total_fees"] == out["bid_ask_cost"] + out["commission_cost"]
    assert isinstance(out["sharpe"], float)
    assert out["n_trades"] >= 0


@mock_aws
def test_real_kernel_empty_bars_returns_zeroed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=data_loader.DEFAULT_BUCKET)
    s3.put_object(
        Bucket=data_loader.DEFAULT_BUCKET,
        Key=data_loader.MANIFEST_KEY,
        Body=json.dumps({"schema_version": "v1", "entries": []}).encode(),
    )
    monkeypatch.setattr(
        modal_runner,
        "_build_reader",
        lambda: data_loader.ThetaCacheReader(
            local_cache_dir=str(tmp_path), s3_client=s3
        ),
    )
    out = modal_runner._backtest_kernel(
        "SPY", "default", {}, ("2024-01-01", "2024-01-31"), kernel_mode="real"
    )
    assert out["n_trades"] == 0
    assert out["pnl"] == 0.0
    assert out["kernel_version"] == modal_runner.REAL_KERNEL_VERSION


# ---------------------------------------------------------------------------
# Sleeve runner resolution
# ---------------------------------------------------------------------------


def test_resolve_sleeve_runner_uses_default_when_missing() -> None:
    runner = modal_runner._resolve_sleeve_runner("does_not_exist_xyz")
    assert runner is modal_runner._default_run_one_fold


def test_resolve_sleeve_runner_uses_module_when_provided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_mod = types.ModuleType("optionsr_hypothesis.sleeves.fakeruner")

    def runner(**kwargs: Any) -> dict[str, Any]:
        return {"hijacked": True, "sleeve": kwargs["sleeve"]}

    fake_mod.run_one_fold = runner  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "optionsr_hypothesis.sleeves.fakeruner", fake_mod)

    resolved = modal_runner._resolve_sleeve_runner("FakeRuner")
    out = resolved(
        symbol="SPY",
        sleeve="fakeruner",
        params={},
        fold=("2024-01-01", "2024-01-31"),
        bars=pd.DataFrame(),
        chains=None,
    )
    assert out == {"hijacked": True, "sleeve": "fakeruner"}


# ---------------------------------------------------------------------------
# run_local_sweep / run_sweep dispatch
# ---------------------------------------------------------------------------


def test_run_local_sweep_synthetic_default() -> None:
    df = modal_runner.run_local_sweep(
        sleeve="a2",
        universe=["SPY"],
        param_grid=[{}],
        folds=[("2024-01-01", "2024-03-31")],
    )
    assert len(df) == 1
    assert df.iloc[0]["kernel_version"] == modal_runner.SYNTHETIC_KERNEL_VERSION


@mock_aws
def test_run_local_sweep_real_uses_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s3 = boto3.client("s3", region_name="us-east-1")
    _seed_full_cache(s3)
    monkeypatch.setattr(
        modal_runner,
        "_build_reader",
        lambda: data_loader.ThetaCacheReader(
            local_cache_dir=str(tmp_path), s3_client=s3
        ),
    )
    df = modal_runner.run_local_sweep(
        sleeve="a2",
        universe=["SPY"],
        param_grid=[{}],
        folds=[("2024-01-02", "2024-01-11")],
        kernel_mode="real",
    )
    assert len(df) == 1
    row = df.iloc[0]
    assert row["kernel_version"] == modal_runner.REAL_KERNEL_VERSION
    assert "bid_ask_cost" in df.columns


def test_run_sweep_in_process_fallback_uses_kernel_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(modal_runner, "backtest_one", None)
    df = modal_runner.run_sweep(
        sleeve="a2",
        universe=["SPY"],
        param_grid=[{}],
        folds=[("2024-01-01", "2024-03-31")],
        kernel_mode="synthetic",
    )
    assert len(df) == 1
    assert df.iloc[0]["kernel_version"] == modal_runner.SYNTHETIC_KERNEL_VERSION


def test_run_sweep_empty_returns_empty_frame() -> None:
    df = modal_runner.run_sweep(
        sleeve="a2",
        universe=[],
        param_grid=[{}],
        folds=[("2024-01-01", "2024-03-31")],
    )
    assert df.empty
