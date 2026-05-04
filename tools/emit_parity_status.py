"""Emit a baseline `.parity_status.json` listing every required indicator as skipped.

Used by CI when no parity-marked test ran (e.g. an upstream coverage gate
aborted before the parity tests had a chance to execute their conftest hook).
The conftest at the repo root takes precedence whenever it runs, so this
script only fills the gap when it didn't.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from optionsr_safety.parity_gate import REQUIRED_INDICATORS

REPO_ROOT = Path(__file__).resolve().parent.parent
STATUS_PATH = REPO_ROOT / ".parity_status.json"


def main() -> None:
    now = datetime.now(UTC).isoformat()
    payload = {
        "generated_at": now,
        "indicators": [
            {
                "indicator": ind,
                "passed": False,
                "skipped": True,
                "parity_rate": None,
                "fixture_path": None,
                "test_run_at": now,
                "source_file_mtime": None,
                "note": "skipped: TOS export fixture not present in CI",
            }
            for ind in REQUIRED_INDICATORS
        ],
    }
    STATUS_PATH.write_text(json.dumps(payload, indent=2, sort_keys=True))
    print(f"wrote baseline parity status to {STATUS_PATH}")


if __name__ == "__main__":
    main()
