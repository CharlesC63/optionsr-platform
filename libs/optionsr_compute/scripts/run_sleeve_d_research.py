"""Run the sleeve-D research sweep locally and emit artifacts.

Drives the local in-process sweep (no Modal token, no S3 write) and
applies the §2.7 fail-closed promotion check. The script prints a
six-bullet summary that the parent agent can copy into the research
report.

Usage:
    python -m optionsr_compute.scripts.run_sleeve_d_research \\
        [--universe-size 25] [--output-dir /tmp/sleeve_d]

This script is research-only — it never writes to S3 and never
schedules cloud Modal jobs. Cloud sweeps run via
``python -m optionsr_compute.cli sweep --sleeve D ...`` once a Modal
token is configured.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

import pandas as pd
from optionsr_compute.modal_runner import run_local_sweep
from optionsr_compute.sleeves.sleeve_d import (
    build_param_grid,
    build_universe,
    check_promotion,
    sleeve_d_thresholds,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("sleeve_d_research")


WALK_FORWARD_FOLDS = (
    ("2024-01-01", "2024-04-01"),
    ("2024-04-01", "2024-07-01"),
    ("2024-07-01", "2024-10-01"),
    ("2024-10-01", "2025-01-01"),
    ("2025-01-01", "2025-04-01"),
)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sleeve D research sweep")
    p.add_argument(
        "--universe-size",
        type=int,
        default=25,
        help="Top-N high-IVR names. Default 25 keeps the local sweep under the 50K cap.",
    )
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path("/tmp/sleeve_d_research"),
        help="Directory for the local artifact dump (parquet + manifest).",
    )
    return p.parse_args(argv)


def _write_local_artifacts(out_dir: Path, df: pd.DataFrame, manifest: dict[str, object]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out_dir / "results.parquet")
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    logger.info("wrote %d rows to %s", len(df), out_dir)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])

    grid = build_param_grid()
    universe = build_universe(size=args.universe_size)
    n_jobs = len(grid) * len(universe) * len(WALK_FORWARD_FOLDS)
    logger.info(
        "sleeve D research sweep: grid=%d universe=%d folds=%d jobs=%d",
        len(grid),
        len(universe),
        len(WALK_FORWARD_FOLDS),
        n_jobs,
    )

    df = run_local_sweep(
        sleeve="D",
        universe=universe,
        param_grid=grid,
        folds=WALK_FORWARD_FOLDS,
    )
    logger.info("sweep returned %d rows", len(df))

    decision = check_promotion(df, thresholds=sleeve_d_thresholds())
    logger.info(
        "promotion decision: passed=%s n_param_rows=%d n_param_rows_passed=%d",
        decision.passed,
        decision.n_param_rows,
        decision.n_param_rows_passed,
    )

    manifest = {
        "sleeve": "D",
        "sweep_date": "2026-05-02",
        "kernel_version": df["kernel_version"].iloc[0] if len(df) else "n/a",
        "n_universe": len(universe),
        "universe": list(universe),
        "n_param_rows": len(grid),
        "n_jobs": n_jobs,
        "n_walk_forward_folds": len(WALK_FORWARD_FOLDS),
        "thresholds": {
            "max_dd_ceiling": sleeve_d_thresholds().max_dd_ceiling,
            "hit_rate_floor": sleeve_d_thresholds().hit_rate_floor,
            "profit_factor_floor": sleeve_d_thresholds().profit_factor_floor,
            "sharpe_floor": sleeve_d_thresholds().sharpe_floor,
            "min_trades": sleeve_d_thresholds().min_trades,
        },
        "promotion_decision": decision.to_dict(),
        "notes": (
            "Synthetic kernel run (kernel_version=0.0.1-synthetic). Real "
            "Lumibot+ThetaData kernel is wired in Wave C. The fail-closed "
            "decision below reflects substrate verification, not real edge."
        ),
    }
    _write_local_artifacts(args.output_dir, df, manifest)

    # Six-bullet summary for the agent driver.
    print("=" * 72)
    print("SLEEVE D RESEARCH SUMMARY (2026-05-02)")
    print("=" * 72)
    print(f"- Grid size: {len(grid)} viable param rows (post §2.7 viability filter)")
    print(f"- Universe: {len(universe)} high-IVR names (top-{args.universe_size})")
    print(f"- Total jobs: {n_jobs:,} (under 50K cap: {n_jobs <= 50_000})")
    print(f"- Sweep result rows: {len(df):,} (kernel_version={manifest['kernel_version']})")
    print(
        "- Promotion decision: "
        f"passed={decision.passed}, "
        f"n_passed={decision.n_param_rows_passed}/{decision.n_param_rows}"
    )
    failing: dict[str, int] = decision.to_dict().get("failing_summary", {}) or {}
    print(f"- Top failing gates: {dict(sorted(failing.items(), key=lambda x: -x[1])[:3])}")
    print("=" * 72)

    # Fail-closed return code: non-zero when no row clears all 8 gates.
    return 0 if decision.passed else 1


if __name__ == "__main__":
    os.environ.setdefault("OPTIONSR_NO_MODAL", "1")
    sys.exit(main())
