"""Wave-4 Tester additive coverage — full pipeline + Wave-3 contract.

Adds tests for:

- Multi-tick **flip detection**: A→A→A→B emits exactly one ``regime_change``;
  A→B→A→B emits three. (G-004)
- **Wave-3 contract** field names (``is_stressed_intraday``, ``regime_override``)
  are present in the value written to ``context:current``. (G-003)
- **TTL behavior** verified at the writer level via a fake Redis backend:
  the key expires after the configured TTL. (G-005)
- **Trace_id propagation** through classify → emit → persist: the value
  in the persisted ``payload_json`` and the value in every outbox call
  are the same UUID. (G-006)
- **Allocation overrides round-trip** as decimal strings in the Redis
  payload — Risk reads them with ``Decimal(...)`` semantics. (G-007)
- **Idempotent re-emit**: calling ``classify_and_emit`` twice in a row
  with the same features and the same prior_label produces zero
  regime_change events on the second call.

All tests are additive — they import only from the shipped agent +
existing fixtures in the package conftest.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from regime.agent import (
    DOWNSTREAM_AGENTS,
    REGIME_CHANGE_MESSAGE_TYPE,
    RegimeAgent,
)
from regime.classifiers import RegimeFeatures
from regime.data_adapters import StaticFeatureProvider
from regime.policies import RegimeLabel
from regime.redis_writer import CONTEXT_KEY

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _change_count(mock_outbox: MagicMock) -> int:
    """Count regime_change emissions in the recorded outbox calls."""
    return sum(
        1
        for c in mock_outbox.publish.await_args_list
        if c.kwargs["message_type"] == REGIME_CHANGE_MESSAGE_TYPE
    )


def _change_calls(mock_outbox: MagicMock) -> list[Any]:
    return [
        c
        for c in mock_outbox.publish.await_args_list
        if c.kwargs["message_type"] == REGIME_CHANGE_MESSAGE_TYPE
    ]


def _last_redis_payload(mock_redis_client: MagicMock) -> dict[str, Any]:
    """Decode the most recent ``set_with_ttl`` value as a dict."""
    args, _ = mock_redis_client.set_with_ttl.call_args
    return json.loads(args[1])


def _crisis_features() -> dict[str, float]:
    return {"vix_spot": 45.0, "vix_term_slope": -3.0, "breadth_ratio": 0.2}


def _calm_features() -> dict[str, float]:
    return {"vix_spot": 12.0, "vix_term_slope": 2.0, "breadth_ratio": 1.2}


# ---------------------------------------------------------------------------
# Flip detection — A→A→A→B (one emission), A→B→A→B (three emissions)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_steady_then_single_flip_emits_one_change(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """A → A → A → B must produce exactly ONE regime_change.

    First three ticks share label ``risk_on_low_vol`` (A); on the fourth
    tick crisis features push to label ``crisis`` (B). Only the fourth
    tick is allowed to fan out a regime_change."""
    # Three calm ticks (cold start: no change emitted on tick 1)
    calm_provider = static_provider(**_calm_features())
    regime_agent.set_feature_provider_for_testing(calm_provider)
    base = datetime.datetime(2026, 5, 4, 14, 0, tzinfo=UTC)
    for i in range(3):
        await regime_agent.classify_and_emit(now=base + datetime.timedelta(minutes=i))
    # No transitions yet (cold-start tick 1 + steady ticks 2/3).
    assert _change_count(mock_outbox) == 0

    # Fourth tick: flip to crisis.
    crisis_provider = static_provider(**_crisis_features())
    regime_agent.set_feature_provider_for_testing(crisis_provider)
    await regime_agent.classify_and_emit(now=base + datetime.timedelta(minutes=3))

    # Exactly one flip → one fan-out per downstream.
    assert _change_count(mock_outbox) == len(DOWNSTREAM_AGENTS)


@pytest.mark.asyncio
async def test_alternating_stream_emits_three_changes(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """A → B → A → B emits THREE regime_change broadcasts.

    Cold-start tick 1 (label A) emits no change. Each of ticks 2, 3, 4
    flips and must emit one. Total = 3 x len(DOWNSTREAM_AGENTS) outbox
    rows of ``regime_change``."""
    base = datetime.datetime(2026, 5, 4, 14, 0, tzinfo=UTC)

    schedule = [
        _calm_features(),  # tick 0: A (cold start, no change)
        _crisis_features(),  # tick 1: B  → flip #1
        _calm_features(),  # tick 2: A  → flip #2
        _crisis_features(),  # tick 3: B  → flip #3
    ]
    for i, feats in enumerate(schedule):
        regime_agent.set_feature_provider_for_testing(static_provider(**feats))
        await regime_agent.classify_and_emit(now=base + datetime.timedelta(minutes=i))

    # 3 flips x N downstreams.
    assert _change_count(mock_outbox) == 3 * len(DOWNSTREAM_AGENTS)
    # Verify each flip carried a distinct trace_id.
    change_calls = _change_calls(mock_outbox)
    trace_ids = {c.kwargs["trace_id"] for c in change_calls}
    assert len(trace_ids) == 3, "expected 3 distinct trace_ids across 3 flips"


@pytest.mark.asyncio
async def test_steady_after_flip_emits_no_extra_change(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """After A → B, a follow-up B → B must NOT emit a fresh change."""
    base = datetime.datetime(2026, 5, 4, 14, 0, tzinfo=UTC)
    regime_agent.set_feature_provider_for_testing(static_provider(**_calm_features()))
    await regime_agent.classify_and_emit(now=base)

    regime_agent.set_feature_provider_for_testing(static_provider(**_crisis_features()))
    await regime_agent.classify_and_emit(now=base + datetime.timedelta(minutes=1))
    flips_after_first_transition = _change_count(mock_outbox)
    assert flips_after_first_transition == len(DOWNSTREAM_AGENTS)

    # Stay in crisis.
    await regime_agent.classify_and_emit(now=base + datetime.timedelta(minutes=2))
    # No additional change broadcasts.
    assert _change_count(mock_outbox) == flips_after_first_transition


# ---------------------------------------------------------------------------
# Wave-3 contract — exact field names in the Redis-written value (G-003)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redis_value_contains_wave3_consumer_fields(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
) -> None:
    """The decoded value at ``context:current`` exposes both fields the
    Risk agent reads at fill-acceptance: ``is_stressed_intraday`` (bool)
    and ``regime_override`` (string or null)."""
    await regime_agent.classify_and_emit()
    args, _kwargs = mock_redis_client.set_with_ttl.call_args
    assert args[0] == CONTEXT_KEY
    decoded = json.loads(args[1])
    # Wave-3 consumer literal field names — these are the contract.
    assert "is_stressed_intraday" in decoded
    assert "regime_override" in decoded
    # Types match what Risk.coerce expects.
    assert isinstance(decoded["is_stressed_intraday"], bool)
    assert decoded["regime_override"] is None or isinstance(decoded["regime_override"], str)


@pytest.mark.asyncio
async def test_redis_value_under_crisis_carries_vix_spike_override(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """Crisis label → Wave-3 consumer reads ``vix_spike`` and stress=True."""
    regime_agent.set_feature_provider_for_testing(static_provider(**_crisis_features()))
    await regime_agent.classify_and_emit()
    decoded = _last_redis_payload(mock_redis_client)
    assert decoded["regime_label"] == "crisis"
    assert decoded["is_stressed_intraday"] is True
    assert decoded["regime_override"] == "vix_spike"
    assert decoded["halt_zero_dte"] is True
    assert decoded["effective_sizing_scalar"] == "0.00"


@pytest.mark.asyncio
async def test_redis_value_under_risk_off_carries_no_override(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """Risk-off → stressed but Risk's `regime_override` stays None."""
    regime_agent.set_feature_provider_for_testing(
        static_provider(vix_spot=30.0, breadth_ratio=0.8, vix_term_slope=1.0)
    )
    await regime_agent.classify_and_emit()
    decoded = _last_redis_payload(mock_redis_client)
    assert decoded["regime_label"] == "risk_off"
    assert decoded["is_stressed_intraday"] is True
    assert decoded["regime_override"] is None
    assert decoded["effective_sizing_scalar"] == "0.50"


@pytest.mark.asyncio
async def test_redis_value_quiet_market_is_not_stressed(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
) -> None:
    """The default fixture provides calm features — the consumer-facing
    payload reads as un-stressed."""
    await regime_agent.classify_and_emit()
    decoded = _last_redis_payload(mock_redis_client)
    assert decoded["is_stressed_intraday"] is False
    assert decoded["regime_override"] is None
    # Sizing scalar is baseline 1.00 in calm conditions.
    assert decoded["effective_sizing_scalar"] == "1.00"


@pytest.mark.asyncio
async def test_allocation_overrides_round_trip_as_decimal_strings(
    regime_agent: RegimeAgent,
    mock_redis_client: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """The schema requires allocation_overrides values to be decimal
    strings matching ``^[0-9]+\\.[0-9]{2,4}$``. Verify under crisis."""
    regime_agent.set_feature_provider_for_testing(static_provider(**_crisis_features()))
    await regime_agent.classify_and_emit()
    decoded = _last_redis_payload(mock_redis_client)
    overrides = decoded["allocation_overrides"]
    assert overrides["*"] == "0.50"
    assert overrides["0DTE"] == "0.00"
    # All values are strings (not floats).
    for key, value in overrides.items():
        assert isinstance(value, str), f"override[{key}] is {type(value)}"


# ---------------------------------------------------------------------------
# TTL behavior (G-005) — verified via writer + a tiny in-memory fake.
# ---------------------------------------------------------------------------


class _FakeTTLRedis:
    """Tiny in-memory store that honours ``ttl_s`` against a clock function."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._store: dict[str, tuple[str, float]] = {}

    async def set_with_ttl(self, key: str, value: str, ttl_s: int) -> None:
        self._store[key] = (value, self._clock() + ttl_s)

    async def get(self, key: str) -> str | None:
        if key not in self._store:
            return None
        value, expiry = self._store[key]
        if self._clock() >= expiry:
            # Expired — drop and report missing.
            self._store.pop(key, None)
            return None
        return value


@pytest.mark.asyncio
async def test_context_key_expires_after_ttl_window() -> None:
    """A ``RedisContextWriter.write`` call sets a TTL window; once the
    fake clock advances past it, ``get`` returns None."""
    from optionsr_agent.schema_loader import SchemaLoader
    from regime.redis_writer import CONTEXT_KEY, RedisContextWriter

    payload = {
        "trace_id": "11111111-2222-3333-4444-555555555555",
        "schema_version": 1,
        "emitted_at": "2026-05-01T12:00:00+00:00",
        "snapshot_ts": "2026-05-01T12:00:00+00:00",
        "snapshot_kind": "rth_minute",
        "regime_label": "risk_on_high_vol",
        "prior_regime_label": None,
        "transitioned": False,
        "vol_level": "normal",
        "term_structure": "contango",
        "breadth_band": "expanding",
        "vix_spot": "18.00",
        "vvix_spot": "85.00",
        "es_level": "5000.00",
        "vix_term_slope": "1.5000",
        "breadth_ratio": "1.20",
        "rv_20d": "0.1500",
        "rv_60d": "0.1800",
        "spx_1min_return": "0.000100",
        "news_sentiment": "0.10",
        "is_stressed_intraday": False,
        "regime_override": None,
        "effective_sizing_scalar": "1.00",
        "halt_zero_dte": False,
        "allocation_overrides": {},
        "stress_reason": None,
    }
    now = [1_000_000.0]
    fake = _FakeTTLRedis(clock=lambda: now[0])
    writer = RedisContextWriter(schema_loader=SchemaLoader(), ttl_s=300)

    await writer.write(fake, payload)

    # Inside the TTL window — value is fetchable.
    inside = await fake.get(CONTEXT_KEY)
    assert inside is not None
    decoded = json.loads(inside)
    assert decoded["regime_label"] == "risk_on_high_vol"

    # Advance just before expiry — still present.
    now[0] += 299
    assert await fake.get(CONTEXT_KEY) is not None

    # Advance past expiry — gone.
    now[0] += 2  # total +301s
    assert await fake.get(CONTEXT_KEY) is None


@pytest.mark.asyncio
async def test_writer_forwards_explicit_ttl_to_set_with_ttl() -> None:
    """The writer's ``ttl_s`` constructor argument is propagated verbatim
    to the Redis client. This locks down the contract for ops/Risk."""
    from optionsr_agent.schema_loader import SchemaLoader
    from regime.redis_writer import RedisContextWriter

    payload = {
        "trace_id": "11111111-2222-3333-4444-555555555555",
        "schema_version": 1,
        "emitted_at": "2026-05-01T12:00:00+00:00",
        "snapshot_ts": "2026-05-01T12:00:00+00:00",
        "snapshot_kind": "rth_minute",
        "regime_label": "risk_on_high_vol",
        "prior_regime_label": None,
        "transitioned": False,
        "vol_level": "normal",
        "term_structure": "contango",
        "breadth_band": "expanding",
        "vix_spot": "18.00",
        "vvix_spot": "85.00",
        "es_level": "5000.00",
        "vix_term_slope": "1.5000",
        "breadth_ratio": "1.20",
        "rv_20d": "0.1500",
        "rv_60d": "0.1800",
        "spx_1min_return": "0.000100",
        "news_sentiment": "0.10",
        "is_stressed_intraday": False,
        "regime_override": None,
        "effective_sizing_scalar": "1.00",
        "halt_zero_dte": False,
        "allocation_overrides": {},
        "stress_reason": None,
    }
    redis = MagicMock()
    redis.set_with_ttl = AsyncMock(return_value=None)

    writer = RedisContextWriter(schema_loader=SchemaLoader(), ttl_s=42)
    await writer.write(redis, payload)

    args, kwargs = redis.set_with_ttl.call_args
    # Either positional or kw — be liberal here.
    ttl = kwargs.get("ttl_s") if "ttl_s" in kwargs else args[2]
    assert ttl == 42


# ---------------------------------------------------------------------------
# Trace_id propagation (G-006) — same UUID across classify, persist, fan-out.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trace_id_propagates_across_persist_redis_outbox(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    mock_pool: MagicMock,
    mock_redis_client: MagicMock,
) -> None:
    """The trace_id stamped on the snapshot must be identical across:

    * the JSON payload returned by ``classify_and_emit``,
    * the Redis ``context:current`` value,
    * the persisted ``payload_json`` column,
    * every outbox ``publish`` call's ``trace_id`` kwarg.
    """
    payload = await regime_agent.classify_and_emit()
    expected_trace = payload["trace_id"]

    # 1. Redis-written value.
    redis_decoded = _last_redis_payload(mock_redis_client)
    assert redis_decoded["trace_id"] == expected_trace

    # 2. Persisted payload_json column (last positional arg of execute()).
    conn = mock_pool._test_conn
    args = conn.execute.call_args.args
    persisted = json.loads(args[-1])
    assert persisted["trace_id"] == expected_trace

    # 3. Every outbox publish call uses the same trace_id (as UUID).
    for call in mock_outbox.publish.await_args_list:
        published_trace = call.kwargs["trace_id"]
        assert str(published_trace) == expected_trace


@pytest.mark.asyncio
async def test_each_tick_uses_fresh_trace_id(
    regime_agent: RegimeAgent,
) -> None:
    """Two consecutive ticks produce two different trace_ids."""
    base = datetime.datetime(2026, 5, 4, 14, 0, tzinfo=UTC)
    p1 = await regime_agent.classify_and_emit(now=base)
    p2 = await regime_agent.classify_and_emit(now=base + datetime.timedelta(minutes=1))
    assert p1["trace_id"] != p2["trace_id"]


@pytest.mark.asyncio
async def test_persist_uses_trace_id_in_dedicated_column(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
) -> None:
    """The trace_id column (24th positional arg in the params tuple, see
    agent._persist_snapshot) carries the same UUID as the JSON payload.

    This is the column that powers ``idx_regime_snapshots_trace`` for
    forensic lookups."""
    payload = await regime_agent.classify_and_emit()
    conn = mock_pool._test_conn
    args = conn.execute.call_args.args
    # args[0] is the SQL string, args[1..N] are the bound params.
    # The trace_id parameter is the 23rd VALUES placeholder ($23).
    # That means args[23] in zero-indexed positional space.
    _sql, *params = args
    # Cross-check against the `trace_id` field in the payload_json (last param).
    persisted = json.loads(params[-1])
    # The dedicated trace_id column must equal the JSON.
    assert persisted["trace_id"] == payload["trace_id"]
    # Find the trace_id parameter — it's the str matching payload["trace_id"].
    assert payload["trace_id"] in [p for p in params if isinstance(p, str)]


# ---------------------------------------------------------------------------
# Idempotency: same features + same prior label → no spurious change emit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_replay_same_label_emits_no_extra_changes(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """Calling classify_and_emit with the same features twice (after a
    flip) does not produce a second regime_change."""
    regime_agent.set_prior_label_for_testing(RegimeLabel.risk_on_low_vol)
    regime_agent.set_feature_provider_for_testing(static_provider(**_crisis_features()))
    await regime_agent.classify_and_emit()
    after_first = _change_count(mock_outbox)
    assert after_first == len(DOWNSTREAM_AGENTS)

    # Replay — the agent's prior_label has rolled forward to crisis, so a
    # second tick with crisis features must NOT emit any new change.
    await regime_agent.classify_and_emit()
    after_replay = _change_count(mock_outbox)
    assert after_replay == after_first


@pytest.mark.asyncio
async def test_explicit_features_argument_does_not_call_provider(
    regime_agent: RegimeAgent,
    static_provider: Callable[..., StaticFeatureProvider],
) -> None:
    """Passing `features=...` must short-circuit the provider — the
    provider's ``snapshot()`` must NOT be invoked. (Existing test only
    checked Redis was hit; this test asserts the provider was untouched.)"""
    provider = static_provider()
    provider.snapshot = AsyncMock(  # type: ignore[method-assign]
        side_effect=AssertionError("provider must not be called")
    )
    regime_agent.set_feature_provider_for_testing(provider)

    f = RegimeFeatures(vix_spot=12.0, vix_term_slope=2.0, breadth_ratio=1.2)
    await regime_agent.classify_and_emit(features=f)

    provider.snapshot.assert_not_awaited()


# ---------------------------------------------------------------------------
# Persisted SQL parameter ordering — locks down the INSERT contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persist_sql_includes_all_25_value_placeholders(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
) -> None:
    """The ON CONFLICT INSERT uses 25 positional placeholders ($1..$25).

    A schema drift in agent._persist_snapshot would change this count and
    silently break Postgres. Test catches that immediately."""
    await regime_agent.classify_and_emit()
    conn = mock_pool._test_conn
    sql, *params = conn.execute.call_args.args
    # Count placeholders.
    assert "$25" in sql, "expected 25 positional placeholders"
    assert "$26" not in sql, "found unexpected $26 placeholder"
    # 25 bound parameters were supplied.
    assert len(params) == 25, f"expected 25 params, got {len(params)}"


@pytest.mark.asyncio
async def test_persist_passes_payload_json_as_json_string(
    regime_agent: RegimeAgent,
    mock_pool: MagicMock,
) -> None:
    """The last parameter is ``json.dumps(payload)`` — a string that
    decodes to the dict the writer also serialised."""
    payload = await regime_agent.classify_and_emit()
    conn = mock_pool._test_conn
    args = conn.execute.call_args.args
    last_param = args[-1]
    assert isinstance(last_param, str)
    decoded = json.loads(last_param)
    # The persisted snapshot must echo the in-memory payload's regime_label.
    assert decoded["regime_label"] == payload["regime_label"]
    assert decoded["trace_id"] == payload["trace_id"]


@pytest.mark.asyncio
async def test_outbox_context_messages_include_dedup_keys_per_agent(
    regime_agent: RegimeAgent,
    mock_outbox: MagicMock,
) -> None:
    """Each downstream gets a unique ``regime_context`` dedup_key."""
    await regime_agent.classify_and_emit()
    context_calls = [
        c
        for c in mock_outbox.publish.await_args_list
        if c.kwargs["message_type"] == "regime_context"
    ]
    keys = [c.kwargs["dedup_key"] for c in context_calls]
    assert len(keys) == len(DOWNSTREAM_AGENTS)
    assert len(set(keys)) == len(DOWNSTREAM_AGENTS), "dedup keys must be unique"
    # Format check.
    for k in keys:
        assert k.startswith("regime_context:"), f"unexpected dedup key {k}"
