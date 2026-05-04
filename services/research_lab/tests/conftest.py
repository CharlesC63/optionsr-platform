"""Shared fixtures for research_lab tests.

Each test wires the FastAPI app to a temporary :class:`ProposalStore`
and a temporary :class:`JsonlEventPublisher` so on-disk state never
bleeds between cases. The lifespan hook honours pre-set ``app.state``
attributes (see ``main.lifespan``), so injection is a one-line
override.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

# Allow ``import conftest`` from sibling test files without
# package-relative imports (which break with pytest's ``--import-mode=importlib``).
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest
from fastapi.testclient import TestClient
from optionsr_service_research_lab.events import JsonlEventPublisher
from optionsr_service_research_lab.main import app
from optionsr_service_research_lab.storage import ProposalStore


@pytest.fixture
def store(tmp_path: Path) -> ProposalStore:
    return ProposalStore(tmp_path / "proposals.jsonl")


@pytest.fixture
def publisher(tmp_path: Path) -> JsonlEventPublisher:
    return JsonlEventPublisher(tmp_path / "events.jsonl")


@pytest.fixture
def client(store: ProposalStore, publisher: JsonlEventPublisher) -> Iterator[TestClient]:
    app.state.store = store
    app.state.publisher = publisher
    with TestClient(app) as tc:
        yield tc
    if hasattr(app.state, "store"):
        del app.state.store
    if hasattr(app.state, "publisher"):
        del app.state.publisher


def sample_payload(**overrides: object) -> dict[str, object]:
    """Return a valid ``POST /proposals`` body."""
    base: dict[str, object] = {
        "sleeve_id": "A",
        "ticker": "spy",
        "structure": "call_spread",
        "legs": [
            {
                "side": "buy",
                "right": "call",
                "strike": 600.0,
                "expiry": "2026-06-19",
                "qty": 1,
            },
            {
                "side": "sell",
                "right": "call",
                "strike": 610.0,
                "expiry": "2026-06-19",
                "qty": 1,
            },
        ],
        "thesis": "M07 walls show pinned at 600; debit spread for tide reversal.",
        "expected_edge_bps": 18.0,
        "expected_holding_period_days": 14,
        "hypothesis_id": "hyp-001",
        "provenance": {"scanner_id": "scan-007", "panel_refs": ["M03", "M07", "M13"]},
    }
    base.update(overrides)
    return base
