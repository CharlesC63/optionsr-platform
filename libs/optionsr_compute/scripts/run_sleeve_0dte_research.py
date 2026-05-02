"""Run the sleeve 0DTE research sweep and emit artifacts.

Drives the local in-process sweep (no Modal token, no S3 write) and
applies the DEDICATED 0DTE-caps fail-closed promotion check. The
script prints a six-bullet summary for the parent agent.

Usage:
    python -m optionsr_compute.scripts.run_sleeve_0dte_research \\
        [--output-dir /tmp/sleeve_0dte]

This script is research-only — it never writes to S3 and never
schedules cloud Modal jobs. Cloud sweeps run via
``python -m optionsr_compute.cli sweep --sleeve 0DTE ...`` once a
Modal token is configured and the Wave G real intraday kernel is wired.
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
from optionsr_compute.sleeves.sleeve_0dte import (
    ASSIGNMENT_RISK_BPS,
    AUTO_LIQUIDATE_BPS,
    DEFENSIVE_SIGMA,
    GAMMA_TAIL_BPS,
    NOTIONAL_RISK_CAP_PER_DAY,
    SLEEVE_0DTE_MAX_DD_CEILING,
    TIME_STOP_HARD_ET,
    build_param_grid,
    build_universe,
    check_promotion,
    sleeve_0dte_thresholds,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("sleeve_0dte_research")


# Five rolling walk-forward folds spanning 2021-2025. Intraday day-by-
# day cross-validation lives inside the kernel (each fold replays every
# trading day in its window).
WALK_FORWARD_FOLDS = (
    ("2021-01-01", "2022-01-01"),
    ("2022-01-01", "2023-01-01"),
    ("2023-01-01", "2024-01-01"),
    ("2024-01-01", "2025-01-01"),
    ("2025-01-01", "2025-12-31"),
)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sleeve 0DTE research sweep")
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path("/tmp/sleeve_0dte_research"),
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
    universe = build_universe()
    n_jobs = len(grid) * len(universe) * len(WALK_FORWARD_FOLDS)
    logger.info(
        "sleeve 0DTE research sweep: grid=%d universe=%d folds=%d jobs=%d",
        len(grid),
        len(universe),
        len(WALK_FORWARD_FOLDS),
        n_jobs,
    )

    df = run_local_sweep(
        sleeve="0DTE",
        universe=universe,
        param_grid=grid,
        folds=WALK_FORWARD_FOLDS,
    )
    logger.info("sweep returned %d rows", len(df))

    decision = check_promotion(df, thresholds=sleeve_0dte_thresholds())
    logger.info(
        "promotion decision: passed=%s n_param_rows=%d n_param_rows_passed=%d",
        decision.passed,
        decision.n_param_rows,
        decision.n_param_rows_passed,
    )

    th = sleeve_0dte_thresholds()
    manifest: dict[str, object] = {
        "sleeve": "0DTE",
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
        "locked_constants": {
            "SLEEVE_0DTE_MAX_DD_CEILING": SLEEVE_0DTE_MAX_DD_CEILING,
            "NOTIONAL_RISK_CAP_PER_DAY": NOTIONAL_RISK_CAP_PER_DAY,
            "ASSIGNMENT_RISK_BPS": ASSIGNMENT_RISK_BPS,
            "AUTO_LIQUIDATE_BPS": AUTO_LIQUIDATE_BPS,
            "GAMMA_TAIL_BPS": GAMMA_TAIL_BPS,
            "TIME_STOP_HARD_ET": TIME_STOP_HARD_ET,
            "DEFENSIVE_SIGMA": DEFENSIVE_SIGMA,
        },
        "promotion_decision": decision.to_dict(),
        "data_acquisition_path": (
            "ThetaData OPTION.PRO 1-min option quote tape "
            "(/v2/hist/option/quote) for SPX/SPXW/SPY 0DTE chains, "
            "VIX9D + VIX intraday spot via INDEX.FREE tier "
            "(/v2/hist/index/eod). Synthetic minute-bar generator used "
            "for the substrate run; live path flips on with "
            "THETADATA_TOKEN env var + mode='thetadata' in Wave G rerun."
        ),
        "notes": (
            "Synthetic kernel run (kernel_version=0.0.1-synthetic). Real "
            "intraday Lumibot+ThetaData kernel is wired in Wave G. The "
            "fail-closed decision below reflects substrate verification, "
            "not real edge."
        ),
    }
    _write_local_artifacts(args.output_dir, df, manifest)

    print("=" * 72)
    print("SLEEVE 0DTE RESEARCH SUMMARY (2026-05-02)")
    print("=" * 72)
    print(f"- Grid size: {len(grid)} viable param rows (post §C1.2 viability filter)")
    print(f"- Universe: {len(universe)} SPX-family symbols (cash-settled preference)")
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
