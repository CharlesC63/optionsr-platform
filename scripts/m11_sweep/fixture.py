"""Golden fixture writer.

`tests/fixtures/sleeve_a_baseline_v1.json` snapshot of metrics + provenance.
The fixture is what M11.4 regression tests pin against.
"""
from __future__ import annotations
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from .config import CanaryConfig, FIXTURE_PATH, REPO_ROOT


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True
        ).strip()
    except Exception as e:
        return f"<git-sha-failed: {e!r}>"


def _git_dirty() -> bool:
    try:
        s = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain"], text=True
        )
        return bool(s.strip())
    except Exception:
        return False


def write_fixture(
    cfg: CanaryConfig,
    backtest_summary: Dict[str, Any],
    walk_forward: Dict[str, Any],
    eight_gate: Dict[str, Any],
    dsr: Dict[str, Any],
    pbo: Dict[str, Any],
    cpcv: Dict[str, Any],
    out_path: Path = FIXTURE_PATH,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)

    fixture = {
        "schema_version": "1",
        "sleeve_version": cfg.sleeve.sleeve_version,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "git_sha": _git_sha(),
        "git_dirty": _git_dirty(),
        "config_hash": cfg.hash(),
        "config": cfg.to_dict(),
        "backtest_summary": backtest_summary,
        "walk_forward": walk_forward,
        "eight_gate": eight_gate,
        "dsr": dsr,
        "pbo": pbo,
        "cpcv": cpcv,
    }

    out_path.write_text(json.dumps(fixture, indent=2, sort_keys=True, default=str))
    return out_path
