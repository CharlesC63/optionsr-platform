"""Unit tests for :mod:`hypothesis.persistence`.

We don't run a real Postgres here — those tests live in
``libs/optionsr_db/tests``. These cover:

- INSERT_CANDIDATE_SQL contains ON CONFLICT DO NOTHING on trade_id.
- INSERT_RESEARCH_REQUEST_SQL contains ON CONFLICT DO NOTHING on request_id.
- :func:`insert_candidate` calls ``conn.fetchrow`` once with positional args
  bound in the documented order.
- :func:`insert_candidate` returns True on first write, False on dedup.
- ``_full_candidate_payload`` includes the internal-only fields.
- ``_ensure_utc`` coerces naive datetimes.
"""

from __future__ import annotations

import datetime
import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_hypothesis.candidates import Candidate, RegimeSnapshot
from optionsr_hypothesis.persistence import (
    INSERT_CANDIDATE_SQL,
    INSERT_RESEARCH_REQUEST_SQL,
    CandidateRecord,
    ResearchRequestRecord,
    _ensure_utc,
    _full_candidate_payload,
    insert_candidate,
    insert_research_request,
)
from optionsr_hypothesis.sleeves.base import SleeveResearchRequest

UTC = datetime.UTC


def _candidate(**overrides) -> Candidate:
    base = dict(
        signal_id="sig-1",
        sleeve_id="A",
        underlying="SPY",
        strategy_type="debit_spread",
        expected_ev_per_dollar="0.1000",
        p_win_base="0.6000",
        ensemble_score="12.0000",
        rank=1,
        target_dte=45,
        delta_per_contract="0.3000",
        vega_per_contract="0.0500",
        bid_ask_spread_pct="0.0500",
        debit_per_contract="1.2500",
        contract_multiplier=100,
        kelly_fraction="0.2000",
        expected_mid="1.2500",
        n_live_trades=5,
        ema_stack_aligned=True,
        tenor_matched=True,
        uw_filters_passed=True,
    )
    base.update(overrides)
    return Candidate(**base)


def _regime() -> RegimeSnapshot:
    return RegimeSnapshot(
        vol_level="normal",
        term_structure="flat",
        trajectory="stable",
        trend="neutral",
        state_hmm=1,
        confidence=0.6,
    )


def _pool_with_returning(value):
    """Build a pool whose acquire().fetchrow returns *value*."""
    pool = MagicMock()
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=value)
    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    return pool, conn


# ---------------------------------------------------------------------------
# SQL surface — grep-checks on the constants
# ---------------------------------------------------------------------------


def test_insert_candidate_sql_has_on_conflict_do_nothing():
    sql = INSERT_CANDIDATE_SQL.upper()
    assert "INSERT INTO CANDIDATE_SIGNALS" in sql
    assert "ON CONFLICT (TRADE_ID) DO NOTHING" in sql
    assert "RETURNING TRADE_ID" in sql


def test_insert_research_request_sql_has_on_conflict_do_nothing():
    sql = INSERT_RESEARCH_REQUEST_SQL.upper()
    assert "INSERT INTO SLEEVE_RESEARCH_REQUESTS" in sql
    assert "ON CONFLICT (REQUEST_ID) DO NOTHING" in sql
    assert "RETURNING REQUEST_ID" in sql


def test_insert_candidate_sql_lists_all_29_columns():
    # 29 numbered placeholders ($1..$29) — counted from the SQL.
    placeholders = {f"${i}" for i in range(1, 30)}
    for p in placeholders:
        assert p in INSERT_CANDIDATE_SQL


def test_insert_research_request_sql_lists_12_placeholders():
    placeholders = {f"${i}" for i in range(1, 13)}
    for p in placeholders:
        assert p in INSERT_RESEARCH_REQUEST_SQL


# ---------------------------------------------------------------------------
# insert_candidate behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_insert_candidate_returns_true_on_first_write():
    pool, conn = _pool_with_returning({"trade_id": "abc"})
    record = CandidateRecord(
        trade_id=uuid.uuid4(),
        scan_run_id=uuid.uuid4(),
        candidate=_candidate(),
        regime=_regime(),
        trace_id=uuid.uuid4(),
        scanned_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
    )
    out = await insert_candidate(pool, record)
    assert out is True
    conn.fetchrow.assert_awaited_once()


@pytest.mark.asyncio
async def test_insert_candidate_returns_false_on_dedup():
    pool, conn = _pool_with_returning(None)
    record = CandidateRecord(
        trade_id=uuid.uuid4(),
        scan_run_id=uuid.uuid4(),
        candidate=_candidate(),
        regime=_regime(),
        trace_id=uuid.uuid4(),
        scanned_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
    )
    out = await insert_candidate(pool, record)
    assert out is False
    conn.fetchrow.assert_awaited_once()


@pytest.mark.asyncio
async def test_insert_candidate_passes_uuid_strings_not_objects():
    pool, conn = _pool_with_returning({"trade_id": "abc"})
    tid = uuid.uuid4()
    sid = uuid.uuid4()
    trc = uuid.uuid4()
    record = CandidateRecord(
        trade_id=tid,
        scan_run_id=sid,
        candidate=_candidate(),
        regime=_regime(),
        trace_id=trc,
        scanned_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
    )
    await insert_candidate(pool, record)
    args = conn.fetchrow.call_args.args
    # args[0] is SQL, args[1]=trade_id, args[2]=scan_run_id, args[27]=trace_id
    assert args[1] == str(tid)
    assert args[2] == str(sid)
    assert args[-3] == str(trc)  # trace_id is 3rd-to-last positional ($27)


@pytest.mark.asyncio
async def test_insert_candidate_serializes_regime_snapshot_as_json():
    pool, conn = _pool_with_returning({"trade_id": "abc"})
    record = CandidateRecord(
        trade_id=uuid.uuid4(),
        scan_run_id=uuid.uuid4(),
        candidate=_candidate(),
        regime=_regime(),
        trace_id=uuid.uuid4(),
        scanned_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
    )
    await insert_candidate(pool, record)
    args = conn.fetchrow.call_args.args
    # regime_snapshot_json is $25 → args[25]; candidate_payload is $26 → args[26].
    regime_json = args[25]
    payload_json = args[26]
    parsed_regime = json.loads(regime_json)
    parsed_payload = json.loads(payload_json)
    assert parsed_regime["vol_level"] == "normal"
    assert parsed_payload["sleeve_id"] == "A"


@pytest.mark.asyncio
async def test_insert_candidate_coerces_naive_scanned_at():
    pool, conn = _pool_with_returning({"trade_id": "abc"})
    naive = datetime.datetime(2026, 5, 1, 14, 30)  # no tz
    record = CandidateRecord(
        trade_id=uuid.uuid4(),
        scan_run_id=uuid.uuid4(),
        candidate=_candidate(),
        regime=_regime(),
        trace_id=uuid.uuid4(),
        scanned_at=naive,
    )
    await insert_candidate(pool, record)
    bound_scanned = conn.fetchrow.call_args.args[-1]  # last positional = $29 scanned_at
    assert bound_scanned.tzinfo is not None
    assert bound_scanned.tzinfo == UTC


# ---------------------------------------------------------------------------
# insert_research_request behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_insert_research_request_returns_true_on_first_write():
    pool, conn = _pool_with_returning({"request_id": "abc"})
    req = SleeveResearchRequest(
        sleeve_id="A",
        underlying="SPY",
        scanner_finding_type="unusual_ensemble_score",
        summary="hot",
        evidence={"score": 18.5},
        priority="high",
    )
    record = ResearchRequestRecord(
        request_id=uuid.uuid4(),
        trace_id=uuid.uuid4(),
        request=req,
        emitted_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        regime=_regime(),
    )
    out = await insert_research_request(pool, record)
    assert out is True
    conn.fetchrow.assert_awaited_once()


@pytest.mark.asyncio
async def test_insert_research_request_returns_false_on_dedup():
    pool, _conn = _pool_with_returning(None)
    req = SleeveResearchRequest(
        sleeve_id="A",
        underlying="SPY",
        scanner_finding_type="unusual_ensemble_score",
        summary="hot",
        evidence={},
    )
    record = ResearchRequestRecord(
        request_id=uuid.uuid4(),
        trace_id=uuid.uuid4(),
        request=req,
        emitted_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
    )
    out = await insert_research_request(pool, record)
    assert out is False


@pytest.mark.asyncio
async def test_insert_research_request_handles_no_regime():
    """Regime is optional — bound argument must be NULL JSON."""
    pool, conn = _pool_with_returning({"request_id": "abc"})
    req = SleeveResearchRequest(
        sleeve_id="A",
        underlying="SPY",
        scanner_finding_type="unusual_ensemble_score",
        summary="hot",
        evidence={},
    )
    record = ResearchRequestRecord(
        request_id=uuid.uuid4(),
        trace_id=uuid.uuid4(),
        request=req,
        emitted_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        regime=None,
    )
    await insert_research_request(pool, record)
    args = conn.fetchrow.call_args.args
    # regime_snapshot_json is $9 → args[9].
    assert args[9] is None


# ---------------------------------------------------------------------------
# Helper internals
# ---------------------------------------------------------------------------


def test_full_candidate_payload_includes_internal_fields():
    cand = _candidate()
    payload = _full_candidate_payload(cand)
    assert payload["trade_id"] == str(cand.trade_id)
    assert payload["kelly_fraction"] == cand.kelly_fraction
    assert payload["expected_mid"] == cand.expected_mid
    assert payload["n_live_trades"] == cand.n_live_trades


def test_full_candidate_payload_excludes_internal_when_none():
    cand = _candidate(kelly_fraction=None, expected_mid=None, n_live_trades=None)
    payload = _full_candidate_payload(cand)
    assert payload["trade_id"] == str(cand.trade_id)
    assert "kelly_fraction" not in payload
    assert "expected_mid" not in payload
    assert "n_live_trades" not in payload


def test_ensure_utc_passes_through_aware_datetime():
    aware = datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC)
    assert _ensure_utc(aware) is aware


def test_ensure_utc_coerces_naive_to_utc():
    naive = datetime.datetime(2026, 5, 1, 14, 30)
    coerced = _ensure_utc(naive)
    assert coerced.tzinfo == UTC
    assert coerced.year == 2026 and coerced.hour == 14


def test_candidate_record_is_frozen():
    record = CandidateRecord(
        trade_id=uuid.uuid4(),
        scan_run_id=uuid.uuid4(),
        candidate=_candidate(),
        regime=_regime(),
        trace_id=uuid.uuid4(),
        scanned_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
    )
    # Frozen dataclasses raise dataclasses.FrozenInstanceError (subclass of
    # AttributeError) on assignment.
    import dataclasses as _dc

    with pytest.raises(_dc.FrozenInstanceError):
        record.trade_id = uuid.uuid4()  # type: ignore[misc]
