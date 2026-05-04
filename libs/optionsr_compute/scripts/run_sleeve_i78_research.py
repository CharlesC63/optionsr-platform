"""Run the sleeve-I78 research sweep locally and emit artifacts.

Drives the in-process sweep (no Modal token, no S3 write) and applies
the §2.7 fail-closed promotion check for the 7-8 DTE weekly short-
premium sleeve. Cloud Modal sweeps run via
``python -m optionsr_compute.cli sweep --sleeve I78 ...`` once a Modal
token is configured.

Usage:
    python -m optionsr_compute.scripts.run_sleeve_i78_research \\
        [--universe-size 30] [--output-dir /tmp/sleeve_i78]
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
from optionsr_compute.sleeves.sleeve_i78 import (
    DEFAULT_UNIVERSE_SIZE,
    build_param_grid,
    build_universe,
    check_promotion,
    sleeve_i78_thresholds,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("sleeve_i78_research")


WALK_FORWARD_FOLDS = (
    ("2021-01-01", "2022-01-01"),
    ("2022-01-01", "2023-01-01"),
    ("2023-01-01", "2024-01-01"),
    ("2024-01-01", "2025-01-01"),
    ("2025-01-01", "2026-01-01"),
)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sleeve I78 research sweep")
    p.add_argument(
        "--universe-size",
        type=int,
        default=DEFAULT_UNIVERSE_SIZE,
        help="Top-N high-IVR weekly-enabled names. Default 30.",
    )
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path("/tmp/sleeve_i78_research"),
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
        "sleeve I78 research sweep: grid=%d universe=%d folds=%d jobs=%d",
        len(grid),
        len(universe),
        len(WALK_FORWARD_FOLDS),
        n_jobs,
    )

    df = run_local_sweep(
        sleeve="I78",
        universe=universe,
        param_grid=grid,
        folds=WALK_FORWARD_FOLDS,
    )
    logger.info("sweep returned %d rows", len(df))

    th = sleeve_i78_thresholds()
    decision = check_promotion(df, thresholds=th)
    logger.info(
        "promotion decision: passed=%s n_param_rows=%d n_param_rows_passed=%d",
        decision.passed,
        decision.n_param_rows,
        decision.n_param_rows_passed,
    )

    manifest = {
        "sleeve": "I78",
        "sweep_date": "2026-05-02",
        "kernel_version": df["kernel_version"].iloc[0] if len(df) else "n/a",
        "n_universe": len(universe),
        "universe": list(universe),
        "n_param_rows": len(grid),
        "n_jobs": n_jobs,
        "n_walk_forward_folds": len(WALK_FORWARD_FOLDS),
        "thresholds": {
            "max_dd_ceiling": th.max_dd_ceiling,
            "hit_rate_floor": th.hit_rate_floor,
            "profit_factor_floor": th.profit_factor_floor,
            "sharpe_floor": th.sharpe_floor,
            "min_trades": th.min_trades,
        },
        "promotion_decision": decision.to_dict(),
        "notes": (
            "Synthetic kernel run (kernel_version=0.0.1-synthetic). Real "
            "Lumibot+ThetaData kernel with weekly-expiry handling is wired "
            "in Wave C. The fail-closed verdict reflects substrate verification, "
            "not real edge."
        ),
    }
    _write_local_artifacts(args.output_dir, df, manifest)

    print("=" * 72)
    print("SLEEVE I78 RESEARCH SUMMARY (2026-05-02)")
    print("=" * 72)
    print(f"- Grid size: {len(grid)} viable param rows (post viability filter)")
    print(f"- Universe: {len(universe)} high-IVR weekly-enabled names")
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

    return 0 if decision.passed else 1


if __name__ == "__main__":
    os.environ.setdefault("OPTIONSR_NO_MODAL", "1")
    sys.exit(main())
