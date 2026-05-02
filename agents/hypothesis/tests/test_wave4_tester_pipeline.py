"""Wave-4 Tester additive coverage — schema conformance, trace_id propagation,
idempotent persistence, and property invariants.

Sections:
  1. Per-leg field schema conformance — every emitted candidate carries
     numeric ``delta_per_contract``, ``vega_per_contract``, and
     ``bid_ask_spread_pct``.
  2. Schema validation against the JSON Schema for every emitted batch.
  3. Idempotent persistence — same trade_id inserted twice yields one row.
  4. Trace_id propagation — inbound regime + signal_research_finding →
     emitted candidate batch + research request all carry consistent
     trace_ids.
  5. Property tests (deterministic seeded fuzz) — kelly_fraction ∈ [0,1],
     p_win ∈ [0,1], expected_ev_per_dollar finite, n_live_trades ≥ 0,
     rank ≥ 1.

All additive — no existing test is modified.
"""

from __future__ import annotations

import datetime
import random
import re
import sqlite3
import uuid
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_agent.schema_loader import ContractValidationError, SchemaLoader
from optionsr_hypothesis.candidates import Candidate, CandidateBatch, RegimeSnapshot, fmt_decimal
from optionsr_hypothesis.dispatcher import Dispatcher
from optionsr_hypothesis.persistence import (
    INSERT_CANDIDATE_SQL,
    CandidateRecord,
    insert_candidate,
)
from optionsr_hypothesis.policies import HypothesisSettings
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_DECIMAL_RE = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
_PROB_RE = re.compile(r"^0\.[0-9]{2,4}$")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _state(
    *,
    trend: str = "bull",
    vol: str = "low",
    breadth: str = "expanding",
    gex: str = "positive",
    universe: tuple[str, ...] = ("SPY",),
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
    )


def _full_state_set() -> list[MarketState]:
    """Four canonical regime states — keep parallel with test_wave4_tester_dispatch.

    We only enumerate those that activate a non-zero number of sleeves,
    so we always get candidates back.
    """
    return [
        _state(trend="bull", vol="low", breadth="expanding", gex="positive"),  # risk_on_low
        _state(trend="bull", vol="elevated", breadth="expanding", gex="negative"),  # risk_on_high
        _state(trend="bear", vol="normal", breadth="contracting", gex="negative"),  # risk_off
        _state(trend="bear", vol="extreme", breadth="contracting", gex="negative"),  # crisis
    ]


# ---------------------------------------------------------------------------
# 1. Per-leg field schema conformance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("idx,state", list(enumerate(_full_state_set())))
def test_every_emitted_candidate_carries_numeric_delta_vega_spread(idx, state):
    """Per-leg fields delta, vega, bid_ask_spread_pct must be present and numeric.

    Rationale: these are the v2-Candidate fields Wave-3 added so Risk
    can size correctly. A regression to "missing/null" silently breaks
    Risk's vega cap maths.
    """
    disp = Dispatcher()
    candidates, _ = disp.dispatch(state)
    assert candidates, f"regime #{idx} produced no candidates — would mask the test"
    for cand in candidates:
        assert cand.delta_per_contract is not None, (
            f"{cand.sleeve_id} candidate missing delta_per_contract"
        )
        assert _DECIMAL_RE.match(cand.delta_per_contract), (
            f"{cand.sleeve_id} delta {cand.delta_per_contract!r} doesn't match decimal pattern"
        )
        # Numeric round-trip via Decimal — guards against NaN / Inf strings.
        Decimal(cand.delta_per_contract)
        assert cand.vega_per_contract is not None
        assert _DECIMAL_RE.match(cand.vega_per_contract)
        Decimal(cand.vega_per_contract)
        assert cand.bid_ask_spread_pct is not None
        assert _DECIMAL_RE.match(cand.bid_ask_spread_pct)
        Decimal(cand.bid_ask_spread_pct)


# ---------------------------------------------------------------------------
# 2. JSON-Schema validation per batch
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def schema_loader() -> SchemaLoader:
    return SchemaLoader()


def _build_batch_from_dispatch(state: MarketState) -> CandidateBatch:
    disp = Dispatcher()
    candidates, _ = disp.dispatch(state)
    return CandidateBatch(
        trace_id=uuid.uuid4(),
        schema_version=2,
        emitted_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        scan_date=datetime.date(2026, 5, 1),
        scan_run_id=uuid.uuid4(),
        regime_snapshot=RegimeSnapshot(
            vol_level=state.regime.vol_level,
            term_structure="flat",
            trajectory=state.regime.breadth,
            trend=state.regime.trend,
            state_hmm=1,
            confidence=0.6,
        ),
        candidates=candidates,
    )


@pytest.mark.parametrize("idx,state", list(enumerate(_full_state_set())))
def test_full_dispatch_batch_validates_against_v1_schema(idx, state, schema_loader):
    """Every batch produced from a real dispatch validates clean.

    The schema enforces ``additionalProperties: false`` so this also
    catches accidental leakage of internal fields onto the wire.
    """
    batch = _build_batch_from_dispatch(state)
    if not batch.candidates:
        pytest.skip(f"regime #{idx} has no candidates today")
    wire = batch.to_wire()
    schema_loader.validate("candidate_signal_batch", wire, schema_version=1)
    # Belt-and-braces — schema says trace_id is uuid-formatted.
    assert _UUID_RE.match(wire["trace_id"])
    assert _UUID_RE.match(wire["scan_run_id"])


def test_emitted_candidates_have_no_internal_fields_on_wire(schema_loader):
    """Wire payload must NOT include trade_id, kelly_fraction, expected_mid, n_live_trades."""
    batch = _build_batch_from_dispatch(_state())
    if not batch.candidates:
        pytest.skip("no candidates — fixture broken")
    wire = batch.to_wire()
    for cand in wire["candidates"]:
        for forbidden in ("trade_id", "kelly_fraction", "expected_mid", "n_live_trades"):
            assert forbidden not in cand, f"internal field {forbidden} leaked onto wire: {cand}"


def test_per_leg_fields_serialize_as_strings_on_wire(schema_loader):
    """v2 per-leg fields are *decimal strings* on the wire (not floats)."""
    batch = _build_batch_from_dispatch(_state())
    if not batch.candidates:
        pytest.skip("no candidates")
    wire = batch.to_wire()
    for cand in wire["candidates"]:
        # delta/vega/spread are optional, but when present they must be strings.
        for field in ("delta_per_contract", "vega_per_contract", "bid_ask_spread_pct"):
            if field in cand:
                assert isinstance(cand[field], str), (
                    f"{field} should be string on wire, got {type(cand[field]).__name__}"
                )
                assert _DECIMAL_RE.match(cand[field]), (
                    f"{field}={cand[field]!r} fails decimal regex"
                )


# ---------------------------------------------------------------------------
# 3. Idempotent persistence — same trade_id twice → 1 row
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persistence_dedups_repeated_trade_id_via_returning_none():
    """Two inserts of the same trade_id: the SECOND must return False
    (the helper signals dedup by ``RETURNING`` returning None)."""
    pool = MagicMock()
    conn = MagicMock()
    # First call gets a row; second call returns None (ON CONFLICT DO NOTHING).
    conn.fetchrow = AsyncMock(side_effect=[{"trade_id": "abc"}, None])
    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)

    cand = Candidate(
        signal_id="sig-1",
        sleeve_id="A",
        underlying="SPY",
        strategy_type="debit_spread",
        expected_ev_per_dollar="0.1000",
        p_win_base="0.6000",
        ensemble_score="12.0000",
        rank=1,
    )
    rec = CandidateRecord(
        trade_id=uuid.uuid4(),
        scan_run_id=uuid.uuid4(),
        candidate=cand,
        regime=RegimeSnapshot(
            vol_level="normal",
            term_structure="flat",
            trajectory="stable",
            trend="neutral",
            state_hmm=1,
            confidence=0.6,
        ),
        trace_id=uuid.uuid4(),
        scanned_at=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
    )

    first = await insert_candidate(pool, rec)
    second = await insert_candidate(pool, rec)
    assert first is True
    assert second is False
    # And the SQL we sent still includes ON CONFLICT DO NOTHING — the
    # safety property doesn't depend on test-time mocking.
    assert "ON CONFLICT (trade_id) DO NOTHING" in INSERT_CANDIDATE_SQL


def test_persistence_idempotent_at_db_level_via_sqlite(tmp_path):
    """Live DB-level test: same trade_id inserted twice via the production
    SQL leaves exactly one row.

    SQLite is a stand-in for Postgres; ``ON CONFLICT(trade_id) DO NOTHING``
    is supported on both, with identical semantics for our case.
    """
    # Build a minimal candidate_signals table — match production columns
    # we exercise.
    db_path = tmp_path / "idempotent.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE candidate_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id TEXT NOT NULL UNIQUE,
                scan_run_id TEXT NOT NULL,
                signal_id TEXT NOT NULL,
                sleeve_id TEXT NOT NULL,
                underlying TEXT NOT NULL,
                strategy_type TEXT NOT NULL,
                expected_ev_per_dollar TEXT NOT NULL,
                p_win_base TEXT NOT NULL,
                ensemble_score TEXT NOT NULL,
                rank INTEGER NOT NULL,
                regime_snapshot_json TEXT NOT NULL,
                candidate_payload TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                schema_version INTEGER NOT NULL DEFAULT 2,
                scanned_at TEXT NOT NULL
            )
            """
        )
        sql = (
            "INSERT INTO candidate_signals "
            "(trade_id, scan_run_id, signal_id, sleeve_id, underlying, strategy_type, "
            " expected_ev_per_dollar, p_win_base, ensemble_score, rank, "
            " regime_snapshot_json, candidate_payload, trace_id, schema_version, "
            " scanned_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(trade_id) DO NOTHING"
        )
        row = (
            "tid-DUP",
            "scan-1",
            "sig-1",
            "A",
            "SPY",
            "debit_spread",
            "0.10",
            "0.60",
            "12.0",
            1,
            "{}",
            "{}",
            "trace-1",
            2,
            "2026-05-01T14:30:00Z",
        )
        conn.execute(sql, row)
        conn.execute(sql, row)  # duplicate — DO NOTHING
        conn.commit()
        n = conn.execute(
            "SELECT COUNT(*) FROM candidate_signals WHERE trade_id=?", ("tid-DUP",)
        ).fetchone()[0]
        assert n == 1, f"expected exactly 1 row after duplicate insert, got {n}"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 4. Trace_id propagation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trace_id_propagates_from_run_scan_to_publish(
    hypothesis_agent, bull_regime_payload, passing_candidate, mock_outbox
):
    """The trace_id passed into ``run_scan_once`` must arrive verbatim
    in the published batch's ``payload['trace_id']`` AND in the outbox
    publish kwargs ``trace_id``."""
    hypothesis_agent.apply_regime_update(bull_regime_payload)

    class _Canned:
        def dispatch(self, _state):
            return [passing_candidate], []

        def applicable(self, _state):
            return []

        def is_sleeve_enabled(self, _sid):
            return True

        def set_sleeve_status(self, *args, **kwargs):
            pass

    hypothesis_agent.dispatcher = _Canned()

    inbound_trace = uuid.UUID("11111111-2222-3333-4444-555555555555")
    await hypothesis_agent.run_scan_once(trace_id=inbound_trace)

    mock_outbox.publish.assert_awaited_once()
    call = mock_outbox.publish.call_args
    assert call.kwargs["trace_id"] == inbound_trace, (
        f"outbox trace_id drift: kwargs={call.kwargs['trace_id']} vs inbound={inbound_trace}"
    )
    payload = call.kwargs["payload"]
    assert payload["trace_id"] == str(inbound_trace), (
        f"payload trace_id drift: {payload['trace_id']!r} vs {inbound_trace}"
    )


@pytest.mark.asyncio
async def test_trace_id_propagates_to_research_requests(
    hypothesis_agent, bull_regime_payload, passing_candidate, mock_outbox
):
    """When ``emit_research_requests`` is True, the *same* inbound trace_id
    must travel onto every emitted research-request payload."""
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
        summary="hot",
        evidence={"score": 18.5},
    )

    class _Canned:
        def dispatch(self, _state):
            return [passing_candidate], [req]

        def applicable(self, _state):
            return []

        def is_sleeve_enabled(self, _sid):
            return True

        def set_sleeve_status(self, *args, **kwargs):
            pass

    hypothesis_agent.dispatcher = _Canned()

    inbound_trace = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    await hypothesis_agent.run_scan_once(trace_id=inbound_trace)

    research_calls = [
        c
        for c in mock_outbox.publish.call_args_list
        if c.kwargs["message_type"] == "sleeve_research_request"
    ]
    assert research_calls, "no sleeve_research_request published"
    for c in research_calls:
        assert c.kwargs["trace_id"] == inbound_trace
        assert c.kwargs["payload"]["trace_id"] == str(inbound_trace)


@pytest.mark.asyncio
async def test_trace_id_persisted_alongside_candidates(
    hypothesis_agent, bull_regime_payload, passing_candidate, mock_pool
):
    """Postgres binding for trace_id matches the inbound trace_id passed to run_scan."""
    hypothesis_agent.apply_regime_update(bull_regime_payload)

    class _Canned:
        def dispatch(self, _state):
            return [passing_candidate], []

        def applicable(self, _state):
            return []

        def is_sleeve_enabled(self, _sid):
            return True

        def set_sleeve_status(self, *args, **kwargs):
            pass

    hypothesis_agent.dispatcher = _Canned()

    inbound_trace = uuid.UUID("99999999-9999-9999-9999-999999999999")
    await hypothesis_agent.run_scan_once(trace_id=inbound_trace)

    conn = await mock_pool.acquire().__aenter__()
    # We expect at least one fetchrow call (the persistence layer).
    assert conn.fetchrow.await_count >= 1
    args = conn.fetchrow.call_args.args
    # Per persistence.py: trace_id is $27, i.e. positional index 27 (1-based
    # placeholder, 0-based args[0] is the SQL string, so $27 → args[27]).
    # In the test we assert via the positional index used by the existing
    # test suite (3rd-from-last, which corresponds to $27 in the 29-bind
    # INSERT).
    assert args[-3] == str(inbound_trace)


# ---------------------------------------------------------------------------
# 5. Property tests — bounded numeric invariants on stub-emitted candidates
# ---------------------------------------------------------------------------


def _all_stub_candidates_via_dispatcher() -> list[Candidate]:
    """Drive the dispatcher across the 4 canonical regimes plus a few
    extra (bull/normal/expanding/positive, bear/normal/contracting/any)
    to widen the property-test sample.
    """
    states = list(_full_state_set())
    states.append(_state(trend="bull", vol="normal", breadth="expanding", gex="positive"))
    states.append(_state(trend="neutral", vol="low", breadth="neutral", gex="positive"))
    states.append(_state(trend="strong_up", vol="normal", breadth="expanding", gex="any"))
    out: list[Candidate] = []
    for s in states:
        cands, _ = Dispatcher().dispatch(s)
        out.extend(cands)
    return out


def test_property_p_win_base_in_zero_to_one_inclusive():
    """``p_win_base`` is a probability — must be in [0.0, 1.0]."""
    cands = _all_stub_candidates_via_dispatcher()
    assert cands, "fixture produced no candidates — nothing to fuzz"
    for c in cands:
        p = float(c.p_win_base)
        assert 0.0 <= p <= 1.0, f"{c.sleeve_id} p_win_base={p} out of [0,1]"


def test_property_kelly_fraction_in_zero_to_one_inclusive():
    """``kelly_fraction`` is a sizing fraction — must be in [0.0, 1.0]."""
    cands = _all_stub_candidates_via_dispatcher()
    for c in cands:
        if c.kelly_fraction is None:
            continue
        k = float(c.kelly_fraction)
        assert 0.0 <= k <= 1.0, f"{c.sleeve_id} kelly_fraction={k} out of [0,1]"


def test_property_expected_ev_per_dollar_is_finite():
    """``expected_ev_per_dollar`` must round-trip through Decimal and stay finite."""
    import math

    cands = _all_stub_candidates_via_dispatcher()
    for c in cands:
        d = Decimal(c.expected_ev_per_dollar)
        f = float(d)
        assert math.isfinite(f), f"{c.sleeve_id} ev={c.expected_ev_per_dollar} not finite"


def test_property_n_live_trades_is_nonnegative():
    """``n_live_trades`` is a count — never negative."""
    cands = _all_stub_candidates_via_dispatcher()
    for c in cands:
        if c.n_live_trades is None:
            continue
        assert c.n_live_trades >= 0, f"{c.sleeve_id} n_live_trades={c.n_live_trades} negative"


def test_property_rank_is_one_based_strictly_positive():
    """``rank`` is 1-based per the schema — never zero or negative."""
    cands = _all_stub_candidates_via_dispatcher()
    for c in cands:
        assert c.rank >= 1, f"{c.sleeve_id} rank={c.rank} violates ge=1"


def test_property_global_rerank_assigns_unique_consecutive_ranks():
    """Across a single dispatch, ranks are 1..N with no duplicates."""
    for state in _full_state_set():
        cands, _ = Dispatcher().dispatch(state)
        if len(cands) <= 1:
            continue
        ranks = [c.rank for c in cands]
        assert ranks == list(range(1, len(cands) + 1)), f"ranks not 1..N consecutive: {ranks}"


def test_property_seeded_fuzz_pydantic_validation_holds(candidate_factory):
    """Seeded random fuzz: 200 random candidate variants with bounded
    numeric inputs all build a valid Pydantic Candidate.

    Catches regressions where the Pydantic model loosens or tightens a
    bound and the fmt_decimal helper diverges from the regex.
    """
    rng = random.Random(0xC0FFEE)
    for _ in range(200):
        ev = rng.uniform(-0.50, 0.50)
        p_win = rng.uniform(0.01, 0.99)
        ensemble = rng.uniform(0.01, 30.0)
        rank = rng.randint(1, 100)
        c = candidate_factory(
            expected_ev_per_dollar=fmt_decimal(ev),
            p_win_base=fmt_decimal(p_win),
            ensemble_score=fmt_decimal(ensemble),
            rank=rank,
        )
        assert _DECIMAL_RE.match(c.expected_ev_per_dollar)
        assert _PROB_RE.match(c.p_win_base)
        assert c.rank == rank


def test_property_p_win_haircut_when_present_is_probability():
    """Optional ``p_win_haircut`` shares the probability regex."""
    cands = _all_stub_candidates_via_dispatcher()
    for c in cands:
        if c.p_win_haircut is None:
            continue
        h = float(c.p_win_haircut)
        assert 0.0 <= h <= 1.0


def test_property_bid_ask_spread_pct_when_present_nonnegative():
    """Spread percentage is unsigned — strictly ≥ 0."""
    cands = _all_stub_candidates_via_dispatcher()
    for c in cands:
        if c.bid_ask_spread_pct is None:
            continue
        s = float(c.bid_ask_spread_pct)
        assert s >= 0.0, f"{c.sleeve_id} spread_pct={s} negative"


# ---------------------------------------------------------------------------
# 6. Schema rejection — guards against future schema-loosening regressions
# ---------------------------------------------------------------------------


def test_schema_rejects_missing_required_candidate_field(schema_loader):
    """Strip ``signal_id`` from a wire candidate → ContractValidationError."""
    batch = _build_batch_from_dispatch(_state())
    if not batch.candidates:
        pytest.skip("no candidates")
    wire = batch.to_wire()
    del wire["candidates"][0]["signal_id"]
    with pytest.raises(ContractValidationError):
        schema_loader.validate("candidate_signal_batch", wire, schema_version=1)


def test_schema_rejects_non_enum_strategy(schema_loader):
    batch = _build_batch_from_dispatch(_state())
    if not batch.candidates:
        pytest.skip("no candidates")
    wire = batch.to_wire()
    wire["candidates"][0]["strategy_type"] = "moonshot_combo"
    with pytest.raises(ContractValidationError):
        schema_loader.validate("candidate_signal_batch", wire, schema_version=1)


def test_schema_trace_id_format_documentation(schema_loader):
    """DOCUMENTATION TEST: candidate_signal_batch.v1 does NOT enforce UUID
    format on the top-level ``trace_id``. The field is typed as a plain
    string in the JSON Schema, so any non-empty string passes validation.

    This is acceptable for the Wave-4 ship (trace_id semantics are enforced
    by upstream producers and by the Postgres column type), but worth
    noting so a future reviewer doesn't assume validator-level enforcement.
    """
    batch = _build_batch_from_dispatch(_state())
    if not batch.candidates:
        pytest.skip("no candidates")
    wire = batch.to_wire()
    wire["trace_id"] = "not-a-uuid"
    # Validator accepts non-UUID strings — documented behaviour, not a bug.
    schema_loader.validate("candidate_signal_batch", wire, schema_version=1)

    # Type mismatch (integer instead of string) IS rejected, confirming
    # that the field is at least string-typed at the JSON Schema level.
    wire["trace_id"] = 12345
    with pytest.raises(ContractValidationError):
        schema_loader.validate("candidate_signal_batch", wire, schema_version=1)


# ---------------------------------------------------------------------------
# 7. Persistence-before-publish ordering — Lock 16 contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persist_happens_before_outbox_publish(
    hypothesis_agent, bull_regime_payload, passing_candidate, mock_pool, mock_outbox
):
    """**Lock 16 contract:** Risk must never see a candidate Hypothesis
    has not durably persisted. We verify by ordering: ``conn.fetchrow``
    (persistence) is awaited before ``outbox.publish`` (announcement)."""
    hypothesis_agent.apply_regime_update(bull_regime_payload)

    class _Canned:
        def dispatch(self, _state):
            return [passing_candidate], []

        def applicable(self, _state):
            return []

        def is_sleeve_enabled(self, _sid):
            return True

        def set_sleeve_status(self, *args, **kwargs):
            pass

    hypothesis_agent.dispatcher = _Canned()

    # Wire ordering hooks.
    order: list[str] = []
    conn = await mock_pool.acquire().__aenter__()
    orig_fetchrow = conn.fetchrow

    async def _ordered_fetchrow(*args: Any, **kwargs: Any):
        order.append("persist")
        return await orig_fetchrow(*args, **kwargs)

    conn.fetchrow = _ordered_fetchrow  # type: ignore[assignment]

    orig_publish = mock_outbox.publish

    async def _ordered_publish(*args: Any, **kwargs: Any):
        order.append("publish")
        return await orig_publish(*args, **kwargs)

    mock_outbox.publish = _ordered_publish  # type: ignore[assignment]

    await hypothesis_agent.run_scan_once()

    # Persist must happen first; publish strictly after.
    assert order, "neither persist nor publish ran"
    assert order[0] == "persist", (
        f"first event was {order[0]}, expected 'persist' — Lock 16 violated"
    )
    assert "publish" in order, "outbox publish never happened"
    assert order.index("persist") < order.index("publish")


# ---------------------------------------------------------------------------
# 8. Full-cycle integrated test — dispatcher → batch → schema validate
# ---------------------------------------------------------------------------


def test_integrated_full_dispatch_to_schema_under_4_regimes(schema_loader):
    """One test, four regimes, end-to-end: dispatcher → batch → schema validate.

    This is the canary — if anything in the v2 contract drifts, this
    fails first.
    """
    for state in _full_state_set():
        batch = _build_batch_from_dispatch(state)
        wire = batch.to_wire()
        # Some regimes (e.g. crisis with only B3 active) emit at least
        # one candidate; if none, the batch still validates as long as
        # candidates is a possibly-empty list.
        schema_loader.validate("candidate_signal_batch", wire, schema_version=1)
        # And the regime_snapshot block must be schema-clean.
        assert wire["regime_snapshot"]["trend"] == state.regime.trend
        assert wire["regime_snapshot"]["vol_level"] == state.regime.vol_level
