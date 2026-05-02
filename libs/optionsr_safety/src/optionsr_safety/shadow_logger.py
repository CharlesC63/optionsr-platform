"""Shadow logger.

Locked rule 16: every system recommendation also writes a "what would have
happened" log alongside actual trades. Provides paper-equivalent comparison
record without paper-trading time.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ShadowRecord:
    """One shadow record. Immutable once written."""

    ts: str
    sleeve: str
    symbol: str
    structure: str
    proposed_size_usd: float
    actual_size_usd: float
    decision: str  # "executed", "skipped_user", "blocked_caps", "blocked_ev", ...
    metadata: dict[str, Any] = field(default_factory=dict)


class ShadowLogger:
    """Append-only JSONL shadow log.

    Phase 0 implementation writes to a local JSONL file. Phase 1 will
    additionally stream to Postgres for queryability.
    """

    def __init__(self, log_path: Path | str) -> None:
        self._log_path = Path(log_path)
        self._log_path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        sleeve: str,
        symbol: str,
        structure: str,
        proposed_size_usd: float,
        actual_size_usd: float,
        decision: str,
        metadata: dict[str, Any] | None = None,
    ) -> ShadowRecord:
        """Append a shadow record. Returns the written record."""
        record = ShadowRecord(
            ts=datetime.now(UTC).isoformat(),
            sleeve=sleeve,
            symbol=symbol,
            structure=structure,
            proposed_size_usd=proposed_size_usd,
            actual_size_usd=actual_size_usd,
            decision=decision,
            metadata=metadata or {},
        )
        with self._log_path.open("a") as f:
            f.write(json.dumps(asdict(record)) + "\n")
        return record

    def read_all(self) -> list[ShadowRecord]:
        """Read every record back. For tests and small audit reads."""
        if not self._log_path.exists():
            return []
        records: list[ShadowRecord] = []
        with self._log_path.open() as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                records.append(ShadowRecord(**d))
        return records
