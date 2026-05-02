"""Sleeve A2 (Trend-Pullback Long) walk-forward research driver.

Fans the C1.2 parameter grid across the C1.1 trending universe over
five C1.3 walk-forward folds (2021-2025), enforces the C1.10 budget
gate before launch, runs the sweep on Modal (in-process fallback when
Modal is unavailable), and writes the C1.7 artifacts (parquet results
+ manifest) to S3.

Run:
    python -m optionsr_compute.scripts.run_sleeve_a2_research
    python -m optionsr_compute.scripts.run_sleeve_a2_research --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from optionsr_compute.modal_runner import (
    DEFAULT_ARTIFACT_BUCKET,
    new_sweep_id,
    run_local_sweep,
    run_sweep,
    write_artifacts,
)
from optionsr_compute.sleeves.sleeve_a2 import (
    DEFAULT_BUDGET_USD,
    DEFAULT_COST_PER_JOB_USD,
    assert_within_budget,
    build_param_grid,
    build_universe,
    check_promotion,
    estimate_job_count,
    estimate_sweep_cost_usd,
    sleeve_a2_thresholds,
)

_FOLDS: tuple[tuple[str, str], ...] = (
    ("2021-01-04", "2021-12-31"),
    ("2022-01-03", "2022-12-30"),
    ("2023-01-03", "2023-12-29"),
    ("2024-01-02", "2024-12-31"),
    ("2025-01-02", "2025-12-31"),
)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print sweep dimensions and exit without launching jobs.",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Force in-process execution (bypass Modal even if available).",
    )
    parser.add_argument(
        "--no-artifacts",
        action="store_true",
        help="Skip writing parquet + manifest to S3.",
    )
    parser.add_argument(
        "--bucket",
        default=DEFAULT_ARTIFACT_BUCKET,
        help="Override the S3 artifact bucket.",
    )
    parser.add_argument(
        "--budget-usd",
        type=float,
        default=DEFAULT_BUDGET_USD,
        help="Hard budget cap (USD) for the sweep.",
    )
    parser.add_argument(
        "--summary-out",
        type=Path,
        default=None,
        help="Optional path to write a JSON summary of the launch.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    grid = build_param_grid()
    universe = build_universe()
    folds = list(_FOLDS)

    n_jobs = estimate_job_count(
        n_param_rows=len(grid),
        universe_size=len(universe),
        n_folds=len(folds),
    )
    cost = estimate_sweep_cost_usd(n_jobs=n_jobs)
    assert_within_budget(n_jobs, budget_usd=args.budget_usd)

    print(
        f"sleeve=A2 grid={len(grid)} universe={len(universe)} "
        f"folds={len(folds)} jobs={n_jobs} cost=${cost:.2f} "
        f"budget=${args.budget_usd:.2f}"
    )

    if args.dry_run:
        return 0

    runner = run_local_sweep if args.local else run_sweep
    df = runner("A2", universe, grid, folds)
    print(f"sweep produced {len(df)} result rows")

    promotion = check_promotion(df, thresholds=sleeve_a2_thresholds())
    print(
        f"promotion: passed={promotion.passed} "
        f"rows={promotion.n_param_rows} "
        f"rows_passed={promotion.n_param_rows_passed}"
    )

    sweep_uri: str | None = None
    if not args.no_artifacts and not df.empty:
        sweep_id = new_sweep_id("a2")
        manifest = {
            "sleeve": "A2",
            "grid_rows": len(grid),
            "universe_size": len(universe),
            "folds": [list(fold) for fold in folds],
            "n_jobs": n_jobs,
            "cost_usd": cost,
            "cost_per_job_usd": DEFAULT_COST_PER_JOB_USD,
            "budget_usd": args.budget_usd,
            "thresholds": sleeve_a2_thresholds().__dict__,
            "promotion": promotion.to_dict(),
        }
        sweep_uri = write_artifacts(
            sweep_id, df, manifest, bucket=args.bucket, sleeve="A2"
        )
        print(f"artifacts: {sweep_uri}")

    if args.summary_out is not None:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(
            json.dumps(
                {
                    "sleeve": "A2",
                    "grid_rows": len(grid),
                    "universe_size": len(universe),
                    "folds": len(folds),
                    "n_jobs": n_jobs,
                    "cost_usd": cost,
                    "promotion": promotion.to_dict(),
                    "sweep_uri": sweep_uri,
                },
                indent=2,
                sort_keys=True,
            )
        )

    return 0 if promotion.passed else 1


if __name__ == "__main__":
    sys.exit(main())
