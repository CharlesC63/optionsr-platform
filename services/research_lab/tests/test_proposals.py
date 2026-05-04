"""End-to-end and unit tests for the M16 proposal surface."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from optionsr_service_research_lab.events import JsonlEventPublisher
from optionsr_service_research_lab.models import (
    SanityReport,
    TradeProposal,
    TradeProposalCreate,
    TradeProposalRecord,
)
from optionsr_service_research_lab.sanity_check import (
    SanityConfig,
    run_sanity_check,
)
from optionsr_service_research_lab.storage import ProposalStore
from pydantic import ValidationError

from conftest import sample_payload

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


def test_proposal_validates_and_uppercases_ticker() -> None:
    proposal = TradeProposal(**TradeProposalCreate(**sample_payload()).model_dump())
    assert proposal.ticker == "SPY"
    assert proposal.id  # uuid populated
    assert proposal.created_at is not None


def test_create_payload_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        TradeProposalCreate(**sample_payload(unexpected="boom"))


def test_leg_rejects_zero_strike() -> None:
    payload = sample_payload()
    payload["legs"] = [
        {
            "side": "buy",
            "right": "call",
            "strike": 0.0,
            "expiry": "2026-06-19",
            "qty": 1,
        }
    ]
    with pytest.raises(ValidationError):
        TradeProposalCreate(**payload)


# ---------------------------------------------------------------------------
# Sanity check
# ---------------------------------------------------------------------------


def test_sanity_check_returns_stub_with_metrics() -> None:
    proposal = TradeProposal(**TradeProposalCreate(**sample_payload()).model_dump())
    report = run_sanity_check(proposal)
    assert isinstance(report, SanityReport)
    assert report.is_stub is True
    assert report.horizon_days > 0
    assert -1.0 <= report.max_drawdown_pct <= 1.0


def test_sanity_check_is_deterministic_per_id() -> None:
    proposal = TradeProposal(**TradeProposalCreate(**sample_payload()).model_dump())
    a = run_sanity_check(proposal)
    b = run_sanity_check(proposal)
    assert a.edge_bps == b.edge_bps
    assert a.sharpe == b.sharpe
    assert a.max_drawdown_pct == b.max_drawdown_pct


def test_sanity_check_short_horizon_floors_at_five() -> None:
    payload = sample_payload(expected_holding_period_days=2)
    proposal = TradeProposal(**TradeProposalCreate(**payload).model_dump())
    report = run_sanity_check(proposal, SanityConfig(horizon_days=10))
    assert report.horizon_days == 5  # floored


def test_sanity_check_zero_vol_returns_zero_sharpe() -> None:
    proposal = TradeProposal(**TradeProposalCreate(**sample_payload()).model_dump())
    report = run_sanity_check(proposal, SanityConfig(horizon_days=5, daily_vol_bps=0.0))
    # With no noise, daily diffs equal pure drift => zero std => zero sharpe.
    assert report.sharpe == 0.0


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_store_round_trip(tmp_path: Path) -> None:
    store = ProposalStore(tmp_path / "p.jsonl")
    proposal = TradeProposal(**TradeProposalCreate(**sample_payload()).model_dump())
    sanity = run_sanity_check(proposal)
    await store.append(proposal, sanity)

    listed = await store.list_all()
    assert len(listed) == 1
    assert listed[0].proposal.id == proposal.id

    fetched = await store.get(proposal.id)
    assert fetched is not None
    assert fetched.proposal.id == proposal.id

    miss = await store.get("does-not-exist")
    assert miss is None


@pytest.mark.asyncio
async def test_store_skips_blank_and_invalid_lines(tmp_path: Path) -> None:
    path = tmp_path / "p.jsonl"
    store = ProposalStore(path)
    proposal = TradeProposal(**TradeProposalCreate(**sample_payload()).model_dump())
    sanity = run_sanity_check(proposal)
    await store.append(proposal, sanity)

    # Append junk lines after the legitimate record.
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n")
        fh.write(json.dumps([1, 2, 3]) + "\n")  # not a dict
    listed = await store.list_all()
    assert len(listed) == 1


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_jsonl_publisher_appends(tmp_path: Path) -> None:
    pub = JsonlEventPublisher(tmp_path / "ev.jsonl")
    await pub.publish("research.proposal_created", {"a": 1})
    await pub.publish("research.proposal_created", {"a": 2})
    lines = pub.path.read_text().splitlines()
    assert len(lines) == 2
    parsed = [json.loads(line) for line in lines]
    assert parsed[0]["topic"] == "research.proposal_created"
    assert parsed[0]["payload"] == {"a": 1}


# ---------------------------------------------------------------------------
# HTTP — service surface
# ---------------------------------------------------------------------------


def test_health_and_version(client: TestClient) -> None:
    h = client.get("/health").json()
    assert h["service"] == "research_lab"
    assert h["status"] == "ok"
    v = client.get("/version").json()
    assert v["service"] == "research_lab"


def test_post_proposal_persists_and_publishes(
    client: TestClient,
    store: ProposalStore,
    publisher: JsonlEventPublisher,
) -> None:
    resp = client.post("/proposals", json=sample_payload())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["proposal"]["ticker"] == "SPY"
    assert body["sanity"]["is_stub"] is True
    pid = body["proposal"]["id"]

    # Persisted.
    listed = client.get("/proposals").json()
    assert listed["count"] == 1
    assert listed["items"][0]["proposal"]["id"] == pid

    # Get one.
    got = client.get(f"/proposals/{pid}").json()
    assert got["proposal"]["id"] == pid

    # Event emitted.
    lines = publisher.path.read_text().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["topic"] == "research.proposal_created"
    assert payload["payload"]["proposal_id"] == pid


def test_get_unknown_proposal_404(client: TestClient) -> None:
    resp = client.get("/proposals/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404


def test_post_proposal_rejects_bad_legs(client: TestClient) -> None:
    payload = sample_payload(legs=[])
    resp = client.post("/proposals", json=payload)
    assert resp.status_code == 422


def test_record_serialises_round_trip() -> None:
    proposal = TradeProposal(**TradeProposalCreate(**sample_payload()).model_dump())
    sanity = run_sanity_check(proposal)
    record = TradeProposalRecord(proposal=proposal, sanity=sanity)
    raw = record.model_dump_json()
    again = TradeProposalRecord.model_validate_json(raw)
    assert again.proposal.id == proposal.id
    assert again.sanity.horizon_days == sanity.horizon_days
