"""Tests for the regime_change emission logic.

Verifies:

- Each transition kind produces the correct ``transition_kind`` field.
- ``halt_zero_dte`` is set only on crisis transitions.
- ``allocation_overrides`` are encoded as decimal strings.
- The dedup_key follows the canonical format and is unique per agent.
- The pub/sub channel ``events.regime`` is hit alongside the outbox.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from optionsr_agent.schema_loader import SchemaLoader
from regime.agent import (
    DOWNSTREAM_AGENTS,
    REGIME_CHANGE_MESSAGE_TYPE,
    RegimeAgent,
)
from regime.data_adapters import StaticFeatureProvider
from regime.policies import RegimeLabel

UTC = datetime.UTC


def _change_payloads(mock_outbox: MagicMock) -> list[dict[str, object]]:
    """Return all regime_change payloads emitted via the mock outbox."""
    return [
        c.kwargs["payload"]
        for c in mock_outbox.publish.await_args_list
        if c.kwargs["message_type"] == REGIME_CHANGE_MESSAGE_TYPE
    ]


@pytest.mark.asyncio
async def test_change_payload_validates_against_schema(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """Every regime_change payload validates against ``regime_change.v1``."""
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_low_vol)
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    )
    await regime_agent.classify_and_emit()

    loader = SchemaLoader()
    payloads = _change_payloads(mock_outbox)
    assert payloads, "expected at least one regime_change payload"
    for p in payloads:
        loader.validate("regime_change", p, schema_version=1)


@pytest.mark.asyncio
async def test_escalation_to_crisis_sets_halt_zero_dte(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_off)
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    )
    await regime_agent.classify_and_emit()

    payloads = _change_payloads(mock_outbox)
    assert payloads
    p = payloads[0]
    assert p["new_regime_label"] == "crisis"
    assert p["transition_kind"] == "escalation"
    assert p["halt_zero_dte"] is True
    overrides = p["allocation_overrides"]
    assert isinstance(overrides, dict)
    assert overrides["0DTE"] == "0.00"


@pytest.mark.asyncio
async def test_de_escalation_does_not_halt_zero_dte(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    regime_agent.set_prior_label_for_testing(RegimeLabel.crisis)
    # Calm conditions → risk_on_low_vol.
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=12.0, vix_term_slope=2.0, breadth_ratio=1.2)
    )
    await regime_agent.classify_and_emit()

    payloads = _change_payloads(mock_outbox)
    assert payloads
    p = payloads[0]
    assert p["new_regime_label"] == "risk_on_low_vol"
    assert p["transition_kind"] == "de_escalation"
    assert p["halt_zero_dte"] is False


@pytest.mark.asyncio
async def test_dedup_keys_are_unique_per_agent(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_low_vol)
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    )
    await regime_agent.classify_and_emit()

    change_calls = [
        c
        for c in mock_outbox.publish.await_args_list
        if c.kwargs["message_type"] == REGIME_CHANGE_MESSAGE_TYPE
    ]
    keys = {c.kwargs["dedup_key"] for c in change_calls}
    assert len(keys) == len(DOWNSTREAM_AGENTS)
    # Every key starts with the canonical prefix.
    for k in keys:
        assert k.startswith("regime_change:")
        assert ":crisis:" in k


@pytest.mark.asyncio
async def test_change_payload_publishes_to_events_regime_channel(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_high_vol)
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    )
    await regime_agent.classify_and_emit()

    publish_calls = mock_redis_client.publish.await_args_list
    channels = {c.args[0] for c in publish_calls}
    assert "events.regime" in channels


@pytest.mark.asyncio
async def test_change_carries_same_trace_id_across_fanout(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_low_vol)
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    )
    await regime_agent.classify_and_emit()

    change_calls = [
        c
        for c in mock_outbox.publish.await_args_list
        if c.kwargs["message_type"] == REGIME_CHANGE_MESSAGE_TYPE
    ]
    trace_ids = {c.kwargs["trace_id"] for c in change_calls}
    assert len(trace_ids) == 1
    payload_trace_ids = {c.kwargs["payload"]["trace_id"] for c in change_calls}
    assert payload_trace_ids == {str(next(iter(trace_ids)))}


@pytest.mark.asyncio
async def test_no_change_emitted_when_label_stays(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """Same prior + new label = no regime_change."""
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_low_vol)
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=12.0, vix_term_slope=2.0, breadth_ratio=1.2)
    )
    await regime_agent.classify_and_emit()
    assert _change_payloads(mock_outbox) == []


@pytest.mark.asyncio
async def test_persisted_payload_round_trips(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """The payload_json column carries the full schema-valid payload."""
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_low_vol)
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    )
    await regime_agent.classify_and_emit()

    conn = mock_pool._test_conn
    sql = conn.execute.call_args.args[0]
    assert "INSERT INTO regime_snapshots" in sql
    # The payload is the last positional argument; verify it round-trips.
    args = conn.execute.call_args.args
    payload_json = args[-1]
    decoded = json.loads(payload_json)
    assert decoded["regime_label"] == "crisis"
    assert decoded["transitioned"] is True
