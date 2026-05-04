"""Sleeve-0DTE real-runner smoke driver.

Runs a tiny in-process sweep against the seeded fixture cache at
``s3://optionsr-research-artifacts/fixtures/smoke_2026_05_03/`` so we
can prove the new ``sleeve_0dte.run_one_fold`` is dispatched (and
produces sleeve-specific results), not the placeholder fallback.

The script:

1. Resolves the fixture-rooted :class:`ThetaCacheReader` (mirroring the
   pattern used by ``real_kernel_smoke.py`` and the Sleeve-B3 smoke
   driver).
2. Runs a 4-param-set x 1-symbol (SPX-only) x 1-fold sweep with
   ``kernel_mode="real"``.
3. Captures the resulting result dicts from the real 0DTE runner.
4. Forces the placeholder fallback to run on the same grid (by
   monkey-patching ``_resolve_sleeve_runner`` to bypass sleeve_0dte) and
   compares row-by-row.

Output is a structured JSON summary on stdout suitable for capture into
``optionsr_logs/sleeve_0dte_real_smoke_2026-05-03.md``.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import time
from pathlib import Path
from typing import Any

import boto3
import pandas as pd
from optionsr_compute import data_loader, modal_runner

FIXTURE_PREFIX = "fixtures/smoke_2026_05_03"
BUCKET = "optionsr-research-artifacts"
FOLD = ("2024-01-02", "2024-03-29")
# 0DTE is SPX-only per Sleeve Research Plan §2.5.5. The fixture seed
# uses SPY as the cached underlying for the smoke harness; the runner
# universe-gate will return ``n_trades=0`` rows but still emit
# distinguishable result shapes versus the placeholder path.
UNIVERSE = ("SPX",)

# 0DTE parameter grid - mirrors the design doc gates and exit ladder.
PARAM_GRID: list[dict[str, Any]] = [
    {
        "vix": 12.0,
        "gex": "positive",
        "vix_ceiling": 30.0,
        "vix_pc_ceiling": 18.0,
        "realized_vol_ceiling": 0.40,
        "upper_barrier_pct": 0.50,
        "lower_barrier_pct_credit": -1.00,
        "lower_barrier_pct_debit": -0.50,
        "atm_spread_max": 0.05,
        "cooldown_days": 1,
        "daily_cap": 1,
    },
    {
        "vix": 22.0,
        "gex": "positive",
        "vix_ceiling": 30.0,
        "vix_pc_ceiling": 18.0,
        "realized_vol_ceiling": 0.45,
        "upper_barrier_pct": 0.40,
        "lower_barrier_pct_credit": -1.00,
        "lower_barrier_pct_debit": -0.50,
        "atm_spread_max": 0.07,
        "cooldown_days": 1,
        "daily_cap": 1,
    },
    {
        "vix": 19.0,
        "gex": "negative",
        "vix_ceiling": 30.0,
        "vix_pc_ceiling": 18.0,
        "realized_vol_ceiling": 0.50,
        "upper_barrier_pct": 0.60,
        "lower_barrier_pct_credit": -1.00,
        "lower_barrier_pct_debit": -0.50,
        "atm_spread_max": 0.05,
        "cooldown_days": 1,
        "daily_cap": 1,
    },
    {
        "vix": 14.0,
        "gex": "positive",
        "vix_ceiling": 30.0,
        "vix_pc_ceiling": 18.0,
        "realized_vol_ceiling": 0.35,
        "upper_barrier_pct": 0.50,
        "lower_barrier_pct_credit": -0.80,
        "lower_barrier_pct_debit": -0.40,
        "atm_spread_max": 0.05,
        "cooldown_days": 1,
        "daily_cap": 1,
    },
]


class _FixtureReader(data_loader.ThetaCacheReader):
    """Re-roots the manifest URL onto the fixture prefix."""

    def __init__(self, s3_client: Any, local_root: str) -> None:
        super().__init__(
            bucket=BUCKET,
            local_cache_dir=local_root,
            s3_client=s3_client,
        )

    def _load_manifest(self) -> dict[str, data_loader.CacheManifestEntry]:
        with self._lock:
            if self._manifest is not None:
                return self._manifest
            obj = self._client().get_object(
                Bucket=BUCKET,
                Key=f"{FIXTURE_PREFIX}/thetadata-cache/v1/manifest.json",
            )
            payload = json.loads(obj["Body"].read())
            out: dict[str, data_loader.CacheManifestEntry] = {}
            for row in payload.get("entries", []):
                key = (
                    f"{row['symbol']}|{row['dataset']}|"
                    f"{int(row['year']):04d}|{int(row['month']):02d}"
                )
                out[key] = data_loader.CacheManifestEntry(
                    symbol=row["symbol"],
                    dataset=row["dataset"],
                    year=int(row["year"]),
                    month=int(row["month"]),
                    row_count=int(row["row_count"]),
                    sha256=row["sha256"],
                    s3_key=row["s3_key"],
                )
            self._manifest = out
            return out


def _build_fixture_factory(s3: Any, local_root: str) -> Any:
    def _factory() -> Any:
        return _FixtureReader(s3, local_root)

    return _factory


def _safe_float(x: Any) -> Any:
    if isinstance(x, float):
        if math.isnan(x):
            return None
        if math.isinf(x):
            return "inf" if x > 0 else "-inf"
        return round(x, 6)
    return x


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    return {k: _safe_float(v) for k, v in row.items()}


def _run_sweep(reader_factory: Any) -> pd.DataFrame:
    original = modal_runner._build_reader
    modal_runner._build_reader = reader_factory
    try:
        wall_start = time.time()
        df = modal_runner.run_local_sweep(
            sleeve="0dte",
            universe=list(UNIVERSE),
            param_grid=PARAM_GRID,
            folds=[FOLD],
            kernel_mode="real",
        )
        wall_seconds = time.time() - wall_start
    finally:
        modal_runner._build_reader = original
    df = df.copy()
    df.attrs["wall_seconds"] = round(wall_seconds, 3)
    return df


def _force_placeholder_resolver() -> Any:
    """Monkey-patch the resolver to skip sleeve_0dte module discovery."""

    original = modal_runner._resolve_sleeve_runner
    placeholder: Any = lambda _sleeve: modal_runner._default_run_one_fold  # noqa: E731
    modal_runner._resolve_sleeve_runner = placeholder
    return original


def _restore_resolver(original: Any) -> None:
    modal_runner._resolve_sleeve_runner = original


def main() -> dict[str, Any]:
    profile = os.environ.get("AWS_PROFILE", "optionsr")
    s3 = boto3.Session(profile_name=profile).client("s3")
    local_root = os.environ.get("OPTIONSR_SMOKE_LOCAL_CACHE", "/tmp/optionsr-0dte-smoke-cache")
    Path(local_root).mkdir(parents=True, exist_ok=True)
    factory = _build_fixture_factory(s3, local_root)

    real_df = _run_sweep(factory)
    real_wall = real_df.attrs.get("wall_seconds")

    original_resolver = _force_placeholder_resolver()
    try:
        placeholder_df = _run_sweep(factory)
    finally:
        _restore_resolver(original_resolver)
    placeholder_wall = placeholder_df.attrs.get("wall_seconds")

    real_records = [_normalize_row(r) for r in real_df.to_dict(orient="records")]
    placeholder_records = [_normalize_row(r) for r in placeholder_df.to_dict(orient="records")]

    metric_cols = (
        "n_trades",
        "sharpe",
        "hit_rate",
        "pnl",
        "max_dd",
        "bid_ask_cost",
        "commission_cost",
        "total_fees",
    )
    differing_rows = 0
    diff_samples: list[dict[str, Any]] = []
    for real_row, placeholder_row in zip(real_records, placeholder_records, strict=True):
        diffs: dict[str, dict[str, Any]] = {}
        for col in metric_cols:
            real_val = real_row.get(col)
            placeholder_val = placeholder_row.get(col)
            if real_val != placeholder_val:
                diffs[col] = {"real": real_val, "placeholder": placeholder_val}
        if diffs:
            differing_rows += 1
            if len(diff_samples) < 4:
                diff_samples.append(
                    {
                        "symbol": real_row.get("symbol"),
                        "params": real_row.get("params"),
                        "diffs": diffs,
                    }
                )

    real_kernel_versions = sorted({str(v) for v in real_df.get("kernel_version", [])})
    placeholder_kernel_versions = sorted({str(v) for v in placeholder_df.get("kernel_version", [])})

    # Verdict: differing rows OR identical kernel_version stamps that
    # come from different code paths (real path stamps the same
    # ``1.0.0-real`` as placeholder, so we lean on metric divergence).
    verdict = "WIRING_PROVEN" if differing_rows > 0 else "WIRING_SUSPECT"

    return {
        "fixture_prefix": FIXTURE_PREFIX,
        "fold": list(FOLD),
        "universe": list(UNIVERSE),
        "param_grid_size": len(PARAM_GRID),
        "expected_rows": len(UNIVERSE) * len(PARAM_GRID),
        "real_runner": {
            "wall_seconds": real_wall,
            "rows": len(real_df),
            "kernel_versions": real_kernel_versions,
            "samples": real_records,
        },
        "placeholder_runner": {
            "wall_seconds": placeholder_wall,
            "rows": len(placeholder_df),
            "kernel_versions": placeholder_kernel_versions,
            "samples": placeholder_records,
        },
        "comparison": {
            "differing_rows": differing_rows,
            "total_rows": len(real_records),
            "diff_samples": diff_samples,
            "verdict": verdict,
        },
        "ran_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
    }


if __name__ == "__main__":  # pragma: no cover
    summary = main()
    print(json.dumps(summary, indent=2, default=str))
