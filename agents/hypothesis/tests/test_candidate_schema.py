"""Validate emitted batches + research requests against their JSON schemas.

These tests ensure ``CandidateBatch.to_wire()`` and the agent's research
request payloads round-trip cleanly through :class:`SchemaLoader` —
catching contract drift the moment it happens.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from optionsr_agent.schema_loader import SchemaLoader
from optionsr_hypothesis.candidates import (
    Candidate,
    CandidateBatch,
    LegHint,
    RegimeSnapshot,
    fmt_decimal,
)

UTC = datetime.UTC


@pytest.fixture(scope="module")
def schema_loader() -> SchemaLoader:
    return SchemaLoader()


def _make_candidate(*, sleeve: str = "A", rank: int = 1, ev: float = 0.10) -> Candidate:
    return Candidate(
        signal_id=f"{sleeve.lower()}-001",
        sleeve_id=sleeve,
        underlying="SPY",
        strategy_type="debit_spread",
        expected_ev_per_dollar=fmt_decimal(ev),
        p_win_base="0.6000",
        ensemble_score="12.0000",
        rank=rank,
        target_dte=45,
        delta_per_contract="0.3000",
        vega_per_contract="0.0500",
        bid_ask_spread_pct="0.0500",
        debit_per_contract="1.2500",
        contract_multiplier=100,
        signal_legs_hint=[
            LegHint(strike_hint="ATM", right="C", action="buy", ratio=1),
            LegHint(strike_hint="ATM+5", right="C", action="sell", ratio=1),
        ],
        kelly_fraction="0.2000",
        expected_mid="1.2500",
        n_live_trades=10,
    )


def _build_batch(candidates: list[Candidate]) -> CandidateBatch:
    return CandidateBatch(
        trace_id=uuid.uuid4(),
        schema_version=2,
        emitted_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        scan_date=datetime.date(2026, 5, 1),
        scan_run_id=uuid.uuid4(),
        regime_snapshot=RegimeSnapshot(
            vol_level="normal",
            term_structure="flat",
            trajectory="stable",
            trend="neutral",
            state_hmm=1,
            confidence=0.6,
        ),
        candidates=candidates,
    )


# ---------------------------------------------------------------------------
# Wire payload — schema validation
# ---------------------------------------------------------------------------


def test_minimal_v2_batch_validates_against_schema(schema_loader):
    """v2 wire payload (schema_version=2) validates against the registered v1 validator.

    SchemaLoader keys schemas by filename version. ``candidate_signal_batch.v1.json``
    contains an ``enum: [1, 2]`` for ``schema_version`` so a payload claiming
    v2 still validates against the registered v1 validator.
    """
    batch = _build_batch([_make_candidate()])
    wire = batch.to_wire()
    assert wire["schema_version"] == 2
    schema_loader.validate("candidate_signal_batch", wire, schema_version=1)


def test_full_v2_batch_with_multi_candidate_validates(schema_loader):
    cands = [
        _make_candidate(sleeve="A", rank=1, ev=0.15),
        _make_candidate(sleeve="MR", rank=2, ev=0.10),
    ]
    batch = _build_batch(cands)
    wire = batch.to_wire()
    schema_loader.validate("candidate_signal_batch", wire, schema_version=1)


def test_v1_batch_also_validates(schema_loader):
    """schema_version=1 is still listed in the enum — ensure backwards compat."""
    batch = _build_batch([_make_candidate()])
    wire = batch.to_wire()
    wire["schema_version"] = 1
    schema_loader.validate("candidate_signal_batch", wire, schema_version=1)


def test_to_wire_strips_internal_trade_id():
    cand = _make_candidate()
    wire = cand.to_wire()
    assert "trade_id" not in wire
    assert "kelly_fraction" not in wire
    assert "expected_mid" not in wire
    assert "n_live_trades" not in wire


def test_to_wire_strips_none_optional_fields():
    minimal = Candidate(
        signal_id="sig-1",
        sleeve_id="A",
        underlying="SPY",
        strategy_type="long_call",
        expected_ev_per_dollar="0.1000",
        p_win_base="0.6000",
        ensemble_score="12.0000",
        rank=1,
    )
    wire = minimal.to_wire()
    assert "delta_per_contract" not in wire
    assert "expiry_date" not in wire
    assert "p_win_haircut" not in wire


def test_emitted_at_is_iso_utc(schema_loader):
    batch = _build_batch([_make_candidate()])
    wire = batch.to_wire()
    assert wire["emitted_at"].endswith("+00:00")
    schema_loader.validate("candidate_signal_batch", wire, schema_version=1)


def test_naive_emitted_at_is_coerced_to_utc():
    naive = datetime.datetime(2026, 5, 1, 14, 30)
    batch = CandidateBatch(
        trace_id=uuid.uuid4(),
        schema_version=2,
        emitted_at=naive,
        scan_date=datetime.date(2026, 5, 1),
        scan_run_id=uuid.uuid4(),
        regime_snapshot=RegimeSnapshot(
            vol_level="normal",
            term_structure="flat",
            trajectory="stable",
            trend="neutral",
            state_hmm=1,
            confidence=0.6,
        ),
        candidates=[_make_candidate()],
    )
    wire = batch.to_wire()
    assert wire["emitted_at"].endswith("+00:00")


def test_total_candidates_reported_correctly():
    batch = _build_batch([_make_candidate(rank=1), _make_candidate(rank=2, sleeve="MR")])
    wire = batch.to_wire()
    assert wire["total_candidates"] == 2


def test_rank_is_one_based_in_wire():
    cand = _make_candidate(rank=1)
    wire = cand.to_wire()
    assert wire["rank"] == 1


def test_decimal_fields_use_correct_pattern():
    cand = _make_candidate()
    wire = cand.to_wire()
    # 4-digit precision used by fmt_decimal default.
    assert "." in wire["expected_ev_per_dollar"]
    assert wire["p_win_base"].startswith("0.")


def test_candidate_legs_hint_serialized_as_dicts():
    cand = _make_candidate()
    wire = cand.to_wire()
    assert isinstance(wire["signal_legs_hint"], list)
    leg = wire["signal_legs_hint"][0]
    assert leg == {"right": "C", "action": "buy", "strike_hint": "ATM", "ratio": 1}


# ---------------------------------------------------------------------------
# Sleeve research request schema
# ---------------------------------------------------------------------------


def test_sleeve_research_request_schema_loaded(schema_loader):
    """The new v1 schema must be registered."""
    keys = schema_loader.known_schemas()
    assert ("sleeve_research_request", 1) in keys


def test_sleeve_research_request_minimal_payload(schema_loader):
    payload = {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "request_id": str(uuid.uuid4()),
        "emitted_at": "2026-05-01T14:30:00+00:00",
        "sleeve_id": "A",
        "underlying": "SPY",
        "scanner_finding_type": "unusual_ensemble_score",
        "summary": "ensemble blew through the historical 95th percentile",
        "evidence": {"score": 19.5},
    }
    schema_loader.validate("sleeve_research_request", payload, schema_version=1)


def test_sleeve_research_request_rejects_unknown_sleeve(schema_loader):
    from optionsr_agent.schema_loader import ContractValidationError

    payload = {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "request_id": str(uuid.uuid4()),
        "emitted_at": "2026-05-01T14:30:00+00:00",
        "sleeve_id": "ZZZ",  # not in enum
        "underlying": "SPY",
        "scanner_finding_type": "unusual_ensemble_score",
        "summary": "x",
        "evidence": {},
    }
    with pytest.raises(ContractValidationError):
        schema_loader.validate("sleeve_research_request", payload, schema_version=1)


def test_sleeve_research_request_rejects_unknown_finding_type(schema_loader):
    from optionsr_agent.schema_loader import ContractValidationError

    payload = {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "request_id": str(uuid.uuid4()),
        "emitted_at": "2026-05-01T14:30:00+00:00",
        "sleeve_id": "A",
        "underlying": "SPY",
        "scanner_finding_type": "absolute_garbage",
        "summary": "x",
        "evidence": {},
    }
    with pytest.raises(ContractValidationError):
        schema_loader.validate("sleeve_research_request", payload, schema_version=1)


def test_candidate_schema_rejects_extra_field_on_wire(schema_loader):
    from optionsr_agent.schema_loader import ContractValidationError

    batch = _build_batch([_make_candidate()])
    wire = batch.to_wire()
    wire["candidates"][0]["mystery_field"] = "boom"
    with pytest.raises(ContractValidationError):
        schema_loader.validate("candidate_signal_batch", wire, schema_version=1)
