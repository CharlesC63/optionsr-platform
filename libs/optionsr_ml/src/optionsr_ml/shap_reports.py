# ruff: noqa: N803
"""SHAP per-sleeve report generators.

Two outputs per call:

- ``{report_dir}/shap_{sleeve}.json`` — machine-readable summary used by
  the dashboard and downstream calibration jobs.
- ``{report_dir}/shap_{sleeve}.md`` — human-readable Markdown table
  suitable for paste into ``optionsr_logs/`` review notes.
"""

from __future__ import annotations

import datetime
import json
import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from optionsr_ml.shap_attribution import (
    ShapResult,
    compute_shap_values,
    feature_importance_summary,
    per_sample_top_features,
    top_k_features,
)

logger = logging.getLogger(__name__)


def build_sleeve_report(
    sleeve: str,
    model: Any,
    X: pd.DataFrame | np.ndarray,
    *,
    model_type: str = "tree",
    feature_names: list[str] | None = None,
    top_k: int = 10,
    sample_top_k: int = 5,
    sample_limit: int = 20,
) -> dict[str, Any]:
    """Compute the structured SHAP report for one sleeve.

    The report carries:

    - ``mean_abs_shap`` — feature-importance dict.
    - ``top_features`` — ordered ``(name, mean_abs_shap)`` list.
    - ``per_sample`` — first ``sample_limit`` rows with their top-``k``
      drivers.
    - ``base_value`` — model expected value over the background.
    """

    if isinstance(X, pd.DataFrame) and feature_names is None:
        feature_names = [str(c) for c in X.columns]

    result: ShapResult = compute_shap_values(model, X, model_type=model_type)  # type: ignore[arg-type]
    if feature_names is not None:
        result = ShapResult(
            values=result.values,
            base_value=result.base_value,
            feature_names=list(feature_names),
            model_type=result.model_type,
        )

    importance = feature_importance_summary(result)
    top = top_k_features(result, k=top_k)
    samples = per_sample_top_features(result, k=sample_top_k)[:sample_limit]

    return {
        "sleeve": sleeve,
        "generated_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        "model_type": model_type,
        "n_samples": int(result.values.shape[0]),
        "n_features": int(result.values.shape[1]),
        "base_value": float(result.base_value),
        "mean_abs_shap": importance,
        "top_features": [{"feature": name, "mean_abs_shap": value} for name, value in top],
        "per_sample": [
            [{"feature": name, "shap": value} for name, value in row] for row in samples
        ],
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Render the structured report into a Markdown document."""

    lines: list[str] = []
    lines.append(f"# SHAP report — sleeve `{report['sleeve']}`")
    lines.append("")
    lines.append(f"- generated_at: `{report['generated_at']}`")
    lines.append(f"- model_type: `{report['model_type']}`")
    lines.append(f"- n_samples: `{report['n_samples']}`")
    lines.append(f"- n_features: `{report['n_features']}`")
    lines.append(f"- base_value: `{report['base_value']:.6f}`")
    lines.append("")
    lines.append("## Top features (mean |SHAP|)")
    lines.append("")
    lines.append("| Rank | Feature | Mean \\|SHAP\\| |")
    lines.append("| ---: | :--- | ---: |")
    for i, row in enumerate(report["top_features"], start=1):
        lines.append(f"| {i} | `{row['feature']}` | {row['mean_abs_shap']:.6f} |")
    lines.append("")

    if report["per_sample"]:
        lines.append("## Per-sample top drivers (first rows)")
        lines.append("")
        lines.append("| Sample | Top features |")
        lines.append("| ---: | :--- |")
        for i, row in enumerate(report["per_sample"]):
            chunks = [f"`{c['feature']}` ({c['shap']:+.4f})" for c in row]
            lines.append(f"| {i} | {', '.join(chunks)} |")
        lines.append("")

    return "\n".join(lines)


def write_sleeve_report(
    sleeve: str,
    model: Any,
    X: pd.DataFrame | np.ndarray,
    report_dir: str | Path,
    *,
    model_type: str = "tree",
    feature_names: list[str] | None = None,
    top_k: int = 10,
    sample_top_k: int = 5,
    sample_limit: int = 20,
) -> dict[str, Path]:
    """Compute the report and write JSON + Markdown to ``report_dir``.

    Returns a mapping ``{"json": ..., "markdown": ...}`` of the paths
    that were written.
    """

    report = build_sleeve_report(
        sleeve,
        model,
        X,
        model_type=model_type,
        feature_names=feature_names,
        top_k=top_k,
        sample_top_k=sample_top_k,
        sample_limit=sample_limit,
    )

    out_dir = Path(report_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / f"shap_{sleeve}.json"
    md_path = out_dir / f"shap_{sleeve}.md"

    json_path.write_text(json.dumps(report, indent=2, sort_keys=True))
    md_path.write_text(render_markdown(report))
    logger.info(
        "shap_reports.write",
        extra={"sleeve": sleeve, "json": str(json_path), "md": str(md_path)},
    )
    return {"json": json_path, "markdown": md_path}


__all__ = [
    "build_sleeve_report",
    "render_markdown",
    "write_sleeve_report",
]
