"""Findings persister — durable INSERT into ``signal_research_findings``.

§2.4: every emitted ``signal_research_finding`` is durably persisted with
``ON CONFLICT (dedup_key) DO NOTHING`` so a replay is idempotent at the
storage layer. The matching outbox publish carries the same
``dedup_key`` so the messaging layer is idempotent too.

Wave-4 F-H-01 fix: the original UNIQUE constraint on
``(sleeve_id, strategy_id, lookback_days, regime_filter, emitted_at)``
included the wallclock ``emitted_at`` and therefore made every retry
*different*. Migration 0010 adds a deterministic ``dedup_key`` column
rendered from inbound stable identifiers (``request_id`` when present,
otherwise a SHA-256 hash of the regime/evidence tuple).

Two durable side-effects per finding:

1. INSERT into ``signal_research_findings`` (this module).
2. PUBLISH ``signal_research_finding`` to Hypothesis, Monitor, and
   Orchestrator via the agent's :class:`OutboxClient`.  Performed by
   :class:`signal_research.agent.SignalResearchAgent`; this module only
   renders the wire payload + persists.

Mirrors the Wave-3 ``no_trade_ledger`` pattern.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

import asyncpg  # type: ignore[import-untyped,unused-ignore]

from signal_research.harnesses import HarnessResult
from signal_research.policies import (
    TIER_TO_KELLY_NAME,
    ConfidenceTier,
    RecommendedStatus,
)

logger = logging.getLogger(__name__)


# UPSERT statement — see :file:`0007_signal_research_findings.py` for the
# initial DDL and :file:`0010_signal_research_findings_unique_fix.py`
# for the Wave-4 F-H-01 replay-idempotency fix. The UNIQUE constraint
# now lives on the deterministic ``dedup_key`` column.
INSERT_FINDING_SQL = """
INSERT INTO signal_research_findings (
    finding_id, trace_id, schema_version, emitted_at,
    sleeve_id, strategy_id, regime_filter, lookback_days,
    n_trades, win_rate, avg_r, sharpe, max_dd,
    kelly_fraction, kelly_tier, confidence_tier, recommended_status,
    harness_id, request_id, hypothesis_id, notes,
    deflated_sharpe, pbo, payload_json, dedup_key
) VALUES (
    $1, $2, $3, $4,
    $5, $6, $7, $8,
    $9, $10, $11, $12, $13,
    $14, $15, $16, $17,
    $18, $19, $20, $21,
    $22, $23, $24::jsonb, $25
)
ON CONFLICT (dedup_key)
DO NOTHING
RETURNING finding_id
"""


@dataclass(frozen=True)
class FindingRecord:
    """All fields needed to render and persist a finding.

    Attributes:
        finding_id: Pre-generated UUID4 (primary key).
        trace_id: Inherited from inbound regime_context /
            sleeve_research_request / signal_library_update message.
        emitted_at: UTC timestamp at which the finding was emitted.
        sleeve_id: Sleeve identifier.
        strategy_id: Stable strategy identifier within the sleeve.
        regime_filter: Regime tuple/string the strategy was conditioned
            on (``"unconditional"`` if none).
        lookback_days: Trailing trading-day window the harness analysed.
        result: The harness output dataclass.
        confidence_tier: Lock-12 tier classification.
        recommended_status: Lifecycle hint.
        harness_id: Identifier of the harness that produced this finding.
        request_id: Optional originating ``sleeve_research_request.id``.
        hypothesis_id: Optional originating ``hypothesis_id``.
        notes: Optional human-readable notes.
    """

    finding_id: uuid.UUID
    trace_id: uuid.UUID
    emitted_at: datetime.datetime
    sleeve_id: str
    strategy_id: str
    regime_filter: str
    lookback_days: int
    result: HarnessResult
    confidence_tier: ConfidenceTier
    recommended_status: RecommendedStatus
    harness_id: str
    request_id: str | None = None
    hypothesis_id: str | None = None
    notes: str | None = None
    # Wave-4 F-H-01: a deterministic discriminator that survives
    # replays. Falls back to a SHA-256 of the strategy/regime/evidence
    # tuple when no upstream request_id is available.
    evidence_digest: str | None = None


def to_wire_payload(record: FindingRecord) -> dict[str, Any]:
    """Render the wire-format ``signal_research_finding`` payload.

    Conforms to :file:`signal_research_finding.v1.json`.
    """
    payload: dict[str, Any] = {
        "trace_id": str(record.trace_id),
        "schema_version": 1,
        "emitted_at": record.emitted_at.isoformat(),
        "finding_id": str(record.finding_id),
        "sleeve_id": record.sleeve_id,
        "strategy_id": record.strategy_id,
        "regime_filter": record.regime_filter,
        "lookback_days": record.lookback_days,
        "n_trades": record.result.n_trades,
        "win_rate": record.result.win_rate,
        "avg_R": record.result.avg_R,
        "sharpe": record.result.sharpe,
        "max_dd": record.result.max_dd,
        "kelly_fraction": record.result.kelly_fraction,
        "confidence_tier": record.confidence_tier.value,
        "recommended_status": record.recommended_status.value,
        "harness_id": record.harness_id,
        "request_id": record.request_id,
        "hypothesis_id": record.hypothesis_id,
        "notes": record.notes,
        "deflated_sharpe": record.result.deflated_sharpe,
        "pbo": record.result.pbo,
    }
    return payload


def compute_evidence_digest(
    *,
    sleeve_id: str,
    strategy_id: str,
    lookback_days: int,
    regime_filter: str,
    evidence: str,
) -> str:
    """Return a SHA-256 hex digest over the deterministic input tuple.

    Used as a fallback discriminator when no upstream ``request_id`` is
    available so the dedup tuple stays stable across replays.
    """
    h = hashlib.sha256()
    h.update(sleeve_id.encode("utf-8"))
    h.update(b"|")
    h.update(strategy_id.encode("utf-8"))
    h.update(b"|")
    h.update(str(lookback_days).encode("utf-8"))
    h.update(b"|")
    h.update(regime_filter.encode("utf-8"))
    h.update(b"|")
    h.update(evidence.encode("utf-8"))
    return h.hexdigest()


def dedup_key_for(record: FindingRecord) -> str:
    """Return the outbox dedup key for *record*.

    Wave-4 F-H-01 fix: the dedup key is now deterministic across replays
    of the same logical request. We pin on the inbound ``request_id``
    when present (always set when the agent is driven by a
    ``sleeve_research_request``) and fall back to the
    ``evidence_digest`` SHA-256 when not.

    The same string is written into ``signal_research_findings.dedup_key``
    so the storage layer and the outbox layer collapse duplicates onto
    the same row.
    """
    discriminator = record.request_id or record.evidence_digest or str(record.finding_id)
    return (
        "finding|"
        f"{record.sleeve_id}|{record.strategy_id}|"
        f"{record.lookback_days}|{record.regime_filter}|"
        f"{discriminator}"
    )


async def persist(
    pool: asyncpg.Pool,
    record: FindingRecord,
) -> uuid.UUID | None:
    """Insert *record* into ``signal_research_findings``.

    The INSERT is idempotent on
    ``(sleeve_id, strategy_id, lookback_days, regime_filter, emitted_at)``
    — replays from a crash recovery do not produce duplicate rows.

    Args:
        pool: asyncpg pool.
        record: Finding to persist.

    Returns:
        The inserted ``finding_id`` UUID, or None if the row was a
        duplicate (collapsed onto the existing row).
    """
    payload_json = json.dumps(to_wire_payload(record), default=str)
    kelly_tier_name = TIER_TO_KELLY_NAME[record.confidence_tier.value]
    dedup_key = dedup_key_for(record)
    async with pool.acquire() as conn:  # type: ignore[no-untyped-call,unused-ignore]
        row = await conn.fetchrow(
            INSERT_FINDING_SQL,
            record.finding_id,  # $1  finding_id
            record.trace_id,  # $2  trace_id
            1,  # $3  schema_version
            record.emitted_at,  # $4  emitted_at
            record.sleeve_id,  # $5  sleeve_id
            record.strategy_id,  # $6  strategy_id
            record.regime_filter,  # $7  regime_filter
            record.lookback_days,  # $8  lookback_days
            record.result.n_trades,  # $9  n_trades
            str(record.result.win_rate),  # $10 win_rate
            str(record.result.avg_R),  # $11 avg_r
            str(record.result.sharpe),  # $12 sharpe
            str(record.result.max_dd),  # $13 max_dd
            str(record.result.kelly_fraction),  # $14 kelly_fraction
            kelly_tier_name,  # $15 kelly_tier (Lock 12 name)
            record.confidence_tier.value,  # $16 confidence_tier
            record.recommended_status.value,  # $17 recommended_status
            record.harness_id,  # $18 harness_id
            record.request_id,  # $19 request_id
            record.hypothesis_id,  # $20 hypothesis_id
            record.notes,  # $21 notes
            (
                str(record.result.deflated_sharpe)
                if record.result.deflated_sharpe is not None
                else None
            ),  # $22 deflated_sharpe
            (str(record.result.pbo) if record.result.pbo is not None else None),  # $23 pbo
            payload_json,  # $24 payload_json
            dedup_key,  # $25 dedup_key
        )
    if row is None:
        return None
    inserted: uuid.UUID = row["finding_id"]
    return inserted
