"""Paper-submission JSONL log + bus publisher.

When a quant clicks *Submit (Paper)* on the ticket result page after
the Risk Agent approves, the Cockpit:

1. Persists the submission to ``data/cockpit/paper_submissions.jsonl``
   so we have a durable audit trail independent of any bus.
2. Publishes a ``paper_trade.submit`` event via the injected
   :class:`PaperTradeBus` (default: JSONL sink) so the orchestrator's
   future paper-trade window (M22) can pick it up.

The orchestrator's real bus is Postgres-outbox + Redis fan-out; that
pipeline is frozen for this PR. We deliberately keep the publish
interface minimal so a Redis-backed adapter can be slotted in later
without churning route code.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
from pathlib import Path
from typing import Any, Protocol


class PaperTradeBus(Protocol):
    """Minimal publish interface — fire-and-forget."""

    async def publish(
        self, topic: str, payload: dict[str, Any]
    ) -> None:  # pragma: no cover - protocol
        ...


class JsonlPaperTradeBus:
    """Append-only JSONL bus used in the Phase 6.5 MVP."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._path.touch()

    @property
    def path(self) -> Path:
        return self._path

    async def publish(self, topic: str, payload: dict[str, Any]) -> None:
        envelope = {
            "topic": topic,
            "ts": _dt.datetime.now(_dt.UTC).isoformat(),
            "payload": payload,
        }
        line = json.dumps(envelope, default=str) + "\n"
        async with self._lock:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line)


class PaperSubmissionLog:
    """Durable record of every ticket submission (approved or otherwise)."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._path.touch()

    @property
    def path(self) -> Path:
        return self._path

    async def record(self, entry: dict[str, Any]) -> None:
        line = json.dumps(entry, default=str) + "\n"
        async with self._lock:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line)
