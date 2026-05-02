"""End-to-end tests for :class:`regime.agent.RegimeAgent`.

Each test exercises a single classify-and-emit cycle with all external
dependencies mocked: asyncpg pool, Redis client, and outbox.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from regime.agent import (
    DOWNSTREAM_AGENTS,
    REGIME_CHANGE_MESSAGE_TYPE,
    RegimeAgent,
    is_rth,
    snapshot_kind_for,
)
from regime.classifiers import RegimeFeatures
from regime.data_adapters import StaticFeatureProvider
from regime.policies import RegimeLabel, SnapshotKind
from regime.redis_writer import CONTEXT_KEY, REGIME_CONTEXT_MESSAGE_TYPE

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Sanity helpers
# ---------------------------------------------------------------------------


def test_is_rth_weekday_open() -> None:
    # 2026-05-04 is a Monday; 13:30 UTC is 09:30 New York.
    ts = datetime.datetime(2026, 5, 4, 13, 30, tzinfo=UTC)
    assert is_rth(ts) is True


def test_is_rth_weekend() -> None:
    # 2026-05-02 is a Saturday.
    ts = datetime.datetime(2026, 5, 2, 13, 30, tzinfo=UTC)
    assert is_rth(ts) is False


def test_is_rth_after_close() -> None:
    # 2026-05-04 21:00 UTC = 17:00 NY (after 16:00 close).
    ts = datetime.datetime(2026, 5, 4, 21, 0, tzinfo=UTC)
    assert is_rth(ts) is False


def test_snapshot_kind_for() -> None:
    rth = datetime.datetime(2026, 5, 4, 14, 0, tzinfo=UTC)
    off = datetime.datetime(2026, 5, 2, 14, 0, tzinfo=UTC)
    assert snapshot_kind_for(rth) is SnapshotKind.rth_minute
    assert snapshot_kind_for(off) is SnapshotKind.off_hours_5min


# ---------------------------------------------------------------------------
# classify_and_emit pipeline
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_classify_and_emit_writes_redis_context(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
) -> None:
    """One tick writes context:current with TTL=300 and publishes."""
    payload = await regime_agent.classify_and_emit()
    assert payload["regime_label"] == "risk_on_low_vol"
    mock_redis_client.set_with_ttl.assert_awaited()
    args, kwargs = mock_redis_client.set_with_ttl.call_args
    assert args[0] == CONTEXT_KEY
    assert kwargs["ttl_s"] == 300


@pytest.mark.asyncio
async def test_classify_and_emit_publishes_outbox_to_all_agents(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
) -> None:
    await regime_agent.classify_and_emit()
    types = [c.kwargs["message_type"] for c in mock_outbox.publish.await_args_list]
    # Default: one regime_context per downstream + cold-start has NO regime_change.
    assert types.count(REGIME_CONTEXT_MESSAGE_TYPE) == len(DOWNSTREAM_AGENTS)
    assert REGIME_CHANGE_MESSAGE_TYPE not in types


@pytest.mark.asyncio
async def test_cold_start_does_not_emit_regime_change(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
) -> None:
    """First tick has no prior label, so regime_change must not fire."""
    await regime_agent.classify_and_emit()
    for call in mock_outbox.publish.await_args_list:
        assert call.kwargs["message_type"] != REGIME_CHANGE_MESSAGE_TYPE


@pytest.mark.asyncio
async def test_label_flip_emits_regime_change(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """Setting a prior label and then classifying a different one fires the change."""
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_high_vol)
    # Crisis features
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    )
    payload = await regime_agent.classify_and_emit()
    assert payload["regime_label"] == "crisis"
    assert payload["transitioned"] is True

    change_calls = [
        c
        for c in mock_outbox.publish.await_args_list
        if c.kwargs["message_type"] == REGIME_CHANGE_MESSAGE_TYPE
    ]
    assert len(change_calls) == len(DOWNSTREAM_AGENTS)
    # Every change call must carry the same trace_id + dedup uniqueness.
    trace_ids = {c.kwargs["trace_id"] for c in change_calls}
    assert len(trace_ids) == 1
    dedup_keys = {c.kwargs["dedup_key"] for c in change_calls}
    assert len(dedup_keys) == len(DOWNSTREAM_AGENTS)


@pytest.mark.asyncio
async def test_same_label_does_not_emit_regime_change(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
) -> None:
    """If prior == new, no regime_change should be published."""
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_low_vol)
    await regime_agent.classify_and_emit()
    for call in mock_outbox.publish.await_args_list:
        assert call.kwargs["message_type"] != REGIME_CHANGE_MESSAGE_TYPE


@pytest.mark.asyncio
async def test_classify_and_emit_persists_snapshot(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
) -> None:
    """An asyncpg INSERT into regime_snapshots is issued exactly once."""
    await regime_agent.classify_and_emit()
    conn = mock_pool._test_conn
    conn.execute.assert_awaited()
    sql = conn.execute.call_args.args[0]
    assert "INSERT INTO regime_snapshots" in sql
    assert "ON CONFLICT (snapshot_ts, regime_label) DO NOTHING" in sql


@pytest.mark.asyncio
async def test_state_rolls_forward_after_tick(regime_agent: RegimeAgent) -> None:
    """After a successful tick, prior_label and last_snapshot_ts are set."""
    assert regime_agent.prior_label is None
    assert regime_agent.last_snapshot_ts is None

    now = datetime.datetime(2026, 5, 4, 14, 0, tzinfo=UTC)
    await regime_agent.classify_and_emit(now=now)

    assert regime_agent.prior_label is RegimeLabel.risk_on_low_vol
    assert regime_agent.last_snapshot_ts == now


@pytest.mark.asyncio
async def test_provider_failure_propagates(
    regime_agent: RegimeAgent,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """A feature-provider exception bubbles up — supervisor restarts the loop."""
    from unittest.mock import AsyncMock

    bad_provider = static_provider()
    bad_provider.snapshot = AsyncMock(side_effect=RuntimeError("feed down"))  # type: ignore[method-assign]
    regime_agent.set_feature_provider_for_testing(bad_provider)

    with pytest.raises(RuntimeError, match="feed down"):
        await regime_agent.classify_and_emit()


@pytest.mark.asyncio
async def test_payload_has_required_schema_fields(regime_agent: RegimeAgent) -> None:
    """Payload validates against regime_context.v1 (already enforced by the writer,
    but assert structural fields explicitly for review-friendliness)."""
    payload = await regime_agent.classify_and_emit()
    for required in (
        "trace_id",
        "schema_version",
        "emitted_at",
        "snapshot_ts",
        "snapshot_kind",
        "regime_label",
        "is_stressed_intraday",
        "effective_sizing_scalar",
        "allocation_overrides",
        "halt_zero_dte",
    ):
        assert required in payload
    assert payload["schema_version"] == 1


@pytest.mark.asyncio
async def test_explicit_features_argument_bypasses_provider(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
) -> None:
    """Passing features= short-circuits the provider call."""
    f = RegimeFeatures(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    payload = await regime_agent.classify_and_emit(features=f)
    assert payload["regime_label"] == "crisis"
    mock_redis_client.set_with_ttl.assert_awaited()


# ---------------------------------------------------------------------------
# F-I-02: hydrate _prior_label from DB on startup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_startup_hydrates_prior_label_from_latest_snapshot(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
) -> None:
    """F-I-02: ``_startup`` seeds ``_prior_label`` from the most recent snapshot.

    Without hydration, the first tick after a restart never emits
    ``regime_change`` because ``_prior_label`` is None and the change
    logic guards on ``self._prior_label is not None``.
    """
    from unittest.mock import AsyncMock

    # Pre-arrange the DB to return a stored regime_label.
    conn = await mock_pool.acquire().__aenter__()
    conn.fetchrow = AsyncMock(return_value={"regime_label": "risk_on_low_vol"})

    assert regime_agent.prior_label is None
    await regime_agent._startup()
    assert regime_agent.prior_label is RegimeLabel.risk_on_low_vol


@pytest.mark.asyncio
async def test_startup_with_empty_snapshots_leaves_prior_label_none(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
) -> None:
    """F-I-02: an empty regime_snapshots table leaves ``_prior_label=None``."""
    from unittest.mock import AsyncMock

    conn = await mock_pool.acquire().__aenter__()
    conn.fetchrow = AsyncMock(return_value=None)

    await regime_agent._startup()
    assert regime_agent.prior_label is None


@pytest.mark.asyncio
async def test_startup_hydrate_handles_invalid_label_gracefully(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
) -> None:
    """F-I-02: a stored label that no longer maps to a RegimeLabel is logged but tolerated."""
    from unittest.mock import AsyncMock

    conn = await mock_pool.acquire().__aenter__()
    conn.fetchrow = AsyncMock(return_value={"regime_label": "not_a_real_regime"})

    await regime_agent._startup()
    assert regime_agent.prior_label is None
