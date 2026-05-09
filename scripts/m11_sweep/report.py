"""Markdown summary report at experiments/sleeve_a/results/spy_canary_v1.md."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from .config import CanaryConfig, REPORT_PATH


def _fmt(v):
    if v is None:
        return "n/a"
    if isinstance(v, float):
        if abs(v) < 1e-4 or abs(v) >= 1e6:
            return f"{v:.4e}"
        return f"{v:.4f}"
    if isinstance(v, dict):
        return "..."
    return str(v)


def _kv_table(d: Dict[str, Any]) -> str:
    if not d:
        return "_(empty)_\n"
    rows = ["| field | value |", "| --- | --- |"]
    for k, v in d.items():
        if k.startswith("_"):
            continue
        rows.append(f"| `{k}` | {_fmt(v)} |")
    return "\n".join(rows) + "\n"


def write_report(
    cfg: CanaryConfig,
    backtest_summary: Dict[str, Any],
    walk_forward: Dict[str, Any],
    eight_gate: Dict[str, Any],
    dsr: Dict[str, Any],
    pbo: Dict[str, Any],
    cpcv: Dict[str, Any],
    fixture_path: Path,
    out_path: Path = REPORT_PATH,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)

    md = []
    md.append(f"# Sleeve A SPY Canary — {cfg.sleeve.sleeve_version}\n")
    md.append(f"_Generated {datetime.now(timezone.utc).isoformat()}_\n")
    md.append(f"\nConfig hash: `{cfg.hash()}`\n")
    md.append(f"\nFixture: `{fixture_path}`\n")

    md.append("\n## Sleeve Config\n")
    md.append(_kv_table(cfg.to_dict().get("sleeve", {})))

    md.append("\n## Backtest Summary\n")
    for sym, d in backtest_summary.get("per_symbol", {}).items():
        md.append(f"\n### {sym}\n")
        md.append(_kv_table(d))

    md.append("\n## Walk-Forward (Lock 4 grading)\n")
    md.append(_kv_table(walk_forward))

    md.append("\n## Eight-Gate Validator\n")
    md.append(_kv_table(eight_gate))

    md.append("\n## Deflated Sharpe (Bailey-LdP)\n")
    md.append(_kv_table(dsr))

    md.append("\n## PBO (CSCV S=16)\n")
    md.append(_kv_table(pbo))

    md.append("\n## CPCV (López de Prado §12.5)\n")
    md.append(_kv_table(cpcv))

    md.append("\n---\n_M11.4 SPY canary, trigger-only, no scale-in._\n")

    out_path.write_text("\n".join(md))
    return out_path
