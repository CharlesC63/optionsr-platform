"""Sweep fan-out, per-fold backtest entry point, and S3 artifact writer.

The Modal-decorated functions are constructed lazily so the module is
import-safe with or without :mod:`modal` installed. Tests that do not
have Modal can call :func:`run_local_sweep` instead, which executes the
same backtest function in-process.

Two kernel modes are supported:

* ``synthetic`` — deterministic stub used for substrate verification and
  offline iteration. Stamps ``kernel_version="0.0.1-synthetic"``.
* ``real`` (default) — loads underlying bars and chain data from the
  S3 ThetaData cache and runs a sleeve-specific fold. Stamps
  ``kernel_version="1.0.0-real"`` and emits cost fields
  (``bid_ask_cost``, ``commission_cost``, ``total_fees``).
"""

from __future__ import annotations

import datetime
import io
import json
import logging
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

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

# Per-leg commission in dollars used by the real kernel when the sleeve
# does not specify one. Matches the IBKR option commission floor used in
# the sizing docs (one-way leg).
DEFAULT_COMMISSION_PER_CONTRACT = 0.65

KernelMode = Literal["synthetic", "real"]
DEFAULT_KERNEL_MODE: KernelMode = "real"
SYNTHETIC_KERNEL_VERSION = "0.0.1-synthetic"
REAL_KERNEL_VERSION = "1.0.0-real"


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
    *,
    kernel_mode: KernelMode = DEFAULT_KERNEL_MODE,
) -> dict[str, Any]:
    """Run a single fold for a single param set.

    Wrapped both by the Modal-decorated function and by the in-process
    test runner. Does not touch :mod:`modal` directly.

    ``kernel_mode="synthetic"`` returns the deterministic stub used to
    verify the substrate. ``kernel_mode="real"`` (default) loads
    underlying bars + chain data from the S3 ThetaData cache and runs a
    sleeve-specific fold against real prices, recording bid/ask and
    commission costs.
    """

    if kernel_mode == "synthetic":
        return _synthetic_fold(symbol, sleeve, params, fold)
    return _real_fold(symbol, sleeve, params, fold)


def _synthetic_fold(
    symbol: str,
    sleeve: str,
    params: dict[str, Any],
    fold: tuple[str, str],
) -> dict[str, Any]:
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
        "kernel_version": SYNTHETIC_KERNEL_VERSION,
    }


def _real_fold(
    symbol: str,
    sleeve: str,
    params: dict[str, Any],
    fold: tuple[str, str],
) -> dict[str, Any]:
    """Real-data backtest fold.

    Loads bars + chains via :class:`ThetaCacheReader` and runs a
    sleeve-specific implementation. The default implementation
    (:func:`_default_run_one_fold`) is used as a fallback when a sleeve
    has not yet provided its own ``run_one_fold``. It is a thin
    momentum-on-the-underlying backtest that nonetheless exercises the
    real data path end to end (load → trade → cost → metrics).
    """

    # Lazy imports keep module import light when the Modal image is
    # being constructed.

    fold_start, fold_end = fold
    reader = _build_reader()
    bars = reader.load_bars(symbol, fold_start, fold_end)
    # Per-sleeve runners that walk the fold day-by-day need the full
    # chain range; the default fallback only needs the underlying.
    chains: pd.DataFrame | None = None
    if not bars.empty:
        loader = getattr(reader, "load_chains_range", None)
        if callable(loader):
            chains = loader(symbol, fold_start, fold_end)
        else:
            chains = reader.load_chains(symbol, fold_end)

    runner = _resolve_sleeve_runner(sleeve)
    result = runner(
        symbol=symbol,
        sleeve=sleeve,
        params=params,
        fold=fold,
        bars=bars,
        chains=chains,
    )
    return dict(result)


def _build_reader() -> Any:
    from optionsr_compute.data_loader import ThetaCacheReader

    bucket = os.environ.get("OPTIONSR_THETA_CACHE_BUCKET", "optionsr-research-artifacts")
    local_dir = os.environ.get("THETADATA_CACHE_ROOT", THETADATA_CACHE_MOUNT)
    return ThetaCacheReader(bucket=bucket, local_cache_dir=local_dir)


def _resolve_sleeve_runner(sleeve: str) -> Any:
    """Return the per-sleeve ``run_one_fold`` callable when present.

    Resolution order:

    1. ``optionsr_hypothesis.sleeves.sleeve_{candidate}`` — the
       research-side runner module (preferred when present so the
       live scanner module at ``optionsr_hypothesis.sleeves.{candidate}``
       stays untouched).
    2. ``optionsr_hypothesis.sleeves.{candidate}`` — fallback for
       sleeves whose runner lives alongside the live scanner.
    3. :func:`_default_run_one_fold` — generic momentum-on-underlying
       runner that exercises the data path without sleeve-specific
       semantics.

    Each runner owns its entry/exit logic; the kernel here only does
    data plumbing.
    """

    candidate = sleeve.lower().replace("-", "_")
    for mod_name in (
        f"optionsr_hypothesis.sleeves.sleeve_{candidate}",
        f"optionsr_hypothesis.sleeves.{candidate}",
    ):
        try:
            mod = __import__(mod_name, fromlist=["run_one_fold"])
        except ImportError:
            continue
        runner = getattr(mod, "run_one_fold", None)
        if callable(runner):
            return runner
    return _default_run_one_fold


def _default_run_one_fold(
    *,
    symbol: str,
    sleeve: str,
    params: dict[str, Any],
    fold: tuple[str, str],
    bars: pd.DataFrame,
    chains: pd.DataFrame | None,
) -> dict[str, Any]:
    """Cheap real-data backtest used when a sleeve has no runner yet.

    Strategy: long the underlying when the 5-bar return is positive,
    flat otherwise. Per-trade bid/ask cost is the spread on the
    underlying at entry; commission is per-leg per-trade. The point is
    to exercise the data path with realistic-shaped output, not to
    deliver alpha — the per-sleeve runners replace this once wired.
    """

    fold_start, fold_end = fold
    if bars.empty or "close" not in bars.columns:
        return _empty_real_result(symbol, sleeve, params, fold)

    df = bars.sort_values("date").reset_index(drop=True)
    df["close_prev"] = df["close"].shift(5)
    df["mom"] = (df["close"] - df["close_prev"]) / df["close_prev"]
    df["signal"] = (df["mom"] > 0).astype(int)
    df["next_close"] = df["close"].shift(-1)
    df["pnl_per_share"] = (df["next_close"] - df["close"]) * df["signal"]
    df = df.dropna(subset=["pnl_per_share"])
    if df.empty:
        return _empty_real_result(symbol, sleeve, params, fold)

    spread = (df["ask"] - df["bid"]).abs() if {"ask", "bid"}.issubset(df.columns) else None
    bid_ask_cost = float(spread.where(df["signal"] == 1).sum()) if spread is not None else 0.0
    n_trades = int(df["signal"].sum())
    commission_cost = float(n_trades) * float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )
    total_fees = bid_ask_cost + commission_cost

    daily_returns = (df["pnl_per_share"] / df["close"]).astype(float).to_numpy()
    daily_returns = daily_returns[df["signal"].astype(bool).to_numpy()]
    if daily_returns.size == 0:
        return _empty_real_result(symbol, sleeve, params, fold)

    pnl = float((1.0 + daily_returns).prod() - 1.0)
    std = float(daily_returns.std(ddof=1) or 1.0)
    sharpe = float(daily_returns.mean() / std) * (252**0.5)
    hit_rate = float((daily_returns > 0).mean())
    max_dd = _compute_max_dd(daily_returns)

    chain_rows = 0 if chains is None else len(chains)
    logger.info(
        "real_fold.complete",
        extra={
            "symbol": symbol,
            "sleeve": sleeve,
            "n_trades": n_trades,
            "chain_rows": chain_rows,
        },
    )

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
        "bid_ask_cost": float(bid_ask_cost),
        "commission_cost": float(commission_cost),
        "total_fees": float(total_fees),
        "kernel_version": REAL_KERNEL_VERSION,
    }


def _empty_real_result(
    symbol: str,
    sleeve: str,
    params: dict[str, Any],
    fold: tuple[str, str],
) -> dict[str, Any]:
    fold_start, fold_end = fold
    return {
        "symbol": symbol,
        "sleeve": sleeve,
        "fold_start": fold_start,
        "fold_end": fold_end,
        "params": json.dumps(params, sort_keys=True),
        "n_trades": 0,
        "sharpe": 0.0,
        "hit_rate": 0.0,
        "pnl": 0.0,
        "max_dd": 0.0,
        "bid_ask_cost": 0.0,
        "commission_cost": 0.0,
        "total_fees": 0.0,
        "kernel_version": REAL_KERNEL_VERSION,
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
    kernel_mode: KernelMode = DEFAULT_KERNEL_MODE,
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
                [kernel_mode for _ in jobs],
            )
        )
    else:
        records = [
            _backtest_kernel(
                job.symbol, job.sleeve, job.params, job.fold, kernel_mode=kernel_mode
            )
            for job in jobs
        ]
    return pd.DataFrame.from_records(records)


def run_local_sweep(
    sleeve: str,
    universe: Sequence[str],
    param_grid: Sequence[dict[str, Any]],
    folds: Sequence[tuple[str, str]],
    *,
    kernel_mode: KernelMode = "synthetic",
) -> pd.DataFrame:
    """In-process sweep used by tests and local dry-runs (no Modal calls).

    Defaults to ``synthetic`` so the substrate keeps working when an
    S3 cache is not available. Pass ``kernel_mode="real"`` to drive the
    real-data path against a populated cache.
    """

    jobs = _expand_jobs(sleeve, universe, param_grid, folds)
    records = [
        _backtest_kernel(
            j.symbol, j.sleeve, j.params, j.fold, kernel_mode=kernel_mode
        )
        for j in jobs
    ]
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
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_JOB_CAP",
    "DEFAULT_KERNEL_MODE",
    "REAL_KERNEL_VERSION",
    "SYNTHETIC_KERNEL_VERSION",
    "KernelMode",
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
