"""Command-line entry point for sleeve sweeps.

Usage::

    python -m optionsr_compute.cli sweep \
        --sleeve B1 \
        --universe spy_top_50 \
        --grid configs/b1_grid.yaml \
        --folds 5y \
        --out s3://optionsr-research-artifacts

The CLI is a thin wrapper over :func:`optionsr_compute.modal_runner.run_sweep`
plus :func:`write_artifacts`. Quants can launch sweeps without touching
Modal directly.
"""

from __future__ import annotations

import argparse
import datetime
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from optionsr_compute.eight_gate import evaluate_from_frame
from optionsr_compute.modal_runner import (
    DEFAULT_ARTIFACT_BUCKET,
    new_sweep_id,
    run_local_sweep,
    run_sweep,
    write_artifacts,
)

logger = logging.getLogger(__name__)
UTC = datetime.UTC

_BUILTIN_UNIVERSES: dict[str, tuple[str, ...]] = {
    "spy_only": ("SPY",),
    "spy_qqq": ("SPY", "QQQ"),
    "spy_top_50": (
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
        "JPM",
        "BAC",
        "WFC",
        "GS",
        "MS",
        "XOM",
        "CVX",
        "COP",
        "SLB",
        "OXY",
        "WMT",
        "TGT",
        "HD",
        "LOW",
        "COST",
        "PEP",
        "KO",
        "MCD",
        "SBUX",
        "NKE",
        "UNH",
        "JNJ",
        "PFE",
        "MRK",
        "ABBV",
        "DIS",
        "NFLX",
        "WBD",
        "CMCSA",
        "VZ",
        "T",
        "ORCL",
        "CRM",
        "ADBE",
        "INTC",
        "AMD",
        "AVGO",
        "QCOM",
        "TXN",
        "MU",
    ),
}


def _resolve_universe(label: str) -> tuple[str, ...]:
    if label in _BUILTIN_UNIVERSES:
        return _BUILTIN_UNIVERSES[label]
    if "," in label:
        return tuple(s.strip() for s in label.split(",") if s.strip())
    raise SystemExit(
        f"unknown universe label {label!r}; "
        f"choose one of {sorted(_BUILTIN_UNIVERSES)} or pass a comma-separated list"
    )


def _load_grid(path_or_inline: str) -> list[dict[str, Any]]:
    p = Path(path_or_inline)
    if p.exists():
        text = p.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    else:
        try:
            data = yaml.safe_load(path_or_inline)
        except yaml.YAMLError as exc:
            raise SystemExit(f"failed to parse inline grid: {exc}") from exc
    if not isinstance(data, list):
        raise SystemExit("grid must be a YAML list of mappings")
    out: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            raise SystemExit("each grid entry must be a mapping")
        out.append(dict(item))
    return out


def _resolve_folds(label: str) -> list[tuple[str, str]]:
    """Resolve a fold preset (``5y``, ``2y``, ``smoke``) into start/end pairs."""

    today = datetime.date.today()
    presets: dict[str, list[tuple[str, str]]] = {
        "smoke": [
            (str(today.replace(year=today.year - 1)), str(today)),
            (
                str(today.replace(year=today.year - 2)),
                str(today.replace(year=today.year - 1)),
            ),
        ],
        "2y": [
            (
                str(today.replace(year=today.year - 2)),
                str(today.replace(year=today.year - 1)),
            ),
            (str(today.replace(year=today.year - 1)), str(today)),
        ],
        "5y": [
            (
                str(today.replace(year=today.year - 5)),
                str(today.replace(year=today.year - 4)),
            ),
            (
                str(today.replace(year=today.year - 4)),
                str(today.replace(year=today.year - 3)),
            ),
            (
                str(today.replace(year=today.year - 3)),
                str(today.replace(year=today.year - 2)),
            ),
            (
                str(today.replace(year=today.year - 2)),
                str(today.replace(year=today.year - 1)),
            ),
            (str(today.replace(year=today.year - 1)), str(today)),
        ],
    }
    if label in presets:
        return presets[label]
    raise SystemExit(f"unknown folds preset {label!r}; choose one of {sorted(presets)}")


def _parse_out_uri(out: str) -> tuple[str, str | None]:
    """Split ``s3://bucket/optional/prefix`` into (bucket, prefix)."""

    if not out.startswith("s3://"):
        raise SystemExit("--out must be an s3://bucket[/prefix] URI")
    body = out[len("s3://") :]
    parts = body.split("/", 1)
    bucket = parts[0]
    prefix = parts[1] if len(parts) > 1 else None
    return bucket, prefix


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="optionsr-compute",
        description="OptionsR research compute substrate CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sweep_p = sub.add_parser("sweep", help="Launch a sleeve sweep on Modal.")
    sweep_p.add_argument("--sleeve", required=True)
    sweep_p.add_argument("--universe", required=True)
    sweep_p.add_argument("--grid", required=True, help="YAML file or inline YAML list")
    sweep_p.add_argument("--folds", required=True, help="preset (smoke / 2y / 5y)")
    sweep_p.add_argument(
        "--out", default=f"s3://{DEFAULT_ARTIFACT_BUCKET}", help="s3://bucket[/prefix]"
    )
    sweep_p.add_argument("--sweep-id", default=None, help="optional explicit id")
    sweep_p.add_argument(
        "--local",
        action="store_true",
        help="run in-process (no Modal); useful for quick iteration",
    )
    sweep_p.add_argument(
        "--override-cost-cap",
        action="store_true",
        help="bypass the 50K-job safety cap",
    )
    sweep_p.add_argument(
        "--no-write",
        action="store_true",
        help="skip the S3 write (print summary only)",
    )
    sweep_p.add_argument("--aws-profile", default="optionsr")

    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ns = _parse_args(list(argv) if argv is not None else sys.argv[1:])

    if ns.command != "sweep":  # pragma: no cover — argparse already enforces
        raise SystemExit(f"unknown command {ns.command!r}")

    universe = _resolve_universe(ns.universe)
    grid = _load_grid(ns.grid)
    folds = _resolve_folds(ns.folds)
    bucket, _prefix = _parse_out_uri(ns.out)

    sweep_id = ns.sweep_id or new_sweep_id()
    logger.info(
        "sweep_started sleeve=%s universe=%d_names grid=%d_configs folds=%d sweep_id=%s",
        ns.sleeve,
        len(universe),
        len(grid),
        len(folds),
        sweep_id,
    )

    if ns.local:
        df = run_local_sweep(ns.sleeve, list(universe), grid, folds)
    else:
        df = run_sweep(
            ns.sleeve,
            list(universe),
            grid,
            folds,
            override_cost_cap=ns.override_cost_cap,
        )

    logger.info("sweep_completed rows=%d", len(df))

    if not df.empty and "sharpe" in df.columns:
        gate_input = df.rename(columns={"pnl": "return", "fold_start": "fold"})
        gate = evaluate_from_frame(gate_input, return_col="return", fold_col="fold")
        logger.info("eight_gate passed=%s failing=%s", gate.passed, list(gate.failing_gates()))
    else:
        gate = None

    if ns.no_write:
        return 0

    manifest: dict[str, Any] = {
        "command": "sweep",
        "sleeve": ns.sleeve,
        "universe_label": ns.universe,
        "universe": list(universe),
        "grid": grid,
        "folds": folds,
        "local": bool(ns.local),
        "eight_gate": gate.to_dict() if gate else None,
    }
    uri = write_artifacts(
        sweep_id,
        df,
        manifest,
        bucket=bucket,
        sleeve=ns.sleeve,
        aws_profile=ns.aws_profile,
    )
    logger.info("artifacts_written uri=%s", uri)
    print(uri)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
