"""End-to-end-ish tests for :class:`HypothesisAgent`.

We don't bring up Postgres or Redis. Mocks are wired through the
``hypothesis_agent`` fixture so we can drive a complete tick:

  apply_regime_update → run_scan_once → publish + persist

without any I/O.
"""

from __future__ import annotations

import datetime
import json
import uuid

import pytest
from optionsr_hypothesis.candidates import CandidateBatch, RegimeSnapshot
from optionsr_hypothesis.policies import HypothesisSettings
from optionsr_hypothesis.sleeves.base import (
    SleeveResearchRequest,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Regime application
# ---------------------------------------------------------------------------


def test_apply_regime_update_caches_payload(hypothesis_agent, bull_regime_payload):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    assert hypothesis_agent.regime["trend"] == "bull"


def test_apply_regime_context_promotes_known_fields(hypothesis_agent):
    hypothesis_agent.apply_regime_update({"trend": "neutral", "vol_level": "normal"})
    hypothesis_agent.apply_regime_context(
        {
            "trend": "bull",
            "vol_level": "normal",
            "trajectory": "expanding",
        }
    )
    assert hypothesis_agent.regime["trend"] == "bull"
    assert hypothesis_agent.regime["trajectory"] == "expanding"


def test_apply_regime_context_pauses_sleeves_with_zero_alloc(hypothesis_agent):
    hypothesis_agent.apply_regime_update({"trend": "neutral", "vol_level": "normal"})
    hypothesis_agent.apply_regime_context(
        {
            "allocation_overrides": {"A": 0.0, "MR": 0.20},
        }
    )
    assert not hypothesis_agent.dispatcher.is_sleeve_enabled("A")
    assert hypothesis_agent.dispatcher.is_sleeve_enabled("MR")


def test_apply_regime_context_crisis_halts_zerodte_sleeve(hypothesis_agent):
    """Wave-4 F-J-01: Lock-12 0DTE crisis halt must reach the dispatcher.

    Quant-I (Regime) emits ``allocation_overrides = {"0DTE": 0.0, ...}``
    on crisis. The Hypothesis dispatcher must register the same sleeve id
    so this halt is not silently dropped.
    """
    # Pre-condition: 0DTE sleeve is registered under its canonical id.
    assert hypothesis_agent.dispatcher.is_sleeve_enabled("0DTE")
    hypothesis_agent.apply_regime_context(
        {
            "regime_label": "crisis",
            "allocation_overrides": {
                "*": 0.50,
                "0DTE": 0.0,
                "A": 0.50,
                "A2": 0.50,
                "I39": 0.50,
            },
        }
    )
    assert not hypothesis_agent.dispatcher.is_sleeve_enabled("0DTE"), (
        "0DTE crisis halt did not reach the dispatcher \u2014 sleeve id mismatch"
    )


def test_apply_signal_research_finding_records_tier(hypothesis_agent):
    # Wave-4 F-J-02: schema fields are ``strategy_id`` and ``confidence_tier``.
    hypothesis_agent.apply_signal_research_finding(
        {
            "strategy_id": "sig-007",
            "confidence_tier": "TIER_1",
            "sleeve_id": "A",
        }
    )
    assert hypothesis_agent.signal_research_findings["sig-007"] == "TIER_1"


def test_apply_signal_research_finding_ignores_missing_fields(hypothesis_agent):
    hypothesis_agent.apply_signal_research_finding({"strategy_id": ""})
    hypothesis_agent.apply_signal_research_finding({"confidence_tier": "TIER_4"})
    assert hypothesis_agent.signal_research_findings == {}


def test_apply_signal_research_finding_tier4_pauses_sleeve(hypothesis_agent):
    """Wave-4 F-J-02: TIER_4 finding must pause the owning sleeve."""
    sleeve_id = "A"
    # Pre-condition: sleeve is active by default.
    assert hypothesis_agent.dispatcher.is_sleeve_enabled(sleeve_id)
    hypothesis_agent.apply_signal_research_finding(
        {
            "strategy_id": "strat-decay-1",
            "confidence_tier": "TIER_4",
            "sleeve_id": sleeve_id,
        }
    )
    # The dispatcher should now report the sleeve as paused/disabled.
    assert not hypothesis_agent.dispatcher.is_sleeve_enabled(sleeve_id)


def test_apply_allocation_update_refreshes_aum(hypothesis_agent):
    hypothesis_agent.apply_allocation_update(
        {
            "total_capital": 250_000.0,
            "allocations": [{"sleeve_id": "A", "status": "paused"}],
        }
    )
    assert hypothesis_agent.aum == 250_000.0
    assert not hypothesis_agent.dispatcher.is_sleeve_enabled("A")


# ---------------------------------------------------------------------------
# build_market_state / regime_required gating
# ---------------------------------------------------------------------------


def test_build_market_state_returns_none_without_regime(hypothesis_agent):
    assert hypothesis_agent.regime is None
    assert hypothesis_agent.build_market_state(datetime.datetime.now(UTC)) is None


def test_build_market_state_returns_state_with_regime(hypothesis_agent, bull_regime_payload):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    state = hypothesis_agent.build_market_state(datetime.datetime.now(UTC))
    assert state is not None
    assert state.regime.trend == "bull"


def test_build_market_state_uses_overridden_universe(hypothesis_agent, bull_regime_payload):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    hypothesis_agent.set_universe(("SPY", "QQQ"))
    state = hypothesis_agent.build_market_state(datetime.datetime.now(UTC))
    assert state is not None
    assert state.universe == ("SPY", "QQQ")


def test_regime_required_false_allows_scan_without_regime(agent_config, mock_pool):
    settings = HypothesisSettings(
        regime_required=False, scan_interval_s=0.05, outbox_publish_required=False
    )
    from optionsr_hypothesis.agent import HypothesisAgent

    agent = HypothesisAgent(config=agent_config, hypothesis_settings=settings, pg_pool=mock_pool)
    state = agent.build_market_state(datetime.datetime.now(UTC))
    assert state is not None  # falls through to defaults


# ---------------------------------------------------------------------------
# regime_snapshot
# ---------------------------------------------------------------------------


def test_regime_snapshot_uses_defaults_when_regime_missing(hypothesis_agent):
    snap = hypothesis_agent.regime_snapshot()
    assert isinstance(snap, RegimeSnapshot)
    assert snap.vol_level == "normal"
    assert snap.trend == "neutral"


def test_regime_snapshot_reflects_applied_regime(hypothesis_agent, bull_regime_payload):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    snap = hypothesis_agent.regime_snapshot()
    assert snap.trend == "bull"
    assert snap.vol_level == "normal"


# ---------------------------------------------------------------------------
# compose_batch
# ---------------------------------------------------------------------------


def test_compose_batch_renders_v2_envelope(hypothesis_agent, passing_candidate):
    trace_id = uuid.uuid4()
    scan_id = uuid.uuid4()
    batch = hypothesis_agent.compose_batch(
        candidates=[passing_candidate],
        scan_run_id=scan_id,
        trace_id=trace_id,
    )
    assert batch.schema_version == 2
    assert batch.scan_run_id == scan_id
    assert batch.trace_id == trace_id
    assert batch.total_candidates == 1


# ---------------------------------------------------------------------------
# run_scan_once — full happy path with a tiny synthetic dispatcher
# ---------------------------------------------------------------------------


class _CannedDispatcher:
    """Test double: returns a fixed candidate list + research request list."""

    def __init__(self, candidates, requests=()):
        self._candidates = candidates
        self._requests = list(requests)
        self._sleeve_status: dict[str, str] = {}

    def dispatch(self, _state):
        return list(self._candidates), list(self._requests)

    def applicable(self, _state):
        return []

    def set_sleeve_status(self, sleeve_id, status):
        self._sleeve_status[sleeve_id] = status

    def is_sleeve_enabled(self, sleeve_id):
        return self._sleeve_status.get(sleeve_id, "active") == "active"


@pytest.mark.asyncio
async def test_run_scan_once_returns_none_when_no_regime(hypothesis_agent):
    out = await hypothesis_agent.run_scan_once()
    assert out is None


@pytest.mark.asyncio
async def test_run_scan_once_returns_none_when_no_candidates(hypothesis_agent, bull_regime_payload):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    hypothesis_agent.dispatcher = _CannedDispatcher(candidates=[])
    out = await hypothesis_agent.run_scan_once()
    assert out is None


@pytest.mark.asyncio
async def test_run_scan_once_publishes_and_persists(
    hypothesis_agent, bull_regime_payload, passing_candidate, mock_pool, mock_outbox
):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    hypothesis_agent.dispatcher = _CannedDispatcher(candidates=[passing_candidate])

    batch = await hypothesis_agent.run_scan_once()

    assert isinstance(batch, CandidateBatch)
    assert len(batch.candidates) == 1

    # Persisted exactly once via the candidate insert path.
    conn = await mock_pool.acquire().__aenter__()
    assert conn.fetchrow.await_count >= 1

    # Outbox publish called with v2 schema.
    mock_outbox.publish.assert_awaited_once()
    call = mock_outbox.publish.call_args
    assert call.kwargs["agent_to"] == "risk"
    assert call.kwargs["message_type"] == "candidate_signal_batch"
    # Wave-4 F-J-03 fix: SchemaLoader now also registers the validator
    # under each version listed in the schema body's enum, so we publish
    # with ``schema_version=2`` to match the on-the-wire payload version.
    assert call.kwargs["schema_version"] == 2
    payload = call.kwargs["payload"]
    assert payload["schema_version"] == 2
    assert "trade_id" not in payload["candidates"][0]


@pytest.mark.asyncio
async def test_run_scan_once_truncates_to_global_cap(
    hypothesis_agent, bull_regime_payload, candidate_factory, mock_outbox
):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    hypothesis_agent.hypothesis_settings = HypothesisSettings(
        candidate_batch_size_max=3,
        regime_required=True,
        outbox_publish_required=False,
    )
    cands = [
        candidate_factory(
            rank=i + 1, signal_id=f"s-{i}", expected_ev_per_dollar="0.10", p_win_base="0.60"
        )
        for i in range(8)
    ]
    hypothesis_agent.dispatcher = _CannedDispatcher(candidates=cands)
    batch = await hypothesis_agent.run_scan_once()
    assert batch is not None
    assert len(batch.candidates) == 3


@pytest.mark.asyncio
async def test_run_scan_once_publishes_research_requests_when_enabled(
    hypothesis_agent, bull_regime_payload, passing_candidate, mock_outbox
):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    hypothesis_agent.hypothesis_settings = HypothesisSettings(
        emit_research_requests=True,
        regime_required=True,
        outbox_publish_required=False,
    )
    req = SleeveResearchRequest(
        sleeve_id="A",
        underlying="SPY",
        scanner_finding_type="unusual_ensemble_score",
        summary="huge ensemble",
        evidence={"score": 18.5},
        priority="high",
    )
    hypothesis_agent.dispatcher = _CannedDispatcher(
        candidates=[passing_candidate],
        requests=[req],
    )
    await hypothesis_agent.run_scan_once()
    assert mock_outbox.publish.await_count >= 2  # batch + research request
    # Research request was published with the right type.
    request_calls = [
        c
        for c in mock_outbox.publish.call_args_list
        if c.kwargs["message_type"] == "sleeve_research_request"
    ]
    assert len(request_calls) == 1
    payload = request_calls[0].kwargs["payload"]
    assert payload["scanner_finding_type"] == "unusual_ensemble_score"
    assert payload["sleeve_id"] == "A"
    assert payload["priority"] == "high"


@pytest.mark.asyncio
async def test_run_scan_once_skips_research_when_emit_disabled(
    hypothesis_agent, bull_regime_payload, passing_candidate, mock_outbox
):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    # default settings has emit_research_requests=False
    req = SleeveResearchRequest(
        sleeve_id="A",
        underlying="SPY",
        scanner_finding_type="unusual_ensemble_score",
        summary="huge ensemble",
        evidence={},
    )
    hypothesis_agent.dispatcher = _CannedDispatcher(
        candidates=[passing_candidate],
        requests=[req],
    )
    await hypothesis_agent.run_scan_once()
    types = [c.kwargs["message_type"] for c in mock_outbox.publish.call_args_list]
    assert "sleeve_research_request" not in types


@pytest.mark.asyncio
async def test_run_scan_once_pushes_redis_cache(
    hypothesis_agent, bull_regime_payload, passing_candidate, mock_redis_client
):
    hypothesis_agent.apply_regime_update(bull_regime_payload)
    hypothesis_agent.dispatcher = _CannedDispatcher(candidates=[passing_candidate])
    await hypothesis_agent.run_scan_once()
    mock_redis_client.set_with_ttl.assert_awaited()
    key = mock_redis_client.set_with_ttl.call_args.args[0]
    assert key.startswith("signals:candidates:")


# ---------------------------------------------------------------------------
# Inbound JSON handler robustness
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_regime_decodes_json(hypothesis_agent):
    payload = {"trend": "bull", "vol_level": "normal"}
    await hypothesis_agent._on_regime("events.regime", json.dumps(payload))
    assert hypothesis_agent.regime["trend"] == "bull"


@pytest.mark.asyncio
async def test_on_regime_swallows_invalid_json(hypothesis_agent):
    # Should not raise.
    await hypothesis_agent._on_regime("events.regime", "{not-json")
    assert hypothesis_agent.regime is None


@pytest.mark.asyncio
async def test_on_signal_library_pause_resume_retire(hypothesis_agent):
    await hypothesis_agent._on_signal_library(
        "events.signal_library", json.dumps({"sleeve_id": "A", "action": "pause"})
    )
    assert not hypothesis_agent.dispatcher.is_sleeve_enabled("A")
    await hypothesis_agent._on_signal_library(
        "events.signal_library", json.dumps({"sleeve_id": "A", "action": "resume"})
    )
    assert hypothesis_agent.dispatcher.is_sleeve_enabled("A")
    await hypothesis_agent._on_signal_library(
        "events.signal_library", json.dumps({"sleeve_id": "A", "action": "retire"})
    )
    assert not hypothesis_agent.dispatcher.is_sleeve_enabled("A")
