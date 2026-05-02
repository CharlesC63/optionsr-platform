"""Sleeve B1 walk-forward research driver.

Generates the B1 parameter grid, fans the (universe x params x folds)
matrix through ``run_local_sweep`` (or ``run_sweep`` when Modal is
available), aggregates per-param-set walk-forward statistics, applies
the eight-gate validator with the B1-tier thresholds, and writes a
research bundle to disk and S3.

Usage:
    uv run python libs/optionsr_compute/scripts/run_b1_research.py \\
        --out-dir /tmp/b1_research \\
        --upload-s3

The ``backtest_one`` Modal kernel is currently a deterministic
synthetic placeholder (kernel_version=0.0.1-synthetic). Until the
Lumibot + ThetaData wiring lands in Wave C, this driver runs the same
synthetic kernel through the full research substrate so the pipeline
itself is exercised end to end. The synthetic kernel is NOT a real
backtest, so the gate verdict is recorded but does NOT promote the
scanner — promotion is gated on a real-backtest verdict per the
fail-closed discipline in the Wave-C-1 spec.
"""

from __future__ import annotations

import argparse
import datetime
import itertools
import json
import logging
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd
from optionsr_compute.eight_gate import GateThresholds, evaluate  # type: ignore[import-not-found]
from optionsr_compute.modal_runner import (  # type: ignore[import-not-found]
    DEFAULT_ARTIFACT_BUCKET,
    new_sweep_id,
    run_local_sweep,
    run_sweep,
)

logger = logging.getLogger("run_b1_research")

# ---------------------------------------------------------------------------
# C1.1 Universe — 33 names: 3 indices + 30 most liquid optionable stocks.
# ---------------------------------------------------------------------------

B1_UNIVERSE: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "IWM",
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "AMD",
    "AVGO",
    "JPM",
    "BAC",
    "WFC",
    "GS",
    "MS",
    "XOM",
    "CVX",
    "WMT",
    "TGT",
    "HD",
    "COST",
    "UNH",
    "JNJ",
    "PFE",
    "DIS",
    "NFLX",
    "ORCL",
    "CRM",
    "ADBE",
    "INTC",
    "QCOM",
)


def _build_param_grid() -> list[dict[str, Any]]:
    """Cartesian product, trimmed by compatibility constraints, then strided to ~250."""
    trend_filters = ("ema_8_13_21", "ema_5_8_13", "ema_50_above_200")
    pullback_defs = ("21ema_hourly", "50ema_hourly", "fib_38_2", "fib_50")
    reversal_triggers = ("b3_ensemble_bullish", "raf_green_blue", "none")
    option_structures = ("atm_long_call", "atm_debit_5w", "otm_debit_5w")
    dtes = (21, 30, 45)
    profit_targets = (0.25, 0.50, 0.75, 1.00)
    stop_levels = ("p50", "p75", "full_premium", "ema50_break", "b3_bearish")
    time_stops = (7, 15)

    grid: list[dict[str, Any]] = []
    combos: itertools.product[Any] = itertools.product(
        trend_filters,
        pullback_defs,
        reversal_triggers,
        option_structures,
        dtes,
        profit_targets,
        stop_levels,
        time_stops,
    )
    for combo in combos:
        tf, pb, rev, opt, dte, pt, stop, ts = combo
        if ts >= dte:
            continue
        if stop in {"ema50_break", "b3_bearish"} and opt == "atm_long_call":
            continue
        if stop == "full_premium" and opt != "atm_long_call":
            continue
        grid.append(
            {
                "trend_filter": tf,
                "pullback_def": pb,
                "reversal": rev,
                "option_structure": opt,
                "dte": dte,
                "profit_target": pt,
                "stop": stop,
                "time_stop": ts,
            }
        )

    target = 250
    if len(grid) > target:
        stride = max(1, len(grid) // target)
        grid = grid[::stride][:target]
    return grid


# ---------------------------------------------------------------------------
# C1.3 Walk-forward folds — 5 rolling folds covering 2021-01 through 2025-10.
# ---------------------------------------------------------------------------

B1_FOLDS: tuple[tuple[str, str], ...] = (
    ("2021-01-01", "2024-01-01"),
    ("2024-01-01", "2025-01-01"),
    ("2025-01-01", "2025-04-01"),
    ("2025-04-01", "2025-07-01"),
    ("2025-07-01", "2025-10-01"),
)


# ---------------------------------------------------------------------------
# C1.5 8-gate thresholds for B1.
# ---------------------------------------------------------------------------


def _b1_thresholds() -> GateThresholds:
    return GateThresholds(
        hit_rate_floor=0.55,
        profit_factor_floor=1.40,
        sharpe_floor=1.00,
        max_dd_ceiling=0.15,
        min_trades=200,
        param_robustness_k=4,
        param_robustness_n=5,
        regime_sharpe_floor=0.0,
    )


def _run_sweep(
    grid: Sequence[dict[str, Any]],
    *,
    universe: Sequence[str],
    folds: Sequence[tuple[str, str]],
    use_modal: bool,
) -> pd.DataFrame:
    if use_modal:
        return run_sweep(
            "B1",
            list(universe),
            list(grid),
            list(folds),
            override_cost_cap=True,
        )
    return run_local_sweep("B1", list(universe), list(grid), list(folds))


def _aggregate_per_param(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    agg = df.groupby("params").agg(
        median_sharpe=("sharpe", "median"),
        mean_sharpe=("sharpe", "mean"),
        median_hit_rate=("hit_rate", "median"),
        mean_pnl=("pnl", "mean"),
        sum_n_trades=("n_trades", "sum"),
        median_max_dd=("max_dd", "median"),
        n_rows=("symbol", "size"),
    )
    return agg.sort_values("median_sharpe", ascending=False).reset_index()


def _safe_sharpe(returns: pd.Series) -> float:
    if returns.empty:
        return 0.0
    std = float(returns.std(ddof=1))
    if std == 0.0:
        return 0.0
    return float(returns.mean()) / std


def _evaluate_param_set(
    df_subset: pd.DataFrame,
    thresholds: GateThresholds,
) -> dict[str, Any]:
    if df_subset.empty:
        return {"passed": False, "reason": "empty"}

    pnl_series = pd.Series(df_subset["pnl"].astype(float).tolist())
    fold_returns = df_subset.groupby("fold_start")["pnl"].sum().astype(float).tolist()
    perturbation_returns = df_subset.groupby("symbol")["pnl"].sum().astype(float).tolist()
    regime_sharpes = {
        f"fold_{i}": _safe_sharpe(group["pnl"].astype(float))
        for i, (_, group) in enumerate(df_subset.groupby("fold_start"))
    }
    result = evaluate(
        pnl_series,
        fold_returns=fold_returns,
        perturbation_returns=perturbation_returns,
        regime_sharpes=regime_sharpes,
        thresholds=thresholds,
    )
    payload: dict[str, Any] = dict(result.to_dict())
    return payload


def _write_local(
    out_dir: Path,
    *,
    raw: pd.DataFrame,
    aggregated: pd.DataFrame,
    gate_payloads: list[dict[str, Any]],
    manifest: dict[str, Any],
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw.to_parquet(out_dir / "results.parquet", index=False)
    aggregated.to_parquet(out_dir / "aggregated.parquet", index=False)
    (out_dir / "gate_results.json").write_text(
        json.dumps(gate_payloads, indent=2, default=str), encoding="utf-8"
    )
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, default=str), encoding="utf-8"
    )
    aggregated.head(10).to_csv(out_dir / "top_10.csv", index=False)


def _upload_s3(
    out_dir: Path,
    *,
    bucket: str,
    prefix: str,
    aws_profile: str,
) -> str:
    import boto3

    session = boto3.Session(profile_name=aws_profile) if aws_profile else boto3.Session()
    client = session.client("s3", region_name=os.environ.get("AWS_REGION", "us-east-1"))

    for path in out_dir.iterdir():
        if path.is_file():
            with path.open("rb") as fh:
                client.put_object(
                    Bucket=bucket,
                    Key=f"{prefix}/{path.name}",
                    Body=fh.read(),
                )
            logger.info("uploaded s3://%s/%s/%s", bucket, prefix, path.name)
    return f"s3://{bucket}/{prefix}/"


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("/tmp/b1_research"))
    parser.add_argument("--upload-s3", action="store_true")
    parser.add_argument("--bucket", default=DEFAULT_ARTIFACT_BUCKET)
    parser.add_argument("--aws-profile", default="optionsr")
    parser.add_argument("--use-modal", action="store_true")
    parser.add_argument("--max-grid", type=int, default=250)
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    grid = _build_param_grid()
    if args.max_grid and len(grid) > args.max_grid:
        stride = max(1, len(grid) // args.max_grid)
        grid = grid[::stride][: args.max_grid]
    logger.info("grid_built combinations=%d", len(grid))
    logger.info(
        "fan_out names=%d params=%d folds=%d total_jobs=%d",
        len(B1_UNIVERSE),
        len(grid),
        len(B1_FOLDS),
        len(B1_UNIVERSE) * len(grid) * len(B1_FOLDS),
    )

    sweep_id = new_sweep_id(prefix="b1-research")
    started_at = datetime.datetime.now(tz=datetime.UTC)
    df = _run_sweep(grid, universe=B1_UNIVERSE, folds=B1_FOLDS, use_modal=args.use_modal)
    finished_at = datetime.datetime.now(tz=datetime.UTC)
    wall_seconds = (finished_at - started_at).total_seconds()
    logger.info("sweep_done rows=%d wall_seconds=%.2f", len(df), wall_seconds)

    aggregated = _aggregate_per_param(df)

    thresholds = _b1_thresholds()
    gate_payloads: list[dict[str, Any]] = []
    passed_count = 0
    for params_key, group in df.groupby("params"):
        verdict = _evaluate_param_set(group, thresholds)
        verdict["params_key"] = params_key
        gate_payloads.append(verdict)
        if verdict.get("passed"):
            passed_count += 1
    logger.info("gate_summary param_sets=%d passed=%d", len(gate_payloads), passed_count)

    manifest = {
        "sweep_id": sweep_id,
        "sleeve": "B1",
        "wave": "C-1",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "wall_seconds": wall_seconds,
        "universe": list(B1_UNIVERSE),
        "fold_count": len(B1_FOLDS),
        "folds": [list(f) for f in B1_FOLDS],
        "grid_size": len(grid),
        "total_jobs": len(B1_UNIVERSE) * len(grid) * len(B1_FOLDS),
        "rows_returned": len(df),
        "param_sets_passed": passed_count,
        "thresholds": {
            "hit_rate_floor": thresholds.hit_rate_floor,
            "profit_factor_floor": thresholds.profit_factor_floor,
            "sharpe_floor": thresholds.sharpe_floor,
            "max_dd_ceiling": thresholds.max_dd_ceiling,
            "min_trades": thresholds.min_trades,
            "param_robustness_k": thresholds.param_robustness_k,
            "param_robustness_n": thresholds.param_robustness_n,
        },
        "kernel_note": (
            "backtest_one is a deterministic synthetic placeholder "
            "(kernel_version=0.0.1-synthetic). Real Lumibot + ThetaData "
            "wiring lands in Wave C. Gate verdict is informational; "
            "scanner promotion remains blocked until a real-backtest "
            "verdict is on file."
        ),
    }

    _write_local(
        args.out_dir,
        raw=df,
        aggregated=aggregated,
        gate_payloads=gate_payloads,
        manifest=manifest,
    )
    logger.info("local_artifacts_written dir=%s", args.out_dir)

    if args.upload_s3:
        date_iso = datetime.date.today().isoformat()
        prefix = f"B1/{date_iso}"
        uri = _upload_s3(
            args.out_dir, bucket=args.bucket, prefix=prefix, aws_profile=args.aws_profile
        )
        logger.info("s3_uploaded uri=%s", uri)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
