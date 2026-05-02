"""Run the sleeve-QB (Quality Breakout) walk-forward research sweep and emit artifacts.

Drives the in-process sweep (no Modal token, no S3 write by default),
applies the §2.7 fail-closed promotion check, and prints a six-bullet
summary the parent agent can copy into the dated research report.

Usage:
    python -m optionsr_compute.scripts.run_sleeve_qb_research \
        [--universe-size 30] [--output-dir /tmp/sleeve_qb_research]

Cloud sweeps (with Modal token configured) run via:
    python -m optionsr_compute.cli sweep --sleeve QB ...

The kernel under test is the deterministic synthetic placeholder
(``kernel_version=0.0.1-synthetic``). No promotion is possible until
the real Lumibot + ThetaData kernel lands in Wave G. Zero passing rows
is the correct, fail-closed outcome on the synthetic substrate.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import sys
from pathlib import Path

import pandas as pd
from optionsr_compute.modal_runner import (
    DEFAULT_ARTIFACT_BUCKET,
    new_sweep_id,
    run_local_sweep,
    run_sweep,
)
from optionsr_compute.sleeves.sleeve_qb import (
    build_param_grid,
    build_universe,
    check_promotion,
    sleeve_qb_thresholds,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("sleeve_qb_research")


WALK_FORWARD_FOLDS: tuple[tuple[str, str], ...] = (
    ("2021-01-01", "2022-01-01"),
    ("2022-01-01", "2023-01-01"),
    ("2023-01-01", "2024-01-01"),
    ("2024-01-01", "2025-01-01"),
    ("2025-01-01", "2025-10-01"),
)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sleeve QB walk-forward research sweep")
    p.add_argument(
        "--universe-size",
        type=int,
        default=30,
        help="Top-N quality-filtered names (default 30 keeps fan-out under cap).",
    )
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path("/tmp/sleeve_qb_research"),
        help="Directory for the local artifact dump (parquet + manifest).",
    )
    p.add_argument(
        "--use-modal",
        action="store_true",
        help="Submit to Modal instead of running in-process.",
    )
    p.add_argument(
        "--bucket",
        default=DEFAULT_ARTIFACT_BUCKET,
        help="S3 bucket for artifact mirror (only used with --upload-s3).",
    )
    p.add_argument(
        "--upload-s3",
        action="store_true",
        help="Mirror parquet + manifest to s3://{bucket}/QB/{date}/.",
    )
    p.add_argument(
        "--aws-profile",
        default="optionsr",
        help="AWS profile for S3 client (default 'optionsr').",
    )
    return p.parse_args(argv)


def _write_local_artifacts(out_dir: Path, df: pd.DataFrame, manifest: dict[str, object]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out_dir / "results.parquet")
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    logger.info("wrote %d rows to %s", len(df), out_dir)


def _upload_s3(out_dir: Path, *, bucket: str, prefix: str, aws_profile: str) -> str:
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
                    ServerSideEncryption="AES256",
                )
            logger.info("uploaded s3://%s/%s/%s", bucket, prefix, path.name)
    return f"s3://{bucket}/{prefix}/"


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])

    grid = build_param_grid()
    universe = build_universe(size=args.universe_size)
    n_jobs = len(grid) * len(universe) * len(WALK_FORWARD_FOLDS)
    logger.info(
        "sleeve QB research sweep: grid=%d universe=%d folds=%d jobs=%d",
        len(grid),
        len(universe),
        len(WALK_FORWARD_FOLDS),
        n_jobs,
    )

    sweep_id = new_sweep_id(prefix="qb-research")
    started_at = datetime.datetime.now(tz=datetime.UTC)
    if args.use_modal:
        df = run_sweep(
            "QB",
            list(universe),
            list(grid),
            list(WALK_FORWARD_FOLDS),
            override_cost_cap=True,
        )
    else:
        df = run_local_sweep(
            "QB",
            list(universe),
            list(grid),
            list(WALK_FORWARD_FOLDS),
        )
    finished_at = datetime.datetime.now(tz=datetime.UTC)
    wall_seconds = (finished_at - started_at).total_seconds()
    logger.info("sweep_done rows=%d wall_seconds=%.2f", len(df), wall_seconds)

    decision = check_promotion(df, thresholds=sleeve_qb_thresholds())
    logger.info(
        "promotion decision: passed=%s n_param_rows=%d n_param_rows_passed=%d",
        decision.passed,
        decision.n_param_rows,
        decision.n_param_rows_passed,
    )

    th = sleeve_qb_thresholds()
    manifest: dict[str, object] = {
        "sleeve": "QB",
        "sweep_id": sweep_id,
        "sweep_date": "2026-05-02",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "wall_seconds": wall_seconds,
        "kernel_version": str(df["kernel_version"].iloc[0]) if len(df) else "n/a",
        "n_universe": len(universe),
        "universe": list(universe),
        "n_param_rows": len(grid),
        "n_jobs": n_jobs,
        "n_walk_forward_folds": len(WALK_FORWARD_FOLDS),
        "folds": [list(f) for f in WALK_FORWARD_FOLDS],
        "thresholds": {
            "hit_rate_floor": th.hit_rate_floor,
            "profit_factor_floor": th.profit_factor_floor,
            "sharpe_floor": th.sharpe_floor,
            "max_dd_ceiling": th.max_dd_ceiling,
            "min_trades": th.min_trades,
            "param_robustness_k": th.param_robustness_k,
            "param_robustness_n": th.param_robustness_n,
        },
        "promotion_decision": decision.to_dict(),
        "notes": (
            "Synthetic kernel (kernel_version=0.0.1-synthetic). Real "
            "Lumibot + ThetaData kernel wires in Wave G. The fail-closed "
            "decision below reflects substrate verification only."
        ),
    }
    _write_local_artifacts(args.output_dir, df, manifest)

    if args.upload_s3:
        date_iso = datetime.date.today().isoformat()
        prefix = f"QB/{date_iso}"
        uri = _upload_s3(
            args.output_dir,
            bucket=args.bucket,
            prefix=prefix,
            aws_profile=args.aws_profile,
        )
        logger.info("s3_uploaded uri=%s", uri)

    print("=" * 72)
    print("SLEEVE QB RESEARCH SUMMARY (2026-05-02)")
    print("=" * 72)
    print(f"- Grid size: {len(grid)} viable param rows (post §2.7 viability filter)")
    print(f"- Universe: {len(universe)} quality-filtered names")
    print(f"- Total jobs: {n_jobs:,} (under 50K cap: {n_jobs <= 50_000})")
    print(f"- Sweep result rows: {len(df):,} (kernel_version={manifest['kernel_version']})")
    print(
        "- Promotion decision: "
        f"passed={decision.passed}, "
        f"n_passed={decision.n_param_rows_passed}/{decision.n_param_rows}"
    )
    failing_summary_obj = decision.to_dict().get("failing_summary", {}) or {}
    failing: dict[str, int] = (
        dict(failing_summary_obj) if isinstance(failing_summary_obj, dict) else {}
    )
    print(f"- Top failing gates: {dict(sorted(failing.items(), key=lambda x: -x[1])[:3])}")
    print("=" * 72)

    return 0 if decision.passed else 1


if __name__ == "__main__":
    os.environ.setdefault("OPTIONSR_NO_MODAL", "1")
    sys.exit(main())
