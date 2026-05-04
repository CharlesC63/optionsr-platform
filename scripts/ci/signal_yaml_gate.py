"""Signal YAML CI gate — Phase 4 DoD enforcement (Master Plan v2 §8, Job 7).

When a PR touches ``signal_library/``, this gate enforces:

1. A matching hypothesis doc exists at
   ``hypotheses/{signal_id}_v{N}.md`` for every changed signal YAML
   (where ``signal_id`` and ``N`` are derived from the YAML filename
   ``{signal_id}_v{N}.yaml``).
2. The hypothesis doc contains the three mandatory sections:
   ``## Sweep Results``, ``## Ablation Results``, ``## Walk-Forward
   Results``.
3. The hypothesis doc references at least one experiment artifact:
   either an S3 URI (``s3://...``) or an experiment UUID
   (``Experiment ID: <uuid>``).

If no path under ``signal_library/`` is touched, the gate exits 0 and
prints a short note — this is the common case for non-signal PRs.

Exit codes:
    0 — gate passed (or no signal_library/ change in the diff).
    1 — gate failed; reasons are printed to stderr and stdout.

CLI:
    python scripts/ci/signal_yaml_gate.py \\
        --changed-files-from /tmp/changed_files.txt \\
        --repo-root .
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Required H2 section headings (markdown) on every hypothesis doc.
REQUIRED_SECTIONS: tuple[str, ...] = (
    "## Sweep Results",
    "## Ablation Results",
    "## Walk-Forward Results",
)

# Match an experiment-artifact reference: either an S3 URI or an
# explicit experiment UUID line.  We accept the canonical 8-4-4-4-12
# UUID form (case-insensitive) as well as ``s3://`` prefixed paths.
_S3_URI_RE = re.compile(r"s3://[A-Za-z0-9._\-/]+")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)

# A signal YAML file inside ``signal_library/`` must be named
# ``{signal_id}_v{N}.yaml`` (signal_id may include underscores;
# version is a positive integer).
_YAML_NAME_RE = re.compile(r"^(?P<signal_id>[A-Za-z0-9][A-Za-z0-9_]*)_v(?P<n>\d+)\.ya?ml$")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--changed-files-from",
        required=True,
        type=Path,
        help="Path to a file with newline-separated changed paths.",
    )
    parser.add_argument(
        "--repo-root",
        required=True,
        type=Path,
        help="Repo root directory (resolved before path lookups).",
    )
    return parser.parse_args(argv)


def _read_changed_files(path: Path) -> list[str]:
    """Return non-empty stripped lines from a ``--name-only`` git diff dump.

    Missing or empty file is treated as "no files changed" — that is a
    legitimate state on first push of a topic branch with an empty diff
    (rare, but the gate must not crash).
    """
    if not path.exists():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _signal_library_changes(changed: list[str]) -> list[str]:
    """Filter the diff list down to ``signal_library/<...>.yaml``."""
    return [
        p
        for p in changed
        if p.startswith("signal_library/") and (p.endswith(".yaml") or p.endswith(".yml"))
    ]


def _parse_signal_id_and_version(yaml_path: str) -> tuple[str, int] | None:
    """Extract ``(signal_id, N)`` from ``signal_library/{signal_id}_v{N}.yaml``.

    Returns ``None`` if the filename does not match the canonical
    convention — the gate then reports a diagnostic and fails.
    """
    name = Path(yaml_path).name
    match = _YAML_NAME_RE.match(name)
    if not match:
        return None
    return match.group("signal_id"), int(match.group("n"))


def _hypothesis_doc_path(repo_root: Path, signal_id: str, version: int) -> Path:
    return repo_root / "hypotheses" / f"{signal_id}_v{version}.md"


def _check_hypothesis_doc(doc_path: Path) -> list[str]:
    """Return a list of failure reasons; empty list means the doc passes."""
    if not doc_path.exists():
        return [f"hypothesis doc not found: {doc_path}"]
    text = doc_path.read_text(encoding="utf-8")

    failures: list[str] = []
    for section in REQUIRED_SECTIONS:
        # We match on a line-prefix to avoid accidental matches inside
        # code fences or prose.  Markdown allows trailing whitespace;
        # match lenient leading whitespace too.
        if not re.search(rf"(?m)^\s*{re.escape(section)}\s*$", text):
            failures.append(f"missing required section '{section}' in {doc_path}")

    if not (_S3_URI_RE.search(text) or _UUID_RE.search(text)):
        failures.append(
            f"hypothesis doc {doc_path} must reference at least one experiment "
            "artifact (s3:// URI or experiment UUID)"
        )

    return failures


def evaluate_gate(changed: list[str], repo_root: Path) -> tuple[int, list[str]]:
    """Pure-function gate evaluator (used by tests).

    Returns ``(exit_code, messages)`` where ``messages`` is the list of
    diagnostic lines the CLI should print.
    """
    repo_root = repo_root.resolve()
    yaml_changes = _signal_library_changes(changed)
    if not yaml_changes:
        return 0, ["[signal-yaml-gate] no signal_library/ paths in diff — gate skipped."]

    messages: list[str] = [
        f"[signal-yaml-gate] {len(yaml_changes)} signal_library/ file(s) changed:"
    ]
    for p in yaml_changes:
        messages.append(f"  - {p}")

    failures: list[str] = []
    for yaml_path in yaml_changes:
        parsed = _parse_signal_id_and_version(yaml_path)
        if parsed is None:
            failures.append(
                f"signal YAML filename does not match '{{signal_id}}_v{{N}}.yaml': {yaml_path}"
            )
            continue
        signal_id, version = parsed
        doc_path = _hypothesis_doc_path(repo_root, signal_id, version)
        failures.extend(_check_hypothesis_doc(doc_path))

    if failures:
        messages.append("[signal-yaml-gate] FAILED:")
        messages.extend(f"  - {reason}" for reason in failures)
        return 1, messages

    messages.append("[signal-yaml-gate] PASSED: all hypothesis docs present and complete.")
    return 0, messages


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    changed = _read_changed_files(args.changed_files_from)
    code, messages = evaluate_gate(changed, args.repo_root)
    stream = sys.stderr if code != 0 else sys.stdout
    for line in messages:
        print(line, file=stream)
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
