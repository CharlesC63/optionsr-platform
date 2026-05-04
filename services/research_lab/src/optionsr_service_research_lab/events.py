"""Event publishing for the Research Lab.

Master plan §11 calls for proposals to land on the orchestrator event
bus as ``research.proposal_created``. The real orchestrator publishes
through a Postgres outbox + Redis fan-out (see
``agents/orchestrator/src/orchestrator/agent.py``); plumbing that here
would force a Postgres dependency on this PR and break the "keep CI
simple" constraint in the master plan.

The compromise: a small :class:`EventPublisher` interface with a
default :class:`JsonlEventPublisher` that appends to a JSONL sink. The
real orchestrator can swap it for a Redis-backed publisher in a later
patch without changing call sites.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
from pathlib import Path
from typing import Any, Protocol


class EventPublisher(Protocol):
    """Minimal publish interface — fire-and-forget."""

    async def publish(
        self, topic: str, payload: dict[str, Any]
    ) -> None:  # pragma: no cover - protocol
        ...


class JsonlEventPublisher:
    """Append events to a JSONL file under ``data/research_lab/events.jsonl``.

    Each line is a JSON object ``{topic, ts, payload}``. This is the
    "outbox of last resort" — durable enough for the cockpit-driven
    paper-trade loop while the real Redis bus is wired in M20.
    """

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
