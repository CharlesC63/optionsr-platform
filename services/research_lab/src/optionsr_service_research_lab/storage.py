"""Append-only JSONL storage for trade proposals.

We deliberately avoid a Postgres dependency in this PR (Phase 6.5 keeps
CI simple). The :class:`ProposalStore` is a thin wrapper around an
append-only JSONL file at ``data/research_lab/proposals.jsonl``.

Design properties:

- Concurrent appends are guarded by an ``asyncio.Lock`` per store
  instance. The Lab is a single-process FastAPI app so this is enough.
- Reads stream the entire file once per call. The Lab is a low-volume
  surface (operator authors a handful of proposals per day) so an index
  is not justified yet.
- Storage is *additive*: there is no delete/update API. A retracted
  proposal is handled at the cockpit layer (out of scope here).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from .models import SanityReport, TradeProposal, TradeProposalRecord


def _serialise(record: TradeProposalRecord) -> str:
    return record.model_dump_json()


def _deserialise(line: str) -> TradeProposalRecord | None:
    line = line.strip()
    if not line:
        return None
    raw: Any = json.loads(line)
    if not isinstance(raw, dict):
        return None
    return TradeProposalRecord.model_validate(raw)


class ProposalStore:
    """Append-only JSONL store for :class:`TradeProposalRecord`."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._path.touch()

    @property
    def path(self) -> Path:
        return self._path

    async def append(self, proposal: TradeProposal, sanity: SanityReport) -> TradeProposalRecord:
        """Persist a proposal+sanity record and return the stored object."""
        record = TradeProposalRecord(proposal=proposal, sanity=sanity)
        line = _serialise(record) + "\n"
        async with self._lock:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        return record

    async def list_all(self) -> list[TradeProposalRecord]:
        """Return every persisted record, oldest first."""
        async with self._lock:
            text = self._path.read_text(encoding="utf-8")
        out: list[TradeProposalRecord] = []
        for line in text.splitlines():
            rec = _deserialise(line)
            if rec is not None:
                out.append(rec)
        return out

    async def get(self, proposal_id: str) -> TradeProposalRecord | None:
        """Look up a single record by proposal id (linear scan)."""
        records = await self.list_all()
        for rec in records:
            if rec.proposal.id == proposal_id:
                return rec
        return None
