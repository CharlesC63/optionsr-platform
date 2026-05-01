"""End-to-end tests for the SignalResearchAgent.

Mirrors the Wave-3 risk-agent e2e pattern: a fully mocked pool / outbox /
redis is wired through the agent and we drive it with realistic JSON
payloads to assert the outbound emission contract.
"""

from __future__ import annotations

import datetime
import json
import uuid
from unittest.mock import MagicMock

import pytest
from signal_research.agent import SignalResearchAgent
from signal_research.policies import (
    ConfidenceTier,
    RecommendedStatus,
    SignalResearchSettings,
    cap_kelly_fraction,
    classify_tier,
    recommend_status,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Library updates — bookkeeping only (no findings emitted)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_apply_signal_library_update_records_status(
    signal_research_agent: SignalResearchAgent,
    signal_library_update_factory,
) -> None:
    payload = signal_library_update_factory(new_status="candidate")
    await signal_research_agent.apply_signal_library_update(payload)
    assert signal_research_agent.signal_status[payload["signal_id"]] == "candidate"


@pytest.mark.asyncio
async def test_apply_signal_library_update_ignores_blank_signal_id(
    signal_research_agent: SignalResearchAgent,
    signal_library_update_factory,
) -> None:
    payload = signal_library_update_factory(signal_id="")
    await signal_research_agent.apply_signal_library_update(payload)
    assert signal_research_agent.signal_status == {}


@pytest.mark.asyncio
async def test_apply_signal_library_update_emits_no_findings(
    signal_research_agent: SignalResearchAgent,
    signal_library_update_factory,
    mock_outbox: MagicMock,
) -> None:
    """signal_library_update is bookkeeping; it does not trigger emission."""
    payload = signal_library_update_factory()
    await signal_research_agent.apply_signal_library_update(payload)
    mock_outbox.publish.assert_not_called()


@pytest.mark.asyncio
async def test_signal_library_update_redis_handler_decodes_json(
    signal_research_agent: SignalResearchAgent,
    signal_library_update_factory,
) -> None:
    payload = signal_library_update_factory()
    await signal_research_agent._on_signal_library("events.signal_library", json.dumps(payload))
    assert payload["signal_id"] in signal_research_agent.signal_status


@pytest.mark.asyncio
async def test_signal_library_update_redis_handler_handles_bad_json(
    signal_research_agent: SignalResearchAgent,
) -> None:
    """Malformed JSON does not raise; it is dropped with a WARN."""
    await signal_research_agent._on_signal_library("events.signal_library", "{not valid json")
    assert signal_research_agent.signal_status == {}


# ---------------------------------------------------------------------------
# Regime context refresh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_regime_context_handler_caches_payload(
    signal_research_agent: SignalResearchAgent,
    regime_context_factory,
) -> None:
    payload = regime_context_factory(regime_label="risk_off")
    await signal_research_agent._on_regime_context("events.regime_context", json.dumps(payload))
    assert signal_research_agent.regime is not None
    assert signal_research_agent.regime["regime_label"] == "risk_off"


@pytest.mark.asyncio
async def test_regime_context_handler_handles_bad_json(
    signal_research_agent: SignalResearchAgent,
) -> None:
    await signal_research_agent._on_regime_context("events.regime_context", "}}}")
    assert signal_research_agent.regime is None


# ---------------------------------------------------------------------------
# Sleeve research request → finding emission
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sleeve_request_emits_one_finding_per_lookback(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
) -> None:
    payload = sleeve_research_request_factory(suggested_lookbacks=[63, 126, 252])
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert len(findings) == 3
    # 3 findings x 3 consumers (hypothesis, monitor, orchestrator) = 9 publishes
    assert mock_outbox.publish.await_count == 9


@pytest.mark.asyncio
async def test_sleeve_request_falls_back_to_default_lookback(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    payload = sleeve_research_request_factory(suggested_lookbacks=None)
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert len(findings) == 1
    assert findings[0].lookback_days == signal_research_agent.settings.default_lookback_days


@pytest.mark.asyncio
async def test_sleeve_request_uses_inline_regime_label(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    payload = sleeve_research_request_factory(
        regime_snapshot={"regime_label": "crisis"},
        suggested_lookbacks=[252],
    )
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings[0].regime_filter == "crisis"


@pytest.mark.asyncio
async def test_sleeve_request_uses_cached_regime_when_no_inline(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    regime_context_factory,
) -> None:
    """When the request omits a regime_snapshot, we fall back to the cached
    regime_context."""
    await signal_research_agent._on_regime_context(
        "events.regime_context",
        json.dumps(regime_context_factory(regime_label="risk_on_high_vol")),
    )
    payload = sleeve_research_request_factory(regime_snapshot=None, suggested_lookbacks=[252])
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings[0].regime_filter == "risk_on_high_vol"


@pytest.mark.asyncio
async def test_sleeve_request_falls_back_to_unconditional_when_no_regime(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    payload = sleeve_research_request_factory(regime_snapshot=None, suggested_lookbacks=[252])
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings[0].regime_filter == "unconditional"


@pytest.mark.asyncio
async def test_sleeve_request_propagates_trace_id(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    explicit_trace = uuid.uuid4()
    payload = sleeve_research_request_factory(
        trace_id=str(explicit_trace), suggested_lookbacks=[252]
    )
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings[0].trace_id == explicit_trace


@pytest.mark.asyncio
async def test_sleeve_request_drops_when_trace_id_missing(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    caplog,
) -> None:
    """F-H-02: a request with trace_id=None is rejected at the boundary.

    The :file:`sleeve_research_request.v1.json` schema declares trace_id
    as required, so a None value is now dropped with a WARN rather than
    silently synthesising a trace and producing a phantom finding.
    """
    import logging

    payload = sleeve_research_request_factory(trace_id=None, suggested_lookbacks=[252])
    with caplog.at_level(logging.WARNING):
        findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings == []
    assert any(r.message == "sleeve_research_request_invalid" for r in caplog.records)


@pytest.mark.asyncio
async def test_sleeve_request_synthesises_trace_id_via_helper(
    signal_research_agent: SignalResearchAgent,
) -> None:
    """The ``_trace_or_synthetic`` helper still returns a UUID for missing input.

    Even though full inbound schema validation now rejects payloads with
    ``trace_id=None`` at the boundary, the helper that downstream paths
    use (e.g. fan-out from outbox replays where the schema check is
    a no-op) must continue to mint a synthetic UUID.
    """
    tid = signal_research_agent._trace_or_synthetic(None, context="test")
    assert isinstance(tid, uuid.UUID)
    assert tid != uuid.UUID(int=0)


@pytest.mark.asyncio
async def test_sleeve_request_synthesises_trace_id_when_garbage(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    """A non-UUID string trace_id is replaced with a synthetic UUID."""
    payload = sleeve_research_request_factory(trace_id="not-a-uuid", suggested_lookbacks=[252])
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert isinstance(findings[0].trace_id, uuid.UUID)


@pytest.mark.asyncio
async def test_trace_synth_logs_synthetic_true_on_malformed(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    caplog,
) -> None:
    """F-H-04: malformed trace_id WARN must include ``synthetic=True``.

    Both the missing-trace and malformed-trace branches must log
    ``synthetic=True`` so observability dashboards can filter on a single
    consistent attribute.
    """
    import logging

    payload = sleeve_research_request_factory(trace_id="not-a-uuid", suggested_lookbacks=[252])
    with caplog.at_level(logging.WARNING):
        await signal_research_agent.process_sleeve_research_request(payload)
    warn_records = [r for r in caplog.records if r.message == "trace_id_invalid_synthesising"]
    assert warn_records, "expected at least one trace_id_invalid_synthesising WARN"
    for rec in warn_records:
        assert (
            getattr(rec, "synthetic", None) is True
        ), "malformed trace WARN must carry synthetic=True"


def test_trace_synth_logs_synthetic_true_on_missing(
    signal_research_agent: SignalResearchAgent,
    caplog,
) -> None:
    """F-H-04: ``_trace_or_synthetic`` WARN must include ``synthetic=True``.

    Calling the helper directly (the inbound boundary now rejects
    payloads with trace_id=None) still must log the synthesising WARN
    with the consistent ``synthetic=True`` attribute.
    """
    import logging

    with caplog.at_level(logging.WARNING):
        tid = signal_research_agent._trace_or_synthetic(None, context="unit")
    assert isinstance(tid, uuid.UUID)
    warn_records = [r for r in caplog.records if r.message == "trace_id_missing_synthesising"]
    assert warn_records, "expected at least one trace_id_missing_synthesising WARN"
    for rec in warn_records:
        assert getattr(rec, "synthetic", None) is True


@pytest.mark.asyncio
async def test_otel_span_carries_trace_id_attribute(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    """F-H-03: the sleeve_request span exposes trace_id/sleeve/request_id attrs.

    We swap a real OTEL :class:`TracerProvider` with an
    :class:`InMemorySpanExporter` for the duration of one call so we can
    inspect the resulting spans, then restore the global provider.
    """
    from opentelemetry import trace as _otel_trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    # Build an in-memory tracer pipeline.
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    # Rebind the agent module's tracer for the test (no global state mutation).
    from signal_research import agent as agent_module

    saved_tracer = agent_module._tracer
    agent_module._tracer = provider.get_tracer("signal_research-test")
    try:
        explicit = uuid.uuid4()
        payload = sleeve_research_request_factory(
            trace_id=str(explicit),
            sleeve_id="A",
            request_id="req-otel-001",
            suggested_lookbacks=[252],
        )
        await signal_research_agent.process_sleeve_research_request(payload)
    finally:
        agent_module._tracer = saved_tracer
        # Avoid leaking the test provider into the global OTEL state.
        del provider
        del _otel_trace

    spans = exporter.get_finished_spans()
    sleeve_spans = [s for s in spans if s.name == "signal_research.sleeve_request"]
    assert sleeve_spans, "sleeve_request span must be emitted"
    attrs = sleeve_spans[0].attributes or {}
    assert attrs.get("trace_id") == str(explicit)
    assert attrs.get("sleeve_id") == "A"
    assert attrs.get("request_id") == "req-otel-001"

    # Per-finding span also exists and is correlated.
    inner_spans = [s for s in spans if s.name == "signal_research.run_and_emit"]
    assert inner_spans, "run_and_emit span must be emitted"
    inner_attrs = inner_spans[0].attributes or {}
    assert inner_attrs.get("trace_id") == str(explicit)
    assert inner_attrs.get("lookback_days") == 252


@pytest.mark.asyncio
async def test_sleeve_request_rejects_bad_lookback_values_at_boundary(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    caplog,
) -> None:
    """F-H-02: malformed ``suggested_lookbacks`` items reject the whole request.

    The :file:`sleeve_research_request.v1.json` schema declares
    ``suggested_lookbacks.items: {type: integer, minimum: 1}``, so a list
    containing strings or non-positive integers no longer slips through
    a permissive filter — it is dropped at the boundary with a WARN.
    """
    import logging

    payload = sleeve_research_request_factory(suggested_lookbacks=["bad", -1, 0, 252, 126])
    with caplog.at_level(logging.WARNING):
        findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings == []
    assert any(r.message == "sleeve_research_request_invalid" for r in caplog.records)


@pytest.mark.asyncio
async def test_sleeve_request_with_empty_sleeve_id_dropped_no_divergence(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_pool: MagicMock,
    mock_outbox: MagicMock,
    caplog,
) -> None:
    """F-H-02: empty sleeve_id is rejected at boundary; no DB row, no publish.

    Pre-fix, the agent would persist a phantom row (empty sleeve_id
    bypassed by ``payload.get("sleeve_id", "").strip()``) and then
    silently fail the outbox publish on schema validation — leaving the
    durable Postgres row visible to no consumer. Post-fix the inbound
    boundary drops the request before any state is mutated.
    """
    import logging

    payload = sleeve_research_request_factory(sleeve_id="", suggested_lookbacks=[252])
    with caplog.at_level(logging.WARNING):
        findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings == []
    # Zero DB writes and zero publishes (no divergent state).
    conn = await mock_pool.acquire().__aenter__()
    assert conn.fetchrow.await_count == 0
    assert mock_outbox.publish.await_count == 0
    assert any(r.message == "sleeve_research_request_invalid" for r in caplog.records)


@pytest.mark.asyncio
async def test_sleeve_request_processes_all_valid_lookbacks(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    """A schema-valid suggested_lookbacks list produces one finding per item.

    Replaces the legacy ``test_sleeve_request_drops_bad_lookback_values``,
    which after F-H-02 is now covered at the boundary.
    """
    payload = sleeve_research_request_factory(suggested_lookbacks=[126, 252])
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    lookbacks = sorted(f.lookback_days for f in findings)
    assert lookbacks == [126, 252]


@pytest.mark.asyncio
async def test_sleeve_request_persists_each_finding(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_pool: MagicMock,
) -> None:
    payload = sleeve_research_request_factory(suggested_lookbacks=[126, 252])
    await signal_research_agent.process_sleeve_research_request(payload)
    conn = await mock_pool.acquire().__aenter__()
    assert conn.fetchrow.await_count == 2


@pytest.mark.asyncio
async def test_sleeve_request_publishes_to_three_consumers(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
) -> None:
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    await signal_research_agent.process_sleeve_research_request(payload)
    consumers = {call.kwargs["agent_to"] for call in mock_outbox.publish.await_args_list}
    assert consumers == {"hypothesis", "monitor", "orchestrator"}


@pytest.mark.asyncio
async def test_sleeve_request_dedup_keys_collapse_replay(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
) -> None:
    """Wave-4 F-H-01: replays of the same request emit identical dedup keys.

    Each consumer fan-out gets its own ``:to_{consumer}`` suffix on the
    base key, so within a single invocation we see three distinct keys
    (one per consumer). Across two invocations of the same request the
    keys must be byte-identical.
    """
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    # First invocation.
    await signal_research_agent.process_sleeve_research_request(payload)
    first_keys = {call.kwargs["dedup_key"] for call in mock_outbox.publish.await_args_list}
    assert len(first_keys) == 3
    assert all(k.startswith("finding|") for k in first_keys)
    # Replay — must produce identical dedup keys (idempotency).
    mock_outbox.publish.reset_mock()
    await signal_research_agent.process_sleeve_research_request(payload)
    second_keys = {call.kwargs["dedup_key"] for call in mock_outbox.publish.await_args_list}
    assert (
        second_keys == first_keys
    ), "Replay produced different dedup keys \u2014 F-H-01 idempotency is broken"


@pytest.mark.asyncio
async def test_sleeve_request_dedup_keys_partition_by_consumer(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
) -> None:
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    await signal_research_agent.process_sleeve_research_request(payload)
    # Wave-4 F-H-01: per-consumer suffix is appended after a colon by the
    # agent's emit path. Strip everything before the final colon to
    # recover the suffix.
    suffixes = {
        call.kwargs["dedup_key"].rsplit(":", 1)[-1] for call in mock_outbox.publish.await_args_list
    }
    assert suffixes == {"to_hypothesis", "to_monitor", "to_orchestrator"}


@pytest.mark.asyncio
async def test_sleeve_request_carries_request_id_into_record(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    rid = str(uuid.uuid4())
    payload = sleeve_research_request_factory(request_id=rid, suggested_lookbacks=[252])
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings[0].request_id == rid


@pytest.mark.asyncio
async def test_sleeve_request_carries_hypothesis_id_into_record(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    hid = "A.ema_stack.v3"
    payload = sleeve_research_request_factory(candidate_signal_id=hid, suggested_lookbacks=[252])
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings[0].hypothesis_id == hid
    assert findings[0].strategy_id == hid


@pytest.mark.asyncio
async def test_sleeve_request_strategy_falls_back_when_no_candidate(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    payload = sleeve_research_request_factory(
        candidate_signal_id=None, sleeve_id="B3", suggested_lookbacks=[252]
    )
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert findings[0].strategy_id.startswith("B3.")


@pytest.mark.asyncio
async def test_sleeve_request_publish_failure_does_not_block_persist(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
    mock_pool: MagicMock,
) -> None:
    """If the durable outbox raises, we still persist the row (audit-grade)."""
    mock_outbox.publish.side_effect = Exception("outbox down")
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    await signal_research_agent.process_sleeve_research_request(payload)
    conn = await mock_pool.acquire().__aenter__()
    assert conn.fetchrow.await_count == 1


@pytest.mark.asyncio
async def test_sleeve_request_persist_failure_does_not_block_outbox(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_pool: MagicMock,
    mock_outbox: MagicMock,
) -> None:
    """If the persist raises, we still attempt the outbox publish path."""
    conn = await mock_pool.acquire().__aenter__()
    conn.fetchrow.side_effect = Exception("postgres down")
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    await signal_research_agent.process_sleeve_research_request(payload)
    assert mock_outbox.publish.await_count == 3  # 3 consumers


@pytest.mark.asyncio
async def test_sleeve_request_redis_handler_decodes_json(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
) -> None:
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    await signal_research_agent._on_sleeve_request(
        "events.sleeve_research_request", json.dumps(payload)
    )
    assert mock_outbox.publish.await_count == 3


@pytest.mark.asyncio
async def test_sleeve_request_redis_handler_handles_bad_json(
    signal_research_agent: SignalResearchAgent,
    mock_outbox: MagicMock,
) -> None:
    await signal_research_agent._on_sleeve_request("events.sleeve_research_request", "not json")
    mock_outbox.publish.assert_not_called()


# ---------------------------------------------------------------------------
# Tier classification + recommendation logic
# ---------------------------------------------------------------------------


def test_classify_tier_tier_4_top_of_ladder(
    signal_research_settings: SignalResearchSettings,
) -> None:
    tier = classify_tier(sharpe=2.0, win_rate=0.7, n_trades=200, settings=signal_research_settings)
    assert tier is ConfidenceTier.TIER_4


def test_classify_tier_tier_3(
    signal_research_settings: SignalResearchSettings,
) -> None:
    tier = classify_tier(sharpe=1.2, win_rate=0.55, n_trades=200, settings=signal_research_settings)
    assert tier is ConfidenceTier.TIER_3


def test_classify_tier_tier_2(
    signal_research_settings: SignalResearchSettings,
) -> None:
    tier = classify_tier(sharpe=0.8, win_rate=0.50, n_trades=200, settings=signal_research_settings)
    assert tier is ConfidenceTier.TIER_2


def test_classify_tier_tier_1_floor(
    signal_research_settings: SignalResearchSettings,
) -> None:
    tier = classify_tier(sharpe=0.3, win_rate=0.40, n_trades=200, settings=signal_research_settings)
    assert tier is ConfidenceTier.TIER_1


def test_classify_tier_intersection_required(
    signal_research_settings: SignalResearchSettings,
) -> None:
    """High Sharpe with low win-rate stays at TIER_1 (intersection floor)."""
    tier = classify_tier(sharpe=2.0, win_rate=0.30, n_trades=200, settings=signal_research_settings)
    assert tier is ConfidenceTier.TIER_1


def test_recommend_status_retire_on_drawdown(
    signal_research_settings: SignalResearchSettings,
) -> None:
    rec = recommend_status(
        tier=ConfidenceTier.TIER_3,
        sharpe=1.5,
        max_dd=0.50,
        n_trades=200,
        settings=signal_research_settings,
    )
    assert rec is RecommendedStatus.retire


def test_recommend_status_retire_on_negative_sharpe(
    signal_research_settings: SignalResearchSettings,
) -> None:
    rec = recommend_status(
        tier=ConfidenceTier.TIER_2,
        sharpe=-0.50,
        max_dd=0.10,
        n_trades=200,
        settings=signal_research_settings,
    )
    assert rec is RecommendedStatus.retire


def test_recommend_status_research_on_tier_1(
    signal_research_settings: SignalResearchSettings,
) -> None:
    rec = recommend_status(
        tier=ConfidenceTier.TIER_1,
        sharpe=0.2,
        max_dd=0.10,
        n_trades=500,
        settings=signal_research_settings,
    )
    assert rec is RecommendedStatus.research


def test_recommend_status_research_when_few_trades(
    signal_research_settings: SignalResearchSettings,
) -> None:
    rec = recommend_status(
        tier=ConfidenceTier.TIER_3,
        sharpe=1.5,
        max_dd=0.10,
        n_trades=10,
        settings=signal_research_settings,
    )
    assert rec is RecommendedStatus.research


def test_recommend_status_paper_live_at_promotion_floor(
    signal_research_settings: SignalResearchSettings,
) -> None:
    rec = recommend_status(
        tier=ConfidenceTier.TIER_3,
        sharpe=1.5,
        max_dd=0.10,
        n_trades=50,
        settings=signal_research_settings,
    )
    assert rec is RecommendedStatus.paper_live


def test_recommend_status_live_above_live_floor(
    signal_research_settings: SignalResearchSettings,
) -> None:
    rec = recommend_status(
        tier=ConfidenceTier.TIER_4,
        sharpe=1.8,
        max_dd=0.15,
        n_trades=200,
        settings=signal_research_settings,
    )
    assert rec is RecommendedStatus.live


# ---------------------------------------------------------------------------
# Kelly clamping
# ---------------------------------------------------------------------------


def test_cap_kelly_zero_for_negative(
    signal_research_settings: SignalResearchSettings,
) -> None:
    assert cap_kelly_fraction(-0.10, signal_research_settings) == 0.0


def test_cap_kelly_clamps_above_max(
    signal_research_settings: SignalResearchSettings,
) -> None:
    """Lock 12: full-Kelly is never authorised."""
    assert cap_kelly_fraction(0.99, signal_research_settings) == 0.75


def test_cap_kelly_passes_through(
    signal_research_settings: SignalResearchSettings,
) -> None:
    assert cap_kelly_fraction(0.30, signal_research_settings) == 0.30


# ---------------------------------------------------------------------------
# Wire payload validation (round-trip through the live agent)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_emitted_payload_validates_against_v1_schema(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
) -> None:
    """The agent's outbox publish payload satisfies the wire schema."""
    from optionsr_agent.schema_loader import SchemaLoader

    loader = SchemaLoader()
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    await signal_research_agent.process_sleeve_research_request(payload)
    for call in mock_outbox.publish.await_args_list:
        assert call.kwargs["message_type"] == "signal_research_finding"
        loader.validate(
            "signal_research_finding",
            call.kwargs["payload"],
            schema_version=call.kwargs["schema_version"],
        )


@pytest.mark.asyncio
async def test_emitted_payload_kelly_obeys_cap(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    """No emitted finding ever advertises kelly_fraction > 0.75."""
    payload = sleeve_research_request_factory(suggested_lookbacks=[63, 126, 252, 504])
    findings = await signal_research_agent.process_sleeve_research_request(payload)
    assert all(f.result.kelly_fraction <= 0.75 + 1e-9 for f in findings)


# ---------------------------------------------------------------------------
# Determinism: same input → same metrics on re-run (modulo emitted_at)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_findings_are_deterministic_modulo_emitted_at(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
) -> None:
    """Re-running with identical request fields yields identical metrics
    (only emitted_at + finding_id + trace_id differ — those are inputs to
    the dedup key but not to the harness)."""
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    a = await signal_research_agent.process_sleeve_research_request(payload)
    b = await signal_research_agent.process_sleeve_research_request(payload)
    assert a[0].result.sharpe == b[0].result.sharpe
    assert a[0].result.win_rate == b[0].result.win_rate
    assert a[0].result.n_trades == b[0].result.n_trades


# ---------------------------------------------------------------------------
# Schema-version awareness on outbound payloads
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outbox_publish_carries_schema_version_one(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
) -> None:
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    await signal_research_agent.process_sleeve_research_request(payload)
    for call in mock_outbox.publish.await_args_list:
        assert call.kwargs["schema_version"] == 1


@pytest.mark.asyncio
async def test_outbox_publish_uses_signal_research_finding_message_type(
    signal_research_agent: SignalResearchAgent,
    sleeve_research_request_factory,
    mock_outbox: MagicMock,
) -> None:
    payload = sleeve_research_request_factory(suggested_lookbacks=[252])
    await signal_research_agent.process_sleeve_research_request(payload)
    for call in mock_outbox.publish.await_args_list:
        assert call.kwargs["message_type"] == "signal_research_finding"


# ---------------------------------------------------------------------------
# Test-only setters
# ---------------------------------------------------------------------------


def test_set_outbox_for_testing_replaces_outbox(
    signal_research_agent: SignalResearchAgent,
) -> None:
    sentinel = MagicMock()
    signal_research_agent.set_outbox_for_testing(sentinel)
    assert signal_research_agent._outbox is sentinel


def test_set_pool_for_testing_replaces_pool(
    signal_research_agent: SignalResearchAgent,
) -> None:
    sentinel = MagicMock()
    signal_research_agent.set_pool_for_testing(sentinel)
    assert signal_research_agent._pg_pool is sentinel
