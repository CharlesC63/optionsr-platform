"""Coverage for the canonical sleeve resolver + chains-range helper.

These tests exercise the kernel-side plumbing extracted from the nine
sleeve-runner PRs (#31-#37, #40, #41) so each sleeve PR can rebase to
drop its kernel hunks.

The resolver under test:

* prefers ``optionsr_hypothesis.sleeves.sleeve_{candidate}`` over
  ``optionsr_hypothesis.sleeves.{candidate}`` so the research-side
  runner wins over a live scanner module of the same short name
* falls back to ``optionsr_hypothesis.sleeves.{candidate}`` when the
  ``sleeve_`` variant is absent
* falls back to :func:`_default_run_one_fold` when neither variant
  exposes a callable ``run_one_fold``

The chains helper under test:

* :meth:`ThetaCacheReader.load_chains_range` returns the same schema
  as :meth:`load_chains` but spans a closed ``[start, end]`` window.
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

SLEEVE_NAMES: tuple[str, ...] = (
    "a",
    "a2",
    "b1",
    "b3",
    "b4",
    "mr",
    "qb",
    "i39",
    "i78",
    "m",
    "0dte",
)


# ---------------------------------------------------------------------------
# _resolve_sleeve_runner — preference order
# ---------------------------------------------------------------------------


def _install_fake_sleeve_module(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    *,
    marker: str,
) -> None:
    """Install a stub ``optionsr_hypothesis.sleeves.<name>`` module.

    The stub exports a unique ``run_one_fold`` callable that echoes the
    ``marker`` so the test can assert which module the resolver picked.
    """

    full_name = f"optionsr_hypothesis.sleeves.{name}"
    mod = types.ModuleType(full_name)

    def runner(**kwargs: Any) -> dict[str, Any]:
        return {"resolver_marker": marker, "sleeve": kwargs.get("sleeve")}

    mod.run_one_fold = runner  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, full_name, mod)


@pytest.mark.parametrize("sleeve", SLEEVE_NAMES)
def test_resolver_dispatches_to_sleeve_prefixed_module(
    monkeypatch: pytest.MonkeyPatch, sleeve: str
) -> None:
    """``sleeve_{candidate}`` must win over the bare ``{candidate}`` lookup."""

    candidate = sleeve.lower().replace("-", "_")
    _install_fake_sleeve_module(
        monkeypatch, f"sleeve_{candidate}", marker=f"sleeve_{candidate}"
    )
    _install_fake_sleeve_module(monkeypatch, candidate, marker=candidate)

    resolved = modal_runner._resolve_sleeve_runner(sleeve)
    out = resolved(
        symbol="SPY",
        sleeve=candidate,
        params={},
        fold=("2024-01-01", "2024-01-31"),
        bars=pd.DataFrame(),
        chains=None,
    )
    assert out["resolver_marker"] == f"sleeve_{candidate}"


@pytest.mark.parametrize("sleeve", SLEEVE_NAMES)
def test_resolver_falls_back_to_bare_module_when_sleeve_prefix_missing(
    monkeypatch: pytest.MonkeyPatch, sleeve: str
) -> None:
    """If only the bare module exists, the resolver still finds it.

    Uses ``_fb`` suffixes so the test never collides with any real
    ``optionsr_hypothesis.sleeves.{name}`` module that might happen to
    exist on the import path.
    """

    candidate = sleeve.lower().replace("-", "_") + "_fb"
    _install_fake_sleeve_module(monkeypatch, candidate, marker=candidate)

    resolved = modal_runner._resolve_sleeve_runner(candidate)
    out = resolved(
        symbol="SPY",
        sleeve=candidate,
        params={},
        fold=("2024-01-01", "2024-01-31"),
        bars=pd.DataFrame(),
        chains=None,
    )
    assert out["resolver_marker"] == candidate


def test_resolver_falls_back_to_default_when_neither_module_present() -> None:
    """No matching module ⇒ ``_default_run_one_fold``."""

    runner = modal_runner._resolve_sleeve_runner("definitely_absent_sleeve_xyz")
    assert runner is modal_runner._default_run_one_fold


def test_resolver_falls_back_when_run_one_fold_not_callable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A module exists but exposes no callable ``run_one_fold`` ⇒ default."""

    full_name = "optionsr_hypothesis.sleeves.sleeve_no_runner"
    mod = types.ModuleType(full_name)
    mod.run_one_fold = "not_a_callable"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, full_name, mod)

    runner = modal_runner._resolve_sleeve_runner("no_runner")
    assert runner is modal_runner._default_run_one_fold


def test_resolver_normalises_dashes_to_underscores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``"0-dte"`` ⇒ ``"0_dte"`` ⇒ ``sleeve_0_dte`` lookup."""

    _install_fake_sleeve_module(
        monkeypatch, "sleeve_0_dte", marker="sleeve_0_dte"
    )

    resolved = modal_runner._resolve_sleeve_runner("0-DTE")
    out = resolved(
        symbol="SPX",
        sleeve="0_dte",
        params={},
        fold=("2024-01-01", "2024-01-31"),
        bars=pd.DataFrame(),
        chains=None,
    )
    assert out["resolver_marker"] == "sleeve_0_dte"


# ---------------------------------------------------------------------------
# ThetaCacheReader.load_chains_range
# ---------------------------------------------------------------------------


def _df_to_parquet(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False, engine="pyarrow", compression="snappy")
    return buf.getvalue()


def _seed_chains_partitions(s3: Any) -> tuple[str, str]:
    rows: list[dict[str, Any]] = []
    asof_dates = [
        datetime.date(2024, 1, 5),
        datetime.date(2024, 1, 12),
        datetime.date(2024, 1, 19),
        datetime.date(2024, 2, 2),
        datetime.date(2024, 2, 9),
    ]
    for d in asof_dates:
        for right in ("C", "P"):
            rows.append(
                {
                    "symbol": "SPY",
                    "asof_date": d,
                    "expiration": d + datetime.timedelta(days=14),
                    "right": right,
                    "strike": 480.0,
                    "delta": 0.5 if right == "C" else -0.5,
                    "bid": 1.95,
                    "ask": 2.05,
                    "last": 2.0,
                    "iv": 0.20,
                    "open_interest": 1000,
                    "volume": 100,
                    "source": "thetadata.v3.option.history.eod_chains",
                    "pulled_at": pd.Timestamp.now(tz="UTC"),
                }
            )
    df = pd.DataFrame(rows)

    jan_df = df[df["asof_date"].apply(lambda d: d.month) == 1]
    feb_df = df[df["asof_date"].apply(lambda d: d.month) == 2]
    jan_body = _df_to_parquet(jan_df)
    feb_body = _df_to_parquet(feb_df)

    jan_key = data_loader._partition_s3_key("SPY", "options_chains", 2024, 1)
    feb_key = data_loader._partition_s3_key("SPY", "options_chains", 2024, 2)
    s3.put_object(Bucket=data_loader.DEFAULT_BUCKET, Key=jan_key, Body=jan_body)
    s3.put_object(Bucket=data_loader.DEFAULT_BUCKET, Key=feb_key, Body=feb_body)
    return hashlib.sha256(jan_body).hexdigest(), hashlib.sha256(feb_body).hexdigest()


def _seed_manifest(s3: Any, jan_sha: str, feb_sha: str) -> None:
    manifest = {
        "entries": [
            {
                "symbol": "SPY",
                "dataset": "options_chains",
                "year": 2024,
                "month": 1,
                "row_count": 10,
                "sha256": jan_sha,
                "s3_key": data_loader._partition_s3_key(
                    "SPY", "options_chains", 2024, 1
                ),
            },
            {
                "symbol": "SPY",
                "dataset": "options_chains",
                "year": 2024,
                "month": 2,
                "row_count": 4,
                "sha256": feb_sha,
                "s3_key": data_loader._partition_s3_key(
                    "SPY", "options_chains", 2024, 2
                ),
            },
        ]
    }
    s3.put_object(
        Bucket=data_loader.DEFAULT_BUCKET,
        Key="thetadata-cache/v1/manifest.json",
        Body=json.dumps(manifest).encode(),
    )


@mock_aws
def test_load_chains_range_returns_inclusive_window(tmp_path: Path) -> None:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=data_loader.DEFAULT_BUCKET)
    jan_sha, feb_sha = _seed_chains_partitions(s3)
    _seed_manifest(s3, jan_sha, feb_sha)

    reader = data_loader.ThetaCacheReader(
        bucket=data_loader.DEFAULT_BUCKET,
        local_cache_dir=str(tmp_path),
        s3_client=s3,
    )
    out = reader.load_chains_range("SPY", "2024-01-12", "2024-02-02")

    assert not out.empty
    asof = pd.to_datetime(out["asof_date"]).dt.date.unique()
    assert datetime.date(2024, 1, 5) not in asof
    assert datetime.date(2024, 1, 12) in asof
    assert datetime.date(2024, 1, 19) in asof
    assert datetime.date(2024, 2, 2) in asof
    assert datetime.date(2024, 2, 9) not in asof


@mock_aws
def test_load_chains_range_schema_matches_load_chains(tmp_path: Path) -> None:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=data_loader.DEFAULT_BUCKET)
    jan_sha, feb_sha = _seed_chains_partitions(s3)
    _seed_manifest(s3, jan_sha, feb_sha)

    reader = data_loader.ThetaCacheReader(
        bucket=data_loader.DEFAULT_BUCKET,
        local_cache_dir=str(tmp_path),
        s3_client=s3,
    )
    single = reader.load_chains("SPY", "2024-01-12")
    ranged = reader.load_chains_range("SPY", "2024-01-12", "2024-01-12")

    assert list(single.columns) == list(ranged.columns)
    assert len(single) == len(ranged)


@mock_aws
def test_load_chains_range_empty_window_returns_empty_frame(tmp_path: Path) -> None:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=data_loader.DEFAULT_BUCKET)
    jan_sha, feb_sha = _seed_chains_partitions(s3)
    _seed_manifest(s3, jan_sha, feb_sha)

    reader = data_loader.ThetaCacheReader(
        bucket=data_loader.DEFAULT_BUCKET,
        local_cache_dir=str(tmp_path),
        s3_client=s3,
    )
    out = reader.load_chains_range("SPY", "2025-06-01", "2025-06-30")
    assert out.empty


# ---------------------------------------------------------------------------
# _real_fold uses load_chains_range when available, falls back otherwise
# ---------------------------------------------------------------------------


class _ReaderWithRange:
    """Stub reader exposing both ``load_chains`` and ``load_chains_range``."""

    def __init__(self) -> None:
        self.range_calls: list[tuple[str, Any, Any]] = []
        self.single_calls: list[tuple[str, Any]] = []

    def load_bars(self, symbol: str, start: Any, end: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "date": [datetime.date(2024, 1, 2)],
                "open": [100.0],
                "high": [101.0],
                "low": [99.0],
                "close": [100.5],
                "volume": [1_000_000],
            }
        )

    def load_chains_range(self, symbol: str, start: Any, end: Any) -> pd.DataFrame:
        self.range_calls.append((symbol, start, end))
        return pd.DataFrame({"asof_date": [datetime.date(2024, 1, 2)]})

    def load_chains(self, symbol: str, asof_date: Any) -> pd.DataFrame:
        self.single_calls.append((symbol, asof_date))
        return pd.DataFrame({"asof_date": [asof_date]})


class _ReaderWithoutRange:
    """Stub reader that only exposes ``load_chains`` (legacy path)."""

    def __init__(self) -> None:
        self.single_calls: list[tuple[str, Any]] = []

    def load_bars(self, symbol: str, start: Any, end: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "date": [datetime.date(2024, 1, 2)],
                "open": [100.0],
                "high": [101.0],
                "low": [99.0],
                "close": [100.5],
                "volume": [1_000_000],
            }
        )

    def load_chains(self, symbol: str, asof_date: Any) -> pd.DataFrame:
        self.single_calls.append((symbol, asof_date))
        return pd.DataFrame({"asof_date": [asof_date]})


def test_real_fold_calls_load_chains_range_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = _ReaderWithRange()
    monkeypatch.setattr(modal_runner, "_build_reader", lambda: reader)

    out = modal_runner._real_fold(
        symbol="SPY",
        sleeve="missing_sleeve_xyz",
        params={},
        fold=("2024-01-01", "2024-01-31"),
    )

    assert reader.range_calls == [("SPY", "2024-01-01", "2024-01-31")]
    assert reader.single_calls == []
    assert out["kernel_version"] == "1.0.0-real"


def test_real_fold_falls_back_to_load_chains_when_range_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = _ReaderWithoutRange()
    monkeypatch.setattr(modal_runner, "_build_reader", lambda: reader)

    out = modal_runner._real_fold(
        symbol="SPY",
        sleeve="missing_sleeve_xyz",
        params={},
        fold=("2024-01-01", "2024-01-31"),
    )

    assert reader.single_calls == [("SPY", "2024-01-31")]
    assert out["kernel_version"] == "1.0.0-real"


def test_real_fold_skips_chain_load_when_bars_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _EmptyBarsReader(_ReaderWithRange):
        def load_bars(self, symbol: str, start: Any, end: Any) -> pd.DataFrame:
            return pd.DataFrame()

    reader = _EmptyBarsReader()
    monkeypatch.setattr(modal_runner, "_build_reader", lambda: reader)

    modal_runner._real_fold(
        symbol="SPY",
        sleeve="missing_sleeve_xyz",
        params={},
        fold=("2024-01-01", "2024-01-31"),
    )
    assert reader.range_calls == []
    assert reader.single_calls == []
