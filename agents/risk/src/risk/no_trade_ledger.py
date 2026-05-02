"""No-trade ledger writer — durably persist every Risk Agent rejection.

§2.5: "every rejected candidate logged with ``gate_failed``, ``signal_id``,
``candidate_data``. Reviewed quarterly by Orchestrator before allocation
decisions."

Two durable side-effects per rejection (both share the same ``no_trade_id``
UUID):

1. INSERT into ``risk_no_trade_ledger`` (Postgres, this module).
2. PUBLISH ``trade_rejection`` (to Execution) + ``no_trade_logged`` (to
   Monitor) via the agent's :class:`OutboxClient`. Performed by
   :class:`risk.agent.RiskAgent`; this module only renders the wire
   payloads.

Design decision: the Postgres INSERT uses ``ON CONFLICT (trace_id,
signal_id) DO NOTHING`` so an idempotent replay is safe. This matches the
Wave-2 outbox dedup pattern.
"""

from __future__ import annotations

import datetime
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

import asyncpg  # type: ignore[import-untyped,unused-ignore]

from risk.policies import RejectionReason

logger = logging.getLogger(__name__)


# UPSERT statement — see :file:`0005_risk_state.py` for the matching DDL.
INSERT_NO_TRADE_SQL = """
INSERT INTO risk_no_trade_ledger (
    no_trade_id, trace_id, signal_id, sleeve_id, underlying,
    strategy_type, gate_failed, internal_reason, rejection_reason,
    gate_value, gate_threshold, candidate_data, regime_snapshot,
    rejected_at
) VALUES (
    $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::jsonb, $13::jsonb, $14
)
ON CONFLICT (trace_id, signal_id) DO NOTHING
RETURNING no_trade_id
"""


@dataclass(frozen=True)
class RejectionRecord:
    """All fields needed to render a rejection.

    Attributes:
        no_trade_id: Pre-generated UUID4 (primary key).
        trace_id: Inherited trace from the candidate batch.
        signal_id: Signal ID being rejected.
        sleeve_id: Sleeve.
        underlying: Symbol.
        strategy_type: e.g. ``"debit_spread"``.
        expiry_date: Optional expiry date (YYYY-MM-DD) if known.
        reason: Internal :class:`RejectionReason`.
        detail: Human-readable rejection_reason text.
        gate_value: Stringified value that failed the gate.
        gate_threshold: Stringified gate threshold.
        candidate_ev_per_dollar: EV from the candidate (decimal string,
            wire pattern). Defaults to ``"0.0000"`` when missing.
        candidate_p_win_base: P_win from candidate, or None.
        candidate_data: Original candidate dict for the ledger archive.
        regime_snapshot: Regime state at rejection time.
        rejected_at: UTC timestamp.
    """

    no_trade_id: uuid.UUID
    trace_id: uuid.UUID
    signal_id: str
    sleeve_id: str
    underlying: str
    strategy_type: str | None
    expiry_date: str | None
    reason: RejectionReason
    detail: str
    gate_value: str | None
    gate_threshold: str | None
    candidate_ev_per_dollar: str
    candidate_p_win_base: str | None
    candidate_data: dict[str, Any]
    regime_snapshot: dict[str, Any] | None
    rejected_at: datetime.datetime


def build_record(
    *,
    candidate: dict[str, Any],
    reason: RejectionReason,
    detail: str,
    trace_id: uuid.UUID,
    gate_value: str | None = None,
    gate_threshold: str | None = None,
    regime_snapshot: dict[str, Any] | None = None,
    no_trade_id: uuid.UUID | None = None,
    rejected_at: datetime.datetime | None = None,
) -> RejectionRecord:
    """Construct a :class:`RejectionRecord` from the raw inputs."""
    ev = candidate.get("expected_ev_per_dollar")
    ev_str = ev if isinstance(ev, str) and ev else "0.0000"
    p_win = candidate.get("p_win_base")
    p_win_str = p_win if isinstance(p_win, str) and p_win else None
    return RejectionRecord(
        no_trade_id=no_trade_id or uuid.uuid4(),
        trace_id=trace_id,
        signal_id=str(candidate.get("signal_id", "unknown")),
        sleeve_id=str(candidate.get("sleeve_id", "unknown")),
        underlying=str(candidate.get("underlying", "unknown")),
        strategy_type=candidate.get("strategy_type"),
        expiry_date=candidate.get("expiry_date"),
        reason=reason,
        detail=detail,
        gate_value=gate_value,
        gate_threshold=gate_threshold,
        candidate_ev_per_dollar=ev_str,
        candidate_p_win_base=p_win_str,
        candidate_data=candidate,
        regime_snapshot=regime_snapshot,
        rejected_at=rejected_at or datetime.datetime.now(tz=datetime.UTC),
    )


def to_trade_rejection_payload(record: RejectionRecord) -> dict[str, Any]:
    """Render the wire-format ``trade_rejection`` payload.

    Conforms to :file:`trade_rejection.v1.json`.
    """
    payload: dict[str, Any] = {
        "trace_id": str(record.trace_id),
        "schema_version": 1,
        "emitted_at": record.rejected_at.isoformat(),
        "no_trade_id": str(record.no_trade_id),
        "signal_id": record.signal_id,
        "sleeve_id": record.sleeve_id,
        "underlying": record.underlying,
        "strategy_type": record.strategy_type,
        "expiry_date": record.expiry_date,
        "gate_failed": record.reason.to_schema_value(),
        "rejection_reason": record.detail or record.reason.value,
        "gate_value": record.gate_value,
        "gate_threshold": record.gate_threshold,
        "candidate_ev_per_dollar": record.candidate_ev_per_dollar,
        "candidate_p_win_base": record.candidate_p_win_base,
        "regime_snapshot": record.regime_snapshot,
        "rejected_at": record.rejected_at.isoformat(),
    }
    return payload


def to_no_trade_logged_payload(record: RejectionRecord) -> dict[str, Any]:
    """Render the wire-format ``no_trade_logged`` payload.

    Conforms to :file:`no_trade_logged.v1.json`.
    """
    return {
        "trace_id": str(record.trace_id),
        "schema_version": 1,
        "emitted_at": record.rejected_at.isoformat(),
        "no_trade_id": str(record.no_trade_id),
        "signal_id": record.signal_id,
        "sleeve_id": record.sleeve_id,
        "underlying": record.underlying,
        "gate_failed": record.reason.to_schema_value(),
        "rejected_at": record.rejected_at.isoformat(),
        "rejection_reason": record.detail or record.reason.value,
    }


async def persist(
    pool: asyncpg.Pool,
    record: RejectionRecord,
) -> uuid.UUID | None:
    """Insert *record* into ``risk_no_trade_ledger``.

    The INSERT is idempotent on ``(trace_id, signal_id)`` — replays from a
    crash recovery do not produce duplicate rows.

    Args:
        pool: asyncpg pool.
        record: Rejection to persist.

    Returns:
        The inserted ``no_trade_id`` UUID, or None if the row was a duplicate.
    """
    candidate_json = json.dumps(record.candidate_data, default=str)
    regime_json = json.dumps(record.regime_snapshot or {}, default=str)
    async with pool.acquire() as conn:  # type: ignore[no-untyped-call,unused-ignore]
        row = await conn.fetchrow(
            INSERT_NO_TRADE_SQL,
            record.no_trade_id,
            record.trace_id,
            record.signal_id,
            record.sleeve_id,
            record.underlying,
            record.strategy_type,
            record.reason.to_schema_value(),
            record.reason.value,
            record.detail,
            record.gate_value,
            record.gate_threshold,
            candidate_json,
            regime_json,
            record.rejected_at,
        )
    if row is None:
        return None
    inserted: uuid.UUID = row["no_trade_id"]
    return inserted
