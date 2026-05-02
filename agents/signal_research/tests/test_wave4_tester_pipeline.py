"""Wave-4 Tester — end-to-end + schema-conformance + trace-id propagation.

Additive only: this file does NOT modify any existing source or test.

Audit findings driving these tests
----------------------------------
- The existing ``test_emitted_payload_validates_against_v1_schema`` only
  validates the OUTBOX payload. The DB row's ``payload_json`` and the
  Redis pub/sub payload are not separately validated.
- The existing ``test_sleeve_request_propagates_trace_id`` proves the
  FindingRecord carries the trace_id, but does not chain through to the
  outbox kwargs and to the persisted ``$2 trace_id`` parameter.
- The existing ``test_sleeve_request_publish_failure_does_not_block_persist``
  fails ALL three consumer publishes; nothing exercises the
  per-consumer independence guarantee.
- No existing test exercises the Redis pub/sub fast-path payload.

What this file adds (counted in §8 of the memo)
-----------------------------------------------
1. ``TestSchemaConformanceFanOut`` — every payload at every fan-out path
   (3 outbox calls + 1 Redis publish + persisted JSONB) validates against
   ``signal_research_finding.v1.json``.
2. ``TestTraceIdEndToEnd`` — same trace_id appears on the FindingRecord,
   on every outbox publish kwarg, on the persisted ``$2 trace_id`` arg,
   and inside the ``payload_json`` JSONB blob (parsed back).
3. ``TestPerConsumerIndependence`` — failure of ONE consumer does not
   prevent the other two from being attempted.
4. ``TestReplayDbIdempotency`` — UPSERT against an in-memory SQLite DB
   creates exactly one row when the same record is inserted twice.
5. ``TestRedisFastPath`` — the agent publishes to ``events.signal_research_finding``
   exactly once per finding emitted.
6. ``TestNotesAndProvenanceRoundTrip`` — request_id / hypothesis_id / notes
   round-trip through the wire payload AND through the persisted
   payload_json blob.
7. ``TestMissingPayloadFields`` — the schema rejects payloads missing any
   required field (negative test against the validator).
"""

from __future__ import annotations

import datetime
import json
import sqlite3
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import jsonschema
import pytest
from signal_research import findings_persistence
from signal_research.agent import SignalResearchAgent
from signal_research.findings_persistence import (
    FindingRecord,
    dedup_key_for,
    to_wire_payload,
)
from signal_research.harnesses import HarnessResult
from signal_research.policies import (
    ConfidenceTier,
    RecommendedStatus,
)

UTC = datetime.UTC

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_raw_schema() -> dict[str, Any]:
    """Load the raw JSON schema dict for direct ``jsonschema.validate`` calls."""
    import pathlib

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    schema_path = (
        repo_root
        / "libs"
        / "optionsr_agent"
        / "src"
        / "optionsr_agent"
        / "schemas"
        / "signal_research_finding.v1.json"
    )
    return json.loads(schema_path.read_text(encoding="utf-8"))


_SCHEMA = _load_raw_schema()


def _make_record(**overrides: Any) -> FindingRecord:
    base_result = HarnessResult(
        n_trades=120,
        win_rate=0.55,
        avg_R=0.42,
        sharpe=1.20,
        max_dd=0.18,
        kelly_fraction=0.30,
        deflated_sharpe=1.00,
        pbo=0.20,
        harness_id="walk_forward.v1",
    )
    base = {
        "finding_id": uuid.uuid4(),
        "trace_id": uuid.uuid4(),
        "emitted_at": datetime.datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC),
        "sleeve_id": "A",
        "strategy_id": "A.ema_stack.v3",
        "regime_filter": "risk_on_low_vol",
        "lookback_days": 252,
        "result": base_result,
        "confidence_tier": ConfidenceTier.TIER_3,
        "recommended_status": RecommendedStatus.live,
        "harness_id": "walk_forward.v1",
        "request_id": None,
        "hypothesis_id": None,
        "notes": None,
    }
    base.update(overrides)
    return FindingRecord(**base)


# ---------------------------------------------------------------------------
# §1. Schema conformance across every fan-out path
# ---------------------------------------------------------------------------


class TestSchemaConformanceFanOut:
    """Every outbound payload validates against signal_research_finding.v1."""

    @pytest.mark.asyncio
    async def test_outbox_payloads_validate_via_jsonschema(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
    ) -> None:
        """Use ``jsonschema.validate`` directly (per task spec)."""
        payload = sleeve_research_request_factory(suggested_lookbacks=[63, 126, 252])
        await signal_research_agent.process_sleeve_research_request(payload)
        assert mock_outbox.publish.await_count == 9  # 3 lookbacks x 3 consumers
        for call in mock_outbox.publish.await_args_list:
            jsonschema.validate(instance=call.kwargs["payload"], schema=_SCHEMA)

    @pytest.mark.asyncio
    async def test_persisted_payload_json_validates_against_schema(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_pool: MagicMock,
    ) -> None:
        """The JSONB blob written to Postgres also validates."""
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        conn = await mock_pool.acquire().__aenter__()
        # The last positional argument to fetchrow is payload_json (str)
        args = conn.fetchrow.await_args.args
        payload_json_str = args[24]
        parsed = json.loads(payload_json_str)
        jsonschema.validate(instance=parsed, schema=_SCHEMA)

    @pytest.mark.asyncio
    async def test_redis_fanout_payload_validates_against_schema(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_redis_client: MagicMock,
    ) -> None:
        """The Redis fast-path publish payload also validates."""
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        # Redis publish is called once per finding emitted (not per consumer).
        assert mock_redis_client.publish.await_count == 1
        published = mock_redis_client.publish.await_args_list[0]
        # publish(_CH_FINDING, payload) — payload is the second positional arg
        published_payload = published.args[1]
        jsonschema.validate(instance=published_payload, schema=_SCHEMA)

    @pytest.mark.asyncio
    async def test_every_lookback_yields_validating_payload(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
    ) -> None:
        """Sweep many lookbacks; every emitted payload must validate."""
        payload = sleeve_research_request_factory(suggested_lookbacks=[21, 63, 126, 252, 504, 1260])
        await signal_research_agent.process_sleeve_research_request(payload)
        for call in mock_outbox.publish.await_args_list:
            jsonschema.validate(instance=call.kwargs["payload"], schema=_SCHEMA)

    def test_to_wire_payload_validates_for_all_tier_status_combinations(self) -> None:
        """16 (tier x status) combinations are all valid wire shapes."""
        for tier in ConfidenceTier:
            for status in RecommendedStatus:
                rec = _make_record(confidence_tier=tier, recommended_status=status)
                payload = to_wire_payload(rec)
                jsonschema.validate(instance=payload, schema=_SCHEMA)


# ---------------------------------------------------------------------------
# §2. Trace-id propagation end-to-end
# ---------------------------------------------------------------------------


class TestTraceIdEndToEnd:
    """trace_id flows: inbound payload → record → outbox → DB row → JSON blob."""

    @pytest.mark.asyncio
    async def test_inbound_trace_propagates_to_record(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
    ) -> None:
        explicit = uuid.uuid4()
        payload = sleeve_research_request_factory(trace_id=str(explicit), suggested_lookbacks=[252])
        findings = await signal_research_agent.process_sleeve_research_request(payload)
        assert findings[0].trace_id == explicit

    @pytest.mark.asyncio
    async def test_inbound_trace_propagates_to_every_outbox_publish(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
    ) -> None:
        explicit = uuid.uuid4()
        payload = sleeve_research_request_factory(trace_id=str(explicit), suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        for call in mock_outbox.publish.await_args_list:
            assert call.kwargs["trace_id"] == explicit
            assert call.kwargs["payload"]["trace_id"] == str(explicit)

    @pytest.mark.asyncio
    async def test_inbound_trace_propagates_into_db_param_2(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_pool: MagicMock,
    ) -> None:
        """Persistence binds trace_id as $2 (verified by inspecting fetchrow args)."""
        explicit = uuid.uuid4()
        payload = sleeve_research_request_factory(trace_id=str(explicit), suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        conn = await mock_pool.acquire().__aenter__()
        args = conn.fetchrow.await_args.args
        # args[0] = SQL, args[1] = $1 = finding_id, args[2] = $2 = trace_id
        assert args[2] == explicit

    @pytest.mark.asyncio
    async def test_trace_id_inside_payload_json_blob(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_pool: MagicMock,
    ) -> None:
        """The persisted JSONB blob carries the trace_id verbatim."""
        explicit = uuid.uuid4()
        payload = sleeve_research_request_factory(trace_id=str(explicit), suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        conn = await mock_pool.acquire().__aenter__()
        payload_json_str = conn.fetchrow.await_args.args[24]
        parsed = json.loads(payload_json_str)
        assert parsed["trace_id"] == str(explicit)

    @pytest.mark.asyncio
    async def test_synthetic_trace_id_propagates_consistently(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
        mock_pool: MagicMock,
    ) -> None:
        """When trace_id is malformed, the synthesised UUID is used everywhere.

        After F-H-02 the inbound boundary now drops payloads where
        ``trace_id`` is null (schema requires the field). The synthetic
        path is reached when the field is present-but-malformed (e.g. a
        non-UUID string from a lazier upstream); in that case all three
        consumers must observe the same synthesised UUID.
        """
        payload = sleeve_research_request_factory(trace_id="not-a-uuid", suggested_lookbacks=[252])
        findings = await signal_research_agent.process_sleeve_research_request(payload)
        synthetic = findings[0].trace_id
        # All three outbox publishes carry the same synthetic trace.
        for call in mock_outbox.publish.await_args_list:
            assert call.kwargs["trace_id"] == synthetic
        conn = await mock_pool.acquire().__aenter__()
        args = conn.fetchrow.await_args.args
        assert args[2] == synthetic

    @pytest.mark.asyncio
    async def test_distinct_findings_share_one_trace_id(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
    ) -> None:
        """All N findings from one request share the inbound trace_id."""
        explicit = uuid.uuid4()
        payload = sleeve_research_request_factory(
            trace_id=str(explicit), suggested_lookbacks=[63, 126, 252]
        )
        findings = await signal_research_agent.process_sleeve_research_request(payload)
        assert {f.trace_id for f in findings} == {explicit}
        # And the publishes all carry the same trace_id too.
        traces = {call.kwargs["trace_id"] for call in mock_outbox.publish.await_args_list}
        assert traces == {explicit}


# ---------------------------------------------------------------------------
# §3. Per-consumer outbox failure independence
# ---------------------------------------------------------------------------


class TestPerConsumerIndependence:
    """If one consumer's publish raises, the others still complete."""

    @pytest.mark.asyncio
    async def test_one_consumer_failure_does_not_block_other_consumers(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
    ) -> None:
        """Hypothesis-only failure: monitor + orchestrator publishes still attempted."""

        async def _publish(**kwargs: Any) -> int:
            if kwargs.get("agent_to") == "hypothesis":
                raise RuntimeError("simulated hypothesis outbox down")
            return 42

        mock_outbox.publish = AsyncMock(side_effect=_publish)
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        # All three were attempted (1 call per consumer).
        consumers_attempted = [
            call.kwargs["agent_to"] for call in mock_outbox.publish.await_args_list
        ]
        assert sorted(consumers_attempted) == ["hypothesis", "monitor", "orchestrator"]

    @pytest.mark.asyncio
    async def test_one_consumer_failure_does_not_silently_drop_finding(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
        mock_pool: MagicMock,
    ) -> None:
        """A failed consumer publish must still result in a DB row (audit-grade)."""

        async def _publish(**kwargs: Any) -> int:
            if kwargs.get("agent_to") == "monitor":
                raise RuntimeError("monitor outbox down")
            return 42

        mock_outbox.publish = AsyncMock(side_effect=_publish)
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        conn = await mock_pool.acquire().__aenter__()
        assert conn.fetchrow.await_count == 1


# ---------------------------------------------------------------------------
# §4. DB-level replay idempotency (real SQLite UNIQUE constraint)
# ---------------------------------------------------------------------------


class TestReplayDbIdempotency:
    """Insert same finding twice → SQLite UNIQUE collapses to 1 row."""

    @pytest.fixture()
    def sqlite_with_findings_table(self, tmp_path) -> sqlite3.Connection:
        """In-memory SQLite mirroring the migration 0007 UNIQUE constraint."""
        conn = sqlite3.connect(":memory:")
        conn.execute(
            """
            CREATE TABLE signal_research_findings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                finding_id TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                schema_version INTEGER NOT NULL DEFAULT 1,
                emitted_at TEXT NOT NULL,
                sleeve_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                regime_filter TEXT NOT NULL,
                lookback_days INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE (sleeve_id, strategy_id, lookback_days, regime_filter, emitted_at)
            )
            """
        )
        conn.commit()
        return conn

    def test_insert_same_finding_twice_results_in_one_row(
        self, sqlite_with_findings_table: sqlite3.Connection
    ) -> None:
        record = _make_record()
        payload = to_wire_payload(record)
        sql = """
        INSERT OR IGNORE INTO signal_research_findings
            (finding_id, trace_id, emitted_at, sleeve_id, strategy_id,
             regime_filter, lookback_days, payload_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """
        for _ in range(2):
            sqlite_with_findings_table.execute(
                sql,
                (
                    str(record.finding_id),
                    str(record.trace_id),
                    record.emitted_at.isoformat(),
                    record.sleeve_id,
                    record.strategy_id,
                    record.regime_filter,
                    record.lookback_days,
                    json.dumps(payload),
                ),
            )
        sqlite_with_findings_table.commit()
        cursor = sqlite_with_findings_table.execute("SELECT COUNT(*) FROM signal_research_findings")
        assert cursor.fetchone()[0] == 1

    def test_distinct_lookback_does_not_collapse(
        self, sqlite_with_findings_table: sqlite3.Connection
    ) -> None:
        """Same sleeve/strategy/regime/emitted_at but different lookbacks → 2 rows."""
        sql = """
        INSERT OR IGNORE INTO signal_research_findings
            (finding_id, trace_id, emitted_at, sleeve_id, strategy_id,
             regime_filter, lookback_days, payload_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """
        for lookback in (126, 252):
            rec = _make_record(lookback_days=lookback)
            payload = to_wire_payload(rec)
            sqlite_with_findings_table.execute(
                sql,
                (
                    str(rec.finding_id),
                    str(rec.trace_id),
                    rec.emitted_at.isoformat(),
                    rec.sleeve_id,
                    rec.strategy_id,
                    rec.regime_filter,
                    rec.lookback_days,
                    json.dumps(payload),
                ),
            )
        sqlite_with_findings_table.commit()
        cursor = sqlite_with_findings_table.execute("SELECT COUNT(*) FROM signal_research_findings")
        assert cursor.fetchone()[0] == 2

    def test_distinct_regime_filter_does_not_collapse(
        self, sqlite_with_findings_table: sqlite3.Connection
    ) -> None:
        sql = """
        INSERT OR IGNORE INTO signal_research_findings
            (finding_id, trace_id, emitted_at, sleeve_id, strategy_id,
             regime_filter, lookback_days, payload_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """
        for regime in ("risk_on_low_vol", "risk_off"):
            rec = _make_record(regime_filter=regime)
            payload = to_wire_payload(rec)
            sqlite_with_findings_table.execute(
                sql,
                (
                    str(rec.finding_id),
                    str(rec.trace_id),
                    rec.emitted_at.isoformat(),
                    rec.sleeve_id,
                    rec.strategy_id,
                    rec.regime_filter,
                    rec.lookback_days,
                    json.dumps(payload),
                ),
            )
        sqlite_with_findings_table.commit()
        cursor = sqlite_with_findings_table.execute("SELECT COUNT(*) FROM signal_research_findings")
        assert cursor.fetchone()[0] == 2

    def test_dedup_key_uniquely_partitions_replay_tuple(self) -> None:
        """The dedup key string is unique per replay tuple — no collisions."""
        keys = set()
        seen = 0
        for sleeve in ("A", "B3"):
            for strategy in ("s1", "s2"):
                for lookback in (63, 252):
                    for regime in ("risk_on", "risk_off"):
                        rec = _make_record(
                            sleeve_id=sleeve,
                            strategy_id=strategy,
                            lookback_days=lookback,
                            regime_filter=regime,
                        )
                        keys.add(dedup_key_for(rec))
                        seen += 1
        assert len(keys) == seen


# ---------------------------------------------------------------------------
# §5. Redis fast-path publishing
# ---------------------------------------------------------------------------


class TestRedisFastPath:
    """Redis pub/sub fan-out is best-effort but is exercised exactly once per
    finding (independent of consumer count)."""

    @pytest.mark.asyncio
    async def test_redis_publish_called_once_per_finding(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_redis_client: MagicMock,
    ) -> None:
        payload = sleeve_research_request_factory(suggested_lookbacks=[63, 126, 252])
        await signal_research_agent.process_sleeve_research_request(payload)
        # 3 lookbacks → 3 distinct findings → 3 Redis publishes.
        assert mock_redis_client.publish.await_count == 3

    @pytest.mark.asyncio
    async def test_redis_publish_uses_finding_channel(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_redis_client: MagicMock,
    ) -> None:
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        channels = {call.args[0] for call in mock_redis_client.publish.await_args_list}
        assert channels == {"events.signal_research_finding"}

    @pytest.mark.asyncio
    async def test_redis_failure_does_not_block_persist_or_outbox(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_redis_client: MagicMock,
        mock_outbox: MagicMock,
        mock_pool: MagicMock,
    ) -> None:
        """Redis fast-path is best-effort — failure must be swallowed."""
        mock_redis_client.publish.side_effect = RuntimeError("redis dead")
        payload = sleeve_research_request_factory(suggested_lookbacks=[252])
        await signal_research_agent.process_sleeve_research_request(payload)
        # DB persist still happened.
        conn = await mock_pool.acquire().__aenter__()
        assert conn.fetchrow.await_count == 1
        # Outbox publish still happened to all three consumers.
        assert mock_outbox.publish.await_count == 3


# ---------------------------------------------------------------------------
# §6. Provenance round-trip
# ---------------------------------------------------------------------------


class TestNotesAndProvenanceRoundTrip:
    """request_id, hypothesis_id, notes flow through wire + DB."""

    @pytest.mark.asyncio
    async def test_provenance_in_wire_payload(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_outbox: MagicMock,
    ) -> None:
        rid = str(uuid.uuid4())
        hid = "candidate-42"
        payload = sleeve_research_request_factory(
            request_id=rid,
            candidate_signal_id=hid,
            summary="ablation study",
            suggested_lookbacks=[252],
        )
        await signal_research_agent.process_sleeve_research_request(payload)
        out = mock_outbox.publish.await_args_list[0].kwargs["payload"]
        assert out["request_id"] == rid
        assert out["hypothesis_id"] == hid
        assert out["notes"] == "ablation study"

    @pytest.mark.asyncio
    async def test_provenance_in_persisted_payload_json(
        self,
        signal_research_agent: SignalResearchAgent,
        sleeve_research_request_factory,
        mock_pool: MagicMock,
    ) -> None:
        rid = str(uuid.uuid4())
        hid = "candidate-99"
        payload = sleeve_research_request_factory(
            request_id=rid,
            candidate_signal_id=hid,
            summary="round-trip provenance",
            suggested_lookbacks=[252],
        )
        await signal_research_agent.process_sleeve_research_request(payload)
        conn = await mock_pool.acquire().__aenter__()
        payload_json_str = conn.fetchrow.await_args.args[24]
        parsed = json.loads(payload_json_str)
        assert parsed["request_id"] == rid
        assert parsed["hypothesis_id"] == hid
        assert parsed["notes"] == "round-trip provenance"


# ---------------------------------------------------------------------------
# §7. Schema-validator negative tests
# ---------------------------------------------------------------------------


class TestSchemaRejectsMalformed:
    """Negative tests: invalid payloads must be rejected by the validator."""

    def _good_payload(self) -> dict[str, Any]:
        return to_wire_payload(_make_record())

    def test_missing_required_field_rejected(self) -> None:
        payload = self._good_payload()
        del payload["sleeve_id"]
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=payload, schema=_SCHEMA)

    def test_wrong_tier_value_rejected(self) -> None:
        payload = self._good_payload()
        payload["confidence_tier"] = "TIER_5"  # not in enum
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=payload, schema=_SCHEMA)

    def test_wrong_recommended_status_rejected(self) -> None:
        payload = self._good_payload()
        payload["recommended_status"] = "PROD"  # not in enum
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=payload, schema=_SCHEMA)

    def test_kelly_above_one_rejected(self) -> None:
        payload = self._good_payload()
        payload["kelly_fraction"] = 1.5
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=payload, schema=_SCHEMA)

    def test_win_rate_above_one_rejected(self) -> None:
        payload = self._good_payload()
        payload["win_rate"] = 1.7
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=payload, schema=_SCHEMA)

    def test_max_dd_below_zero_rejected(self) -> None:
        payload = self._good_payload()
        payload["max_dd"] = -0.05
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=payload, schema=_SCHEMA)

    def test_invalid_uuid_trace_id_rejected_with_format_checker(self) -> None:
        """With a format-aware validator the bad UUID is rejected.

        Note: ``jsonschema.validate`` skips format validation by default;
        we explicitly opt in here to pin the documented schema intent.
        """
        payload = self._good_payload()
        payload["trace_id"] = "not-a-uuid"
        validator_cls = jsonschema.validators.validator_for(_SCHEMA)
        validator = validator_cls(_SCHEMA, format_checker=jsonschema.FormatChecker())
        with pytest.raises(jsonschema.ValidationError):
            validator.validate(payload)

    def test_lookback_zero_rejected(self) -> None:
        payload = self._good_payload()
        payload["lookback_days"] = 0
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=payload, schema=_SCHEMA)

    def test_unknown_field_rejected(self) -> None:
        """additionalProperties=False is enforced."""
        payload = self._good_payload()
        payload["unexpected_extra_field"] = "boom"
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=payload, schema=_SCHEMA)


# ---------------------------------------------------------------------------
# §8. Persistence — direct unit-level coverage of unverified contracts
# ---------------------------------------------------------------------------


class TestPersistenceContractCoverage:
    """Tighten the existing ``test_persist_*`` contracts."""

    @pytest.mark.asyncio
    async def test_persist_param_3_is_schema_version_one(self, mock_pool: MagicMock) -> None:
        """$3 schema_version is hard-coded to 1 (matches schema enum)."""
        record = _make_record()
        await findings_persistence.persist(mock_pool, record)
        conn = await mock_pool.acquire().__aenter__()
        args = conn.fetchrow.await_args.args
        # $3 → index 3 (after SQL string in args[0])
        assert args[3] == 1

    @pytest.mark.asyncio
    async def test_persist_emits_replay_unique_columns_in_order(self, mock_pool: MagicMock) -> None:
        """Replay-tuple columns sit in the documented positions $5..$8 + $4."""
        record = _make_record(
            sleeve_id="MR",
            strategy_id="MR.alpha.v2",
            regime_filter="crisis",
            lookback_days=63,
        )
        await findings_persistence.persist(mock_pool, record)
        conn = await mock_pool.acquire().__aenter__()
        args = conn.fetchrow.await_args.args
        # $4 emitted_at, $5 sleeve_id, $6 strategy_id, $7 regime_filter, $8 lookback_days
        assert args[4] == record.emitted_at
        assert args[5] == "MR"
        assert args[6] == "MR.alpha.v2"
        assert args[7] == "crisis"
        assert args[8] == 63

    @pytest.mark.asyncio
    async def test_persist_kelly_tier_for_each_confidence_tier(self, mock_pool: MagicMock) -> None:
        """All four TIER_N → kelly_tier name mappings round-trip through persist."""
        from signal_research.policies import TIER_TO_KELLY_NAME

        for tier in ConfidenceTier:
            record = _make_record(confidence_tier=tier)
            await findings_persistence.persist(mock_pool, record)
            conn = await mock_pool.acquire().__aenter__()
            args = conn.fetchrow.await_args.args
            assert args[15] == TIER_TO_KELLY_NAME[tier.value]

    def test_dedup_key_includes_consumer_suffix_only_at_outbox_layer(self) -> None:
        """The base dedup key MUST NOT include a consumer suffix.

        The agent suffixes ``:to_<consumer>`` per outbox row, but the base
        key (which mirrors the DB UNIQUE constraint) is consumer-agnostic.
        """
        record = _make_record()
        key = dedup_key_for(record)
        assert ":to_" not in key

    def test_dedup_key_starts_with_finding_prefix(self) -> None:
        """Documented dedup-key prefix is ``finding|`` (Wave-4 F-H-01 fix).

        Original prefix was ``finding:`` with colon separators; the F-H-01
        fix moved to a pipe-delimited key with a stable prefix because
        UUIDs (used for the request_id discriminator) contain colons.
        """
        record = _make_record()
        assert dedup_key_for(record).startswith("finding|")
