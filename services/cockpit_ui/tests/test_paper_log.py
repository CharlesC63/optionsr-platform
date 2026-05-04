"""Unit tests for the paper-trade JSONL bus + submission log.

The bus and the log are both append-only JSONL writers. We verify
basic write semantics, that they create their parent directory, and
that concurrent writers do not interleave lines.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from optionsr_service_cockpit_ui.paper_log import (
    JsonlPaperTradeBus,
    PaperSubmissionLog,
)


def test_bus_publish_appends_one_line(tmp_path: Path) -> None:
    bus = JsonlPaperTradeBus(tmp_path / "events.jsonl")
    asyncio.run(bus.publish("paper_trade.submit", {"proposal_id": "p1", "size": 3}))
    lines = bus.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    envelope = json.loads(lines[0])
    assert envelope["topic"] == "paper_trade.submit"
    assert envelope["payload"] == {"proposal_id": "p1", "size": 3}
    assert "ts" in envelope


def test_bus_creates_parent_dir(tmp_path: Path) -> None:
    nested = tmp_path / "deep" / "nest" / "events.jsonl"
    bus = JsonlPaperTradeBus(nested)
    asyncio.run(bus.publish("topic", {"x": 1}))
    assert nested.exists()


def test_bus_concurrent_writes(tmp_path: Path) -> None:
    bus = JsonlPaperTradeBus(tmp_path / "events.jsonl")

    async def go() -> None:
        await asyncio.gather(*[bus.publish("t", {"i": i}) for i in range(20)])

    asyncio.run(go())
    lines = bus.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 20
    # Each line decodes cleanly — confirms no interleaving.
    for ln in lines:
        json.loads(ln)


def test_log_record_appends_jsonl(tmp_path: Path) -> None:
    log = PaperSubmissionLog(tmp_path / "submissions.jsonl")
    asyncio.run(log.record({"proposal_id": "p1", "submitted": True}))
    asyncio.run(log.record({"proposal_id": "p2", "submitted": False}))
    lines = log.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["proposal_id"] == "p1"
    assert json.loads(lines[1])["submitted"] is False


def test_log_creates_parent_dir(tmp_path: Path) -> None:
    nested = tmp_path / "a" / "b" / "log.jsonl"
    log = PaperSubmissionLog(nested)
    asyncio.run(log.record({"x": 1}))
    assert nested.exists()


def test_bus_path_property(tmp_path: Path) -> None:
    bus = JsonlPaperTradeBus(tmp_path / "events.jsonl")
    assert bus.path == tmp_path / "events.jsonl"
    log = PaperSubmissionLog(tmp_path / "submissions.jsonl")
    assert log.path == tmp_path / "submissions.jsonl"
