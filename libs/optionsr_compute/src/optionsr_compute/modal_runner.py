"""Sweep fan-out, per-fold backtest entry point, and S3 artifact writer.

The Modal-decorated functions are constructed lazily so the module is
import-safe with or without :mod:`modal` installed. Tests that do not
have Modal can call :func:`run_local_sweep` instead, which executes the
same backtest function in-process.
"""

from __future__ import annotations

import datetime
import io
import json
import logging
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from optionsr_compute.modal_app import (
    SCRATCH_MOUNT,
    THETADATA_CACHE_MOUNT,
    app,
    scratch_volume,
    thetadata_volume,
)

logger = logging.getLogger(__name__)
UTC = datetime.UTC

# Default cap on jobs per sweep. Quants must pass ``override_cost_cap=True``
# to fan out beyond this. The cap protects against accidental five-figure
# cloud bills.
DEFAULT_JOB_CAP = 50_000

# S3 location for sweep artifacts.
DEFAULT_ARTIFACT_BUCKET = "optionsr-research-artifacts"


@dataclass(frozen=True)
class SweepJob:
    """One unit of work fanned out across :meth:`Function.map`."""

    symbol: str
    sleeve: str
    params: dict[str, Any]
    fold: tuple[str, str]


def _backtest_kernel(
    symbol: str,
    sleeve: str,
    params: dict[str, Any],
    fold: tuple[str, str],
) -> dict[str, Any]:
    """Run a single fold for a single param set.

    This kernel is wrapped both by the Modal-decorated function and by
    the in-process test runner. It does not touch :mod:`modal` directly.

    The current implementation produces a deterministic synthetic result
    so the substrate can be verified end to end while the full
    Lumibot + ThetaData backtest pipeline is being wired in Wave C.
    """

    fold_start, fold_end = fold
    seed_basis = f"{sleeve}|{symbol}|{fold_start}|{fold_end}|" + "|".join(
        f"{k}={v}" for k, v in sorted(params.items())
    )
    seed = abs(hash(seed_basis)) % (2**32)
    rng = _local_rng(seed)
    n_trades = max(20, int(rng.integers(80, 220)))
    daily_returns = rng.normal(loc=0.0006, scale=0.012, size=n_trades).astype(float)
    sharpe = float(daily_returns.mean() / (daily_returns.std(ddof=1) or 1.0)) * (252**0.5)
    hit_rate = float((daily_returns > 0).mean())
    pnl = float((1.0 + daily_returns).prod() - 1.0)
    max_dd = _compute_max_dd(daily_returns)
    return {
        "symbol": symbol,
        "sleeve": sleeve,
        "fold_start": fold_start,
        "fold_end": fold_end,
        "params": json.dumps(params, sort_keys=True),
        "n_trades": int(n_trades),
        "sharpe": float(sharpe),
        "hit_rate": float(hit_rate),
        "pnl": float(pnl),
        "max_dd": float(max_dd),
        "kernel_version": "0.0.1-synthetic",
    }


def _local_rng(seed: int) -> Any:
    """Lazy numpy RNG, kept private so the kernel module stays light."""

    import numpy as np

    return np.random.default_rng(seed)


def _compute_max_dd(returns: Sequence[float]) -> float:
    if not len(returns):
        return 0.0
    equity = 1.0
    peak = 1.0
    worst = 0.0
    for r in returns:
        equity *= 1.0 + float(r)
        peak = max(peak, equity)
        if peak > 0:
            drawdown = equity / peak - 1.0
            if drawdown < worst:
                worst = drawdown
    return -worst


# ---------------------------------------------------------------------------
# Modal-decorated entry point
# ---------------------------------------------------------------------------


def _register_backtest_function() -> Any:
    """Decorate :func:`_backtest_kernel` with the Modal function decorator.

    The decorated function is exposed at module top level as
    :data:`backtest_one` so :func:`modal.Function.from_name` can resolve it
    by the stable name ``"backtest_one"`` after deploy.

    Returns a Modal :class:`Function` reference, or ``None`` when Modal is
    unavailable (so import remains side-effect-free for tooling).
    """

    if app is None:  # pragma: no cover — Modal not installed
        return None

    volumes = {}
    if thetadata_volume is not None:
        volumes[THETADATA_CACHE_MOUNT] = thetadata_volume
    if scratch_volume is not None:
        volumes[SCRATCH_MOUNT] = scratch_volume

    decorator = app.function(
        timeout=600,
        cpu=2,
        memory=4096,
        volumes=volumes,
        serialized=True,
        name="backtest_one",
    )
    return decorator(_backtest_kernel)


backtest_one: Any = _register_backtest_function()


# ---------------------------------------------------------------------------
# Sweep fan-out
# ---------------------------------------------------------------------------


def _expand_jobs(
    sleeve: str,
    universe: Sequence[str],
    param_grid: Sequence[dict[str, Any]],
    folds: Sequence[tuple[str, str]],
) -> list[SweepJob]:
    return [
        SweepJob(symbol=symbol, sleeve=sleeve, params=params, fold=fold)
        for symbol in universe
        for params in param_grid
        for fold in folds
    ]


def _enforce_cap(jobs: int, cap: int, override: bool) -> None:
    if jobs > cap and not override:
        raise ValueError(
            f"sweep would fan out {jobs} jobs (cap={cap}); " "pass override_cost_cap=True to bypass"
        )


def run_sweep(
    sleeve: str,
    universe: Sequence[str],
    param_grid: Sequence[dict[str, Any]],
    folds: Sequence[tuple[str, str]],
    *,
    override_cost_cap: bool = False,
    cost_cap: int = DEFAULT_JOB_CAP,
) -> pd.DataFrame:
    """Fan a sleeve sweep across Modal and return an aggregated DataFrame.

    Falls back to in-process execution when Modal is not available, so
    quants can iterate locally before launching the cloud sweep.
    """

    jobs = _expand_jobs(sleeve, universe, param_grid, folds)
    _enforce_cap(len(jobs), cost_cap, override_cost_cap)
    if not jobs:
        return pd.DataFrame()

    if backtest_one is not None:
        records = list(
            backtest_one.map(
                [job.symbol for job in jobs],
                [job.sleeve for job in jobs],
                [job.params for job in jobs],
                [job.fold for job in jobs],
            )
        )
    else:
        records = [_backtest_kernel(job.symbol, job.sleeve, job.params, job.fold) for job in jobs]
    return pd.DataFrame.from_records(records)


def run_local_sweep(
    sleeve: str,
    universe: Sequence[str],
    param_grid: Sequence[dict[str, Any]],
    folds: Sequence[tuple[str, str]],
) -> pd.DataFrame:
    """In-process sweep used by tests and local dry-runs (no Modal calls)."""

    jobs = _expand_jobs(sleeve, universe, param_grid, folds)
    records = [_backtest_kernel(j.symbol, j.sleeve, j.params, j.fold) for j in jobs]
    return pd.DataFrame.from_records(records)


# ---------------------------------------------------------------------------
# Artifact writer
# ---------------------------------------------------------------------------


def _utc_timestamp_id() -> str:
    return datetime.datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")


def _build_s3_client(profile: str | None) -> Any:
    """Construct a boto3 S3 client.

    Honours ``profile`` when given, else falls back to the standard chain
    (env vars, instance profile, AWS_PROFILE).
    """

    import boto3

    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    return session.client("s3", region_name=os.environ.get("AWS_REGION", "us-east-1"))


def write_artifacts(
    sweep_id: str,
    df: pd.DataFrame,
    manifest: dict[str, Any],
    *,
    bucket: str = DEFAULT_ARTIFACT_BUCKET,
    sleeve: str | None = None,
    aws_profile: str | None = "optionsr",
) -> str:
    """Write a sweep DataFrame + manifest to S3 and return the prefix URI.

    Layout:
        s3://{bucket}/{sleeve}/{sweep_id}/results.parquet
        s3://{bucket}/{sleeve}/{sweep_id}/manifest.json

    ``sleeve`` defaults to the unique sleeve in ``df`` when omitted.
    """

    if df.empty and not manifest:
        raise ValueError("nothing to write: empty DataFrame and empty manifest")
    resolved_sleeve = sleeve or _resolve_sleeve_from_frame(df)
    prefix = f"{resolved_sleeve}/{sweep_id}"

    client = _build_s3_client(aws_profile)

    parquet_key = f"{prefix}/results.parquet"
    manifest_key = f"{prefix}/manifest.json"

    if not df.empty:
        buffer = io.BytesIO()
        df.to_parquet(buffer, index=False, engine="pyarrow")
        buffer.seek(0)
        client.put_object(
            Bucket=bucket,
            Key=parquet_key,
            Body=buffer.getvalue(),
            ContentType="application/x-parquet",
        )

    full_manifest = {
        "sweep_id": sweep_id,
        "sleeve": resolved_sleeve,
        "row_count": len(df),
        "written_at": datetime.datetime.now(tz=UTC).isoformat(),
        "schema": list(df.columns) if not df.empty else [],
        **manifest,
    }
    client.put_object(
        Bucket=bucket,
        Key=manifest_key,
        Body=json.dumps(full_manifest, sort_keys=True, indent=2).encode("utf-8"),
        ContentType="application/json",
    )

    return f"s3://{bucket}/{prefix}/"


def _resolve_sleeve_from_frame(df: pd.DataFrame) -> str:
    if "sleeve" in df.columns and not df.empty:
        unique = list(pd.Series(df["sleeve"]).dropna().unique())
        if len(unique) == 1:
            return str(unique[0])
        if len(unique) > 1:
            raise ValueError(
                f"sweep DataFrame contains multiple sleeves ({unique}); pass sleeve= explicitly"
            )
    return "unknown"


def new_sweep_id(prefix: str = "sweep") -> str:
    return f"{prefix}-{_utc_timestamp_id()}"


__all__ = [
    "DEFAULT_ARTIFACT_BUCKET",
    "DEFAULT_JOB_CAP",
    "SweepJob",
    "backtest_one",
    "new_sweep_id",
    "run_local_sweep",
    "run_sweep",
    "write_artifacts",
]


# Touch unused imports for linters / type-checkers — the conditional Modal
# decorator path resolves them at runtime.
_ = (Iterable,)
