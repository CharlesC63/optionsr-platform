"""Persistence — durable inserts into ``candidate_signals`` and
``sleeve_research_requests`` (migration 0009).

Design parallels the Wave-3 ``risk.no_trade_ledger`` pattern:

- Pure functions that take an :class:`asyncpg.Pool` and a record, then
  INSERT with ``ON CONFLICT DO NOTHING`` for replay-safety.
- The agent owns the pool lifecycle; this module only renders the SQL.
- For SQLite (alembic dry-run + tests), the same INSERTs work because
  the column types are dialect-portable.
"""

from __future__ import annotations

import datetime
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from optionsr_hypothesis.candidates import Candidate, RegimeSnapshot
from optionsr_hypothesis.sleeves.base import SleeveResearchRequest

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pool protocol — narrow surface so tests can pass an asyncpg-shaped mock
# without depending on asyncpg's typing.
# ---------------------------------------------------------------------------


class _AcquireCtx(Protocol):
    async def __aenter__(self) -> Any: ...
    async def __aexit__(self, *args: object) -> None: ...


class PoolLike(Protocol):
    """Subset of asyncpg.Pool we use; keeps us decoupled from asyncpg in tests."""

    def acquire(self) -> _AcquireCtx: ...


# ---------------------------------------------------------------------------
# SQL — kept as module constants so they're easy to grep + audit.
# ---------------------------------------------------------------------------

INSERT_CANDIDATE_SQL = """
INSERT INTO candidate_signals (
    trade_id, scan_run_id, signal_id, sleeve_id, underlying, strategy_type,
    expiry_date, target_dte, expected_ev_per_dollar, p_win_base, p_win_haircut,
    ensemble_score, rank, delta_per_contract, vega_per_contract,
    bid_ask_spread_pct, debit_per_contract, contract_multiplier,
    kelly_fraction, expected_mid, n_live_trades,
    ema_stack_aligned, tenor_matched, uw_filters_passed,
    regime_snapshot_json, candidate_payload, trace_id, schema_version,
    scanned_at
) VALUES (
    $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,
    $19,$20,$21,$22,$23,$24,$25,$26,$27,$28,$29
)
ON CONFLICT (trade_id) DO NOTHING
RETURNING trade_id
"""

INSERT_RESEARCH_REQUEST_SQL = """
INSERT INTO sleeve_research_requests (
    request_id, trace_id, sleeve_id, underlying, scanner_finding_type,
    priority, summary, evidence_json, regime_snapshot_json,
    candidate_signal_id, schema_version, emitted_at
) VALUES (
    $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12
)
ON CONFLICT (request_id) DO NOTHING
RETURNING request_id
"""


@dataclass(frozen=True)
class CandidateRecord:
    """Frozen DTO for one ``candidate_signals`` row."""

    trade_id: uuid.UUID
    scan_run_id: uuid.UUID
    candidate: Candidate
    regime: RegimeSnapshot
    trace_id: uuid.UUID
    scanned_at: datetime.datetime
    schema_version: int = 2


# ---------------------------------------------------------------------------
# Insert helpers
# ---------------------------------------------------------------------------


async def insert_candidate(pool: PoolLike, record: CandidateRecord) -> bool:
    """Persist *record*. Returns True on first-write, False on dedup hit.

    The candidate's full wire payload + the scan's regime snapshot are
    stored in JSONB columns so reviewers can replay end-to-end.
    """
    cand = record.candidate
    expiry_iso = cand.expiry_date.isoformat() if cand.expiry_date else None
    scanned_at = _ensure_utc(record.scanned_at)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            INSERT_CANDIDATE_SQL,
            str(record.trade_id),
            str(record.scan_run_id),
            cand.signal_id,
            cand.sleeve_id,
            cand.underlying,
            cand.strategy_type,
            expiry_iso,
            cand.target_dte,
            cand.expected_ev_per_dollar,
            cand.p_win_base,
            cand.p_win_haircut,
            cand.ensemble_score,
            int(cand.rank),
            cand.delta_per_contract,
            cand.vega_per_contract,
            cand.bid_ask_spread_pct,
            cand.debit_per_contract,
            cand.contract_multiplier,
            cand.kelly_fraction,
            cand.expected_mid,
            cand.n_live_trades,
            cand.ema_stack_aligned,
            cand.tenor_matched,
            cand.uw_filters_passed,
            json.dumps(record.regime.to_wire()),
            json.dumps(_full_candidate_payload(cand)),
            str(record.trace_id),
            int(record.schema_version),
            scanned_at,
        )
    return row is not None


@dataclass(frozen=True)
class ResearchRequestRecord:
    """Frozen DTO for one ``sleeve_research_requests`` row."""

    request_id: uuid.UUID
    trace_id: uuid.UUID
    request: SleeveResearchRequest
    emitted_at: datetime.datetime
    regime: RegimeSnapshot | None = None
    schema_version: int = 1


async def insert_research_request(pool: PoolLike, record: ResearchRequestRecord) -> bool:
    """Persist *record*. Returns True on first-write, False on dedup hit."""
    req = record.request
    emitted_at = _ensure_utc(record.emitted_at)
    regime_json = json.dumps(record.regime.to_wire()) if record.regime else None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            INSERT_RESEARCH_REQUEST_SQL,
            str(record.request_id),
            str(record.trace_id),
            req.sleeve_id,
            req.underlying,
            req.scanner_finding_type,
            req.priority,
            req.summary,
            json.dumps(dict(req.evidence)),
            regime_json,
            req.candidate_signal_id,
            int(record.schema_version),
            emitted_at,
        )
    return row is not None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ensure_utc(ts: datetime.datetime) -> datetime.datetime:
    """Coerce a naive datetime to UTC for asyncpg's TIMESTAMPTZ binding."""
    if ts.tzinfo is None:
        return ts.replace(tzinfo=datetime.UTC)
    return ts


def _full_candidate_payload(cand: Candidate) -> dict[str, Any]:
    """Render the full audit payload for the JSONB column.

    Includes the wire fields *and* the internal-only fields
    (``trade_id``, ``kelly_fraction``, ``expected_mid``,
    ``n_live_trades``) that are stripped from the v2 wire envelope.
    """
    payload = cand.to_wire()
    payload["trade_id"] = str(cand.trade_id)
    if cand.kelly_fraction is not None:
        payload["kelly_fraction"] = cand.kelly_fraction
    if cand.expected_mid is not None:
        payload["expected_mid"] = cand.expected_mid
    if cand.n_live_trades is not None:
        payload["n_live_trades"] = cand.n_live_trades
    return payload


__all__ = [
    "INSERT_CANDIDATE_SQL",
    "INSERT_RESEARCH_REQUEST_SQL",
    "CandidateRecord",
    "PoolLike",
    "ResearchRequestRecord",
    "insert_candidate",
    "insert_research_request",
]
