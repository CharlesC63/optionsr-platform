"""Sleeve M (Macro long-vol overlay — TAIL HEDGE) walk-forward research driver.

Generates the Sleeve M parameter grid, fans the
(universe x params x folds) matrix through the synthetic substrate,
applies the **tail-hedge-effectiveness** gate (replacing the standard
EV gate per §2.7 carve-out) plus the relaxed Sleeve-M-tier 8-gate
filter, and writes a research bundle to disk and S3.

Usage:
    uv run python libs/optionsr_compute/scripts/run_m_research.py \\
        --out-dir /tmp/m_research \\
        --upload-s3

The kernel is the deterministic synthetic placeholder
(``kernel_version=0.0.1-synthetic``). Until the Lumibot + ThetaData
wiring lands in Wave C, this driver runs the synthetic kernel through
the full research substrate so the pipeline is exercised end to end.
The synthetic kernel is NOT a real backtest; the gate verdict is
recorded but does NOT promote the scanner.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

import pandas as pd

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RESEARCH_SRC = _REPO_ROOT / "agents" / "research" / "src"
if str(_RESEARCH_SRC) not in sys.path:  # pragma: no cover - import shim
    sys.path.insert(0, str(_RESEARCH_SRC))

from optionsr_compute.modal_runner import (  # type: ignore[import-untyped]  # noqa: E402
    DEFAULT_ARTIFACT_BUCKET,
    new_sweep_id,
)
from research.gates.tail_hedge_effectiveness import (  # type: ignore[import-not-found]  # noqa: E402
    MIN_TAIL_SAMPLES,
    SLEEVE_M_ANNUAL_COST_CAP,
    TAIL_DECILE_HIT_FLOOR,
)
from research.sleeves.sleeve_m import (  # type: ignore[import-not-found]  # noqa: E402
    OTM_BAND_CEILING,
    OTM_BAND_FLOOR,
    SLEEVE_M_FOLDS,
    SLEEVE_M_UNIVERSE,
    aggregate_per_param,
    build_param_grid,
    evaluate_all,
    run_local_sweep,
    sleeve_m_thresholds,
)

logger = logging.getLogger("run_m_research")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("/tmp/m_research"))
    parser.add_argument("--upload-s3", action="store_true")
    parser.add_argument("--bucket", default=DEFAULT_ARTIFACT_BUCKET)
    parser.add_argument("--aws-profile", default="optionsr")
    parser.add_argument("--max-grid", type=int, default=180)
    parser.add_argument("--log-level", default="INFO")
    return parser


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


def _upload_s3(out_dir: Path, *, bucket: str, prefix: str, aws_profile: str) -> str:
    import boto3

    session = boto3.Session(profile_name=aws_profile) if aws_profile else boto3.Session()
    client = session.client("s3", region_name=os.environ.get("AWS_REGION", "us-east-1"))
    for path in out_dir.iterdir():
        if path.is_file():
            with path.open("rb") as fh:
                client.put_object(Bucket=bucket, Key=f"{prefix}/{path.name}", Body=fh.read())
            logger.info("uploaded s3://%s/%s/%s", bucket, prefix, path.name)
    return f"s3://{bucket}/{prefix}/"


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    grid = build_param_grid(target=args.max_grid)
    logger.info(
        "grid_built combinations=%d names=%d folds=%d total_jobs=%d",
        len(grid),
        len(SLEEVE_M_UNIVERSE),
        len(SLEEVE_M_FOLDS),
        len(grid) * len(SLEEVE_M_UNIVERSE) * len(SLEEVE_M_FOLDS),
    )

    sweep_id = new_sweep_id(prefix="m-research")
    started_at = datetime.datetime.now(tz=datetime.UTC)
    df = run_local_sweep(grid=grid)
    finished_at = datetime.datetime.now(tz=datetime.UTC)
    wall_seconds = (finished_at - started_at).total_seconds()
    logger.info("sweep_done rows=%d wall_seconds=%.2f", len(df), wall_seconds)

    aggregated = aggregate_per_param(df)
    verdicts, passed_count = evaluate_all(df)
    gate_payloads = [v.to_dict() for v in verdicts]
    logger.info("gate_summary param_sets=%d passed=%d", len(gate_payloads), passed_count)

    th = sleeve_m_thresholds()
    manifest = {
        "sweep_id": sweep_id,
        "sleeve": "M",
        "wave": "C-1",
        "mandate": "long-vol tail-hedge overlay (§2.7 carve-out)",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "wall_seconds": wall_seconds,
        "universe": list(SLEEVE_M_UNIVERSE),
        "fold_count": len(SLEEVE_M_FOLDS),
        "folds": [list(f) for f in SLEEVE_M_FOLDS],
        "grid_size": len(grid),
        "total_jobs": len(grid) * len(SLEEVE_M_UNIVERSE) * len(SLEEVE_M_FOLDS),
        "rows_returned": len(df),
        "param_sets_passed": passed_count,
        "thresholds": {
            "sharpe_floor": th.sharpe_floor,
            "sample_floor": th.sample_floor,
            "hit_rate_floor": th.hit_rate_floor,
            "profit_factor_floor": th.profit_factor_floor,
            "oos_is_ratio_floor": th.oos_is_ratio_floor,
            "annual_cost_cap": th.annual_cost_cap,
            "tail_decile_hit_floor": th.tail_decile_hit_floor,
            "min_tail_samples": th.min_tail_samples,
        },
        "locked_constants": {
            "SLEEVE_M_ANNUAL_COST_CAP": SLEEVE_M_ANNUAL_COST_CAP,
            "TAIL_DECILE_HIT_FLOOR": TAIL_DECILE_HIT_FLOOR,
            "MIN_TAIL_SAMPLES": MIN_TAIL_SAMPLES,
            "OTM_BAND_FLOOR": OTM_BAND_FLOOR,
            "OTM_BAND_CEILING": OTM_BAND_CEILING,
        },
        "gate_carve_out": (
            "Standard EV gate replaced with TailHedgeEffectiveness "
            "(see research.gates.tail_hedge_effectiveness). Sharpe / MaxDD "
            "floors removed — the sleeve is insurance and runs negative-Sharpe "
            "in calm regimes by design."
        ),
        "data_acquisition": {
            "vix_vix3m": "ThetaData INDEX.FREE bundle (already subscribed)",
            "credit_etfs": "ThetaData STOCK.FREE bundle (HYG, LQD)",
            "realised_vol": "Derived in-kernel from SPY spot tape",
            "fred_fallback": "Optional fallback for VIX3M via existing massive-api skill",
        },
        "kernel_note": (
            "synthetic_backtest_one is a deterministic synthetic placeholder "
            "(kernel_version=0.0.1-synthetic). Real Lumibot + ThetaData wiring "
            "lands in Wave C. Gate verdict is informational; scanner promotion "
            "remains BLOCKED until a real-backtest verdict is on file."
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
        prefix = f"M/{date_iso}"
        uri = _upload_s3(
            args.out_dir, bucket=args.bucket, prefix=prefix, aws_profile=args.aws_profile
        )
        logger.info("s3_uploaded uri=%s", uri)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
