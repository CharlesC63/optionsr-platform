"""Tests for ``scripts/ci/signal_yaml_gate.py`` (Phase 4 / Job 7).

The gate enforces the Master Plan v2 §8 contract on every PR that
touches ``signal_library/``: a matching hypothesis doc must exist and
must contain Sweep / Ablation / Walk-Forward sections plus an
experiment artifact reference.

These tests build temporary repo skeletons under ``tmp_path`` to
exercise the pure-function entry point ``evaluate_gate``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

# Load the gate module by file path — it lives under ``scripts/ci/`` and
# is not a regular installed package (no entry in pyproject members).
_REPO_ROOT = Path(__file__).resolve().parents[2]
_GATE_PATH = _REPO_ROOT / "scripts" / "ci" / "signal_yaml_gate.py"
_spec = importlib.util.spec_from_file_location("signal_yaml_gate", _GATE_PATH)
assert _spec is not None and _spec.loader is not None
signal_yaml_gate = importlib.util.module_from_spec(_spec)
sys.modules["signal_yaml_gate"] = signal_yaml_gate
_spec.loader.exec_module(signal_yaml_gate)


# Default hypothesis doc body that satisfies every gate.
_GOOD_DOC = """# Hypothesis: b3_capitulation_long v1

## Statement
SPX intraday capitulation reverses within five sessions.

## Edge Source
Behavioural — forced sellers exit at the close.

## Sweep Results
See experiment artifact.
- Experiment ID: 12345678-1234-1234-1234-1234567890ab
- Best params: {"lookback": 20}

## Ablation Results
Each feature contributes positively.
Artifact: s3://optionsr-experiments/2026/05/04/abc.tar.gz

## Walk-Forward Results
4-fold walk-forward Sharpe: 1.21 / 1.18 / 1.04 / 1.33
CPCV positive paths: 87%
DSR: 0.74; PBO: 0.18

## Decision
promote

## Rationale
DSR positive on every fold, PBO < 0.2, ablation positive contribution everywhere.
"""


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """Build a tmp 'repo' skeleton with signal_library/ + hypotheses/."""
    (tmp_path / "signal_library").mkdir()
    (tmp_path / "hypotheses").mkdir()
    return tmp_path


def _write_yaml(repo: Path, name: str) -> str:
    """Create the YAML file in signal_library/ and return its repo-relative path."""
    rel = f"signal_library/{name}"
    (repo / rel).write_text("# stub yaml\nsignal_id: stub\n", encoding="utf-8")
    return rel


def _write_doc(repo: Path, name: str, body: str = _GOOD_DOC) -> Path:
    path = repo / "hypotheses" / name
    path.write_text(body, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Required test cases
# ---------------------------------------------------------------------------


def test_no_signal_library_changes_passes(repo: Path) -> None:
    code, messages = signal_yaml_gate.evaluate_gate(
        ["libs/optionsr_db/src/foo.py", "README.md"], repo
    )
    assert code == 0
    assert any("no signal_library" in m for m in messages)


def test_signal_library_change_without_hypothesis_fails(repo: Path) -> None:
    yaml_path = _write_yaml(repo, "b3_capitulation_long_v1.yaml")
    # No hypothesis doc written.
    code, messages = signal_yaml_gate.evaluate_gate([yaml_path], repo)
    assert code == 1
    assert any("hypothesis doc not found" in m for m in messages)


def test_signal_library_change_with_hypothesis_passes(repo: Path) -> None:
    yaml_path = _write_yaml(repo, "b3_capitulation_long_v1.yaml")
    _write_doc(repo, "b3_capitulation_long_v1.md")
    code, messages = signal_yaml_gate.evaluate_gate([yaml_path], repo)
    assert code == 0, "\n".join(messages)
    assert any("PASSED" in m for m in messages)


def test_hypothesis_missing_sweep_section_fails(repo: Path) -> None:
    yaml_path = _write_yaml(repo, "b3_capitulation_long_v1.yaml")
    body = _GOOD_DOC.replace("## Sweep Results", "## Param Sweep")
    _write_doc(repo, "b3_capitulation_long_v1.md", body)
    code, messages = signal_yaml_gate.evaluate_gate([yaml_path], repo)
    assert code == 1
    assert any("Sweep Results" in m for m in messages)


def test_hypothesis_missing_ablation_section_fails(repo: Path) -> None:
    yaml_path = _write_yaml(repo, "b3_capitulation_long_v1.yaml")
    body = _GOOD_DOC.replace("## Ablation Results", "## Feature Ablation")
    _write_doc(repo, "b3_capitulation_long_v1.md", body)
    code, messages = signal_yaml_gate.evaluate_gate([yaml_path], repo)
    assert code == 1
    assert any("Ablation Results" in m for m in messages)


def test_hypothesis_missing_walkforward_section_fails(repo: Path) -> None:
    yaml_path = _write_yaml(repo, "b3_capitulation_long_v1.yaml")
    body = _GOOD_DOC.replace("## Walk-Forward Results", "## OOS Validation")
    _write_doc(repo, "b3_capitulation_long_v1.md", body)
    code, messages = signal_yaml_gate.evaluate_gate([yaml_path], repo)
    assert code == 1
    assert any("Walk-Forward Results" in m for m in messages)


# ---------------------------------------------------------------------------
# Extra invariants
# ---------------------------------------------------------------------------


def test_hypothesis_without_artifact_reference_fails(repo: Path) -> None:
    """Body has all sections but no S3 URI and no UUID — must fail."""
    yaml_path = _write_yaml(repo, "b3_capitulation_long_v1.yaml")
    body = _GOOD_DOC
    body = body.replace("12345678-1234-1234-1234-1234567890ab", "<uuid-here>")
    body = body.replace("s3://optionsr-experiments/2026/05/04/abc.tar.gz", "<artifact>")
    _write_doc(repo, "b3_capitulation_long_v1.md", body)
    code, messages = signal_yaml_gate.evaluate_gate([yaml_path], repo)
    assert code == 1
    assert any("experiment artifact" in m for m in messages)


def test_yaml_with_nonconforming_filename_fails(repo: Path) -> None:
    """Filenames must match {signal_id}_v{N}.yaml — bare names rejected."""
    yaml_path = _write_yaml(repo, "weird_name.yaml")
    code, messages = signal_yaml_gate.evaluate_gate([yaml_path], repo)
    assert code == 1
    assert any("does not match" in m for m in messages)


def test_multiple_signals_one_missing_fails(repo: Path) -> None:
    a = _write_yaml(repo, "a1_signal_v1.yaml")
    b = _write_yaml(repo, "a2_signal_v2.yaml")
    _write_doc(repo, "a1_signal_v1.md")
    # a2 hypothesis is intentionally missing.
    code, messages = signal_yaml_gate.evaluate_gate([a, b], repo)
    assert code == 1
    assert any("a2_signal_v2.md" in m for m in messages)
