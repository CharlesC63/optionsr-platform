"""Repo-root conftest — pytest plugin that writes ``.parity_status.json``.

Every test marked with ``@pytest.mark.parity(indicator="<name>", source="<path>")``
contributes a row to the status file the parity gate reads. Skipped, failed,
and passed outcomes are all recorded so the gate can fail closed correctly.

The status file is written to ``<repo_root>/.parity_status.json`` after the
test session finishes.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent
STATUS_PATH = REPO_ROOT / ".parity_status.json"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "parity(indicator, source, fixture): record the test outcome into "
        ".parity_status.json so the runtime parity gate can decide whether "
        "the indicator is cleared for live use.",
    )
    # Bucket attached to the session for collection.
    config.stash[_PARITY_KEY] = []


_PARITY_KEY = pytest.StashKey[list[dict[str, Any]]]()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    outcome = yield
    report: pytest.TestReport = outcome.get_result()
    if report.when != "call" and not (report.when == "setup" and report.skipped):
        return

    marker = item.get_closest_marker("parity")
    if marker is None:
        return

    indicator = marker.kwargs.get("indicator")
    if not indicator:
        return

    source_rel = marker.kwargs.get("source")
    fixture_rel = marker.kwargs.get("fixture")

    source_mtime: datetime | None = None
    if source_rel:
        src_path = REPO_ROOT / source_rel
        if src_path.exists():
            source_mtime = datetime.fromtimestamp(src_path.stat().st_mtime, tz=UTC)

    bucket: list[dict[str, Any]] = item.session.config.stash[_PARITY_KEY]
    bucket.append(
        {
            "indicator": indicator,
            "passed": bool(report.passed),
            "skipped": bool(report.skipped),
            "parity_rate": getattr(item, "_parity_rate", None),
            "fixture_path": fixture_rel,
            "test_run_at": datetime.now(UTC).isoformat(),
            "source_file_mtime": source_mtime.isoformat() if source_mtime else None,
            "note": _outcome_note(report),
        }
    )


def _outcome_note(report: pytest.TestReport) -> str:
    if report.skipped:
        # report.longrepr is a tuple (path, lineno, reason) for skips.
        if isinstance(report.longrepr, tuple) and len(report.longrepr) == 3:
            return f"skipped: {report.longrepr[2]}"
        return "skipped"
    if report.failed:
        return "failed"
    return ""


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    bucket: list[dict[str, Any]] = session.config.stash.get(_PARITY_KEY, [])
    if not bucket:
        # No parity tests ran in this session — leave any existing file alone.
        return

    # Merge with existing status (other indicators tested in other sessions).
    existing: dict[str, Any] = {"indicators": []}
    if STATUS_PATH.exists():
        try:
            existing = json.loads(STATUS_PATH.read_text())
        except json.JSONDecodeError:
            existing = {"indicators": []}

    merged: dict[str, dict[str, Any]] = {e["indicator"]: e for e in existing.get("indicators", [])}
    for entry in bucket:
        merged[entry["indicator"]] = entry

    STATUS_PATH.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(UTC).isoformat(),
                "indicators": list(merged.values()),
            },
            indent=2,
            sort_keys=True,
        )
    )
