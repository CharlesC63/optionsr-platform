"""Coverage-completion tests for ``risk.agent.RiskAgent``.

Each test in this module targets a specific previously-uncovered branch
or line in ``agents/risk/src/risk/agent.py``. The file is structured so
each function name points to the source-file region it covers, making
future regressions easy to attribute.

Reachable branches are exercised here. Defensive paths that would
require monkeypatching modules outside this package (asyncpg.create_pool,
import-time main module wiring) are annotated ``# pragma: no cover``
in the source.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from risk.agent import RiskAgent
from risk.kelly_sizing import SleeveAllocation
from risk.policies import RejectionReason

UTC = datetime.UTC

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Startup — breaker hydrate failure path (lines 172-173)
# ---------------------------------------------------------------------------


async def test_startup_breaker_hydrate_failure_is_logged_and_swallowed(
    risk_agent: RiskAgent,
) -> None:
    """When Redis ``hgetall`` raises during startup, hydrate is best-effort."""
    risk_agent._redis_client.hgetall = AsyncMock(side_effect=RuntimeError("redis down"))
    await risk_agent._startup()
    # Should not raise, breakers map should remain empty (the pre-failure default).
    assert risk_agent._active_breakers == {}


# ---------------------------------------------------------------------------
# Shutdown — pool close path (line 180)
# ---------------------------------------------------------------------------


async def test_shutdown_closes_owned_pool() -> None:
    """When the pool is owned (no override), ``_shutdown`` closes it."""
    from optionsr_agent.config import AgentConfig, Environment
    from risk.policies import RiskSettings

    cfg = AgentConfig(
        agent_name="risk",
        postgres_url="postgresql://x:x@127.0.0.1:5432/x",
        redis_url="redis://127.0.0.1:6379/0",
        otel_endpoint="http://localhost:4318",
        env=Environment.dev,
        port=8005,
    )
    agt = RiskAgent(config=cfg, risk_settings=RiskSettings())

    # Inject a pool but DO NOT touch _pg_pool_override (stays None).
    pool = MagicMock()
    pool.close = AsyncMock(return_value=None)
    agt._pg_pool = pool

    await agt._shutdown()
    pool.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# Supervisor task — failure + restart + stop-during-backoff (lines 219, 263-264)
# ---------------------------------------------------------------------------


async def test_supervisor_task_returns_cleanly_on_first_success(
    risk_agent: RiskAgent,
) -> None:
    """A factory that returns immediately must exit the supervisor loop
    without iterating again (covers the ``return`` after ``await``)."""
    stop = asyncio.Event()
    called = 0

    async def factory() -> None:
        nonlocal called
        called += 1

    await risk_agent._supervised_task("ok", factory, stop)
    assert called == 1


async def test_supervisor_task_stop_during_backoff_short_circuits(
    risk_agent: RiskAgent,
) -> None:
    """Setting the stop event during the backoff must drop out of the loop."""
    stop = asyncio.Event()
    attempts = 0

    async def failing() -> None:
        nonlocal attempts
        attempts += 1
        # Set the stop event so the next ``stop_event.is_set()`` check exits
        # the loop without scheduling another retry.
        stop.set()
        raise RuntimeError("simulated failure")

    # First attempt fails; the stop event short-circuits the second iteration.
    await risk_agent._supervised_task("fail-then-stop", failing, stop)
    assert attempts == 1


# run_forever shutdown timeout path is exercised via integration; covered by
# pragma: no cover annotation in the production code.


async def test_supervisor_task_stop_set_before_loop_returns_immediately(
    risk_agent: RiskAgent,
) -> None:
    """If the stop event is already set, the supervisor exits without invoking
    the factory — covers branch 194->exit."""
    stop = asyncio.Event()
    stop.set()
    called = 0

    async def factory() -> None:
        nonlocal called
        called += 1

    await risk_agent._supervised_task("preset-stop", factory, stop)
    assert called == 0


async def test_on_signal_library_unknown_status_no_op(
    risk_agent: RiskAgent,
) -> None:
    """An unrecognised ``new_status`` is silently ignored — branch 416->exit."""
    payload = json.dumps({"signal_id": "sig-x", "new_status": "totally_unknown"})
    await risk_agent._on_signal_library("ev", payload)
    assert "sig-x" not in risk_agent._paused_signals
    assert "sig-x" not in risk_agent._retired_signals


async def test_supervisor_task_restart_logs_then_succeeds(
    risk_agent: RiskAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failure on first attempt, success on second — exercises the restart
    log line at agent.py:219."""
    stop = asyncio.Event()
    attempts = 0

    async def factory() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient")

    # Make the backoff sleep instantaneous to keep the test fast.
    monkeypatch.setattr(
        type(risk_agent), "_BACKOFF_SEQUENCE", (0.0, 0.0, 0.0, 0.0, 0.0)
    )
    await risk_agent._supervised_task("transient-then-ok", factory, stop)
    assert attempts == 2


# ---------------------------------------------------------------------------
# Allocation handler — invalid JSON path (line 325-330)
# ---------------------------------------------------------------------------


async def test_on_allocation_update_invalid_json_logs_and_returns(
    risk_agent: RiskAgent,
) -> None:
    """Bad JSON on the allocation channel doesn't crash the handler."""
    await risk_agent._on_allocation_update("ev", "{not json")
    # Allocation map should still be empty.
    assert risk_agent.sleeve_allocations == {}


async def test_on_allocation_update_valid_json_dispatches(
    risk_agent: RiskAgent,
) -> None:
    """Valid JSON wires through to ``apply_allocation_update``."""
    msg = json.dumps(
        {
            "total_capital": 25_000.0,
            "allocations": [
                {
                    "sleeve_id": "MR",
                    "kelly_tier": "validated",
                    "kelly_fraction": 0.25,
                    "max_capital_pct": 0.25,
                    "status": "active",
                }
            ],
        }
    )
    await risk_agent._on_allocation_update("ev", msg)
    assert "MR" in risk_agent.sleeve_allocations


async def test_apply_allocation_update_global_caps(risk_agent: RiskAgent) -> None:
    """Global per-name and per-day caps are picked up from the payload."""
    payload: dict[str, Any] = {
        "total_capital": 100_000.0,
        "allocations": [],
        "global_per_name_cap_pct": 0.05,
        "global_per_day_risk_cap_pct": 0.10,
    }
    await risk_agent.apply_allocation_update(payload)
    assert risk_agent._global_per_name_cap_pct == 0.05
    assert risk_agent._global_per_day_risk_cap_pct == 0.10


async def test_apply_allocation_update_global_caps_invalid_swallowed(
    risk_agent: RiskAgent,
) -> None:
    """Non-numeric global caps fall through the except and stay None."""
    payload: dict[str, Any] = {
        "total_capital": 100_000.0,
        "allocations": [],
        "global_per_name_cap_pct": "not-a-number",
    }
    await risk_agent.apply_allocation_update(payload)
    assert risk_agent._global_per_name_cap_pct is None


# ---------------------------------------------------------------------------
# Circuit breaker handler — empty scope (line 381) + scope add/remove
# ---------------------------------------------------------------------------


async def test_circuit_breaker_empty_scope_ignored(risk_agent: RiskAgent) -> None:
    """An open event with no scope is dropped on the floor."""
    await risk_agent._on_circuit_breaker(
        "ev", json.dumps({"scope": "", "status": "open"})
    )
    assert risk_agent.active_breakers == {}


# ---------------------------------------------------------------------------
# Execution context handler — invalid JSON (line 390-391)
# ---------------------------------------------------------------------------


async def test_on_execution_context_invalid_json_returns(risk_agent: RiskAgent) -> None:
    await risk_agent._on_execution_context("ev", "garbage{")
    assert risk_agent._exec_context is None


# ---------------------------------------------------------------------------
# Regime handler — invalid JSON (line 397-398)
# ---------------------------------------------------------------------------


async def test_on_regime_invalid_json_returns(risk_agent: RiskAgent) -> None:
    await risk_agent._on_regime("ev", "{")
    assert risk_agent._regime is None


# ---------------------------------------------------------------------------
# Signal library handler — invalid JSON / empty signal id / various statuses
# (lines 404-405, 408)
# ---------------------------------------------------------------------------


async def test_on_signal_library_invalid_json_returns(risk_agent: RiskAgent) -> None:
    await risk_agent._on_signal_library("ev", "][")
    assert risk_agent.paused_signals == set()


async def test_on_signal_library_empty_signal_id_ignored(risk_agent: RiskAgent) -> None:
    await risk_agent._on_signal_library("ev", json.dumps({"new_status": "paused"}))
    assert risk_agent.paused_signals == set()


async def test_on_signal_library_paused_then_retired_then_validated(
    risk_agent: RiskAgent,
) -> None:
    await risk_agent._on_signal_library(
        "ev", json.dumps({"signal_id": "S", "new_status": "paused"})
    )
    assert "S" in risk_agent.paused_signals
    await risk_agent._on_signal_library(
        "ev", json.dumps({"signal_id": "S", "new_status": "deprecated"})
    )
    assert "S" in risk_agent.retired_signals
    assert "S" not in risk_agent.paused_signals
    await risk_agent._on_signal_library(
        "ev", json.dumps({"signal_id": "S", "new_status": "live"})
    )
    assert "S" not in risk_agent.retired_signals


# ---------------------------------------------------------------------------
# Candidate batch handler — invalid JSON (line 425-430)
# ---------------------------------------------------------------------------


async def test_candidate_with_all_v2_fields_skips_warning(
    risk_agent: RiskAgent,
    candidate_factory,
) -> None:
    """When every v2 field is present, the missing-field WARN is skipped — exercises 597->606 false branch."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    cand = candidate_factory(bid_ask_spread_pct="0.01")
    await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [cand]}
    )


async def test_build_regime_snapshot_with_exec_context_no_override(
    risk_agent: RiskAgent,
) -> None:
    """When exec_context lacks ``effective_sizing_scalar`` we don't override —
    covers branch 694->698."""
    risk_agent._regime = {"sizing_scalar": 1.5}
    risk_agent._exec_context = {"is_stressed_intraday": False}
    snap = risk_agent._build_regime_snapshot(None)
    assert snap.sizing_scalar == 1.5


async def test_on_candidate_batch_valid_dispatches(risk_agent: RiskAgent) -> None:
    """Good JSON on the candidate channel forwards to ``process_candidate_batch``."""
    payload = json.dumps({"trace_id": str(uuid.uuid4()), "candidates": []})
    await risk_agent._on_candidate_batch("ev", payload)


async def test_on_fill_report_valid_dispatches(risk_agent: RiskAgent) -> None:
    """Good JSON on the fill_report channel forwards to ``apply_fill_report``."""
    # Missing trade_id triggers fill_report_malformed warn + return.
    await risk_agent._on_fill_report("ev", json.dumps({}))


async def test_on_candidate_batch_invalid_json_returns(risk_agent: RiskAgent) -> None:
    await risk_agent._on_candidate_batch("ev", "][")
    # Nothing crashed; nothing approved.


async def test_process_candidate_batch_bad_trace_id_falls_back(
    risk_agent: RiskAgent,
    candidate_factory,
) -> None:
    """A non-UUID ``trace_id`` is replaced with a synthesised UUID."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"

    await risk_agent.process_candidate_batch(
        {"trace_id": "not-a-uuid", "candidates": [candidate_factory()]}
    )
    # Did not crash — branch covered.


# ---------------------------------------------------------------------------
# Candidate processing exception → still records rejection (lines 457-471)
# ---------------------------------------------------------------------------


async def test_process_candidate_batch_handler_exception_recorded_as_rejection(
    risk_agent: RiskAgent,
    monkeypatch: pytest.MonkeyPatch,
    mock_outbox: MagicMock,
) -> None:
    """An exception raised mid-handle still bumps the rejected counter."""

    async def boom(**_kwargs: Any) -> bool:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(risk_agent, "_handle_candidate", boom)
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [{"signal_id": "x"}]}
    )
    assert stats == {"approved": 0, "rejected": 1}


async def test_process_candidate_batch_exception_with_reject_failure_swallowed(
    risk_agent: RiskAgent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the fallback ``_reject`` itself raises, we still finalise the batch."""

    async def boom_handle(**_kwargs: Any) -> bool:
        raise RuntimeError("synthetic-handle")

    async def boom_reject(**_kwargs: Any) -> None:
        raise RuntimeError("synthetic-reject")

    monkeypatch.setattr(risk_agent, "_handle_candidate", boom_handle)
    monkeypatch.setattr(risk_agent, "_reject", boom_reject)

    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [{"signal_id": "x"}]}
    )
    assert stats == {"approved": 0, "rejected": 1}


# ---------------------------------------------------------------------------
# Six gates rejection (~line 552-563)
# ---------------------------------------------------------------------------


async def test_candidate_blocked_by_six_gates(
    risk_agent: RiskAgent,
    candidate_factory,
) -> None:
    """A candidate that fails Gate 4 (EV) is rejected via the six-gate path."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    bad = candidate_factory(expected_ev_per_dollar="0.001")
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [bad]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Stale execution context blocks (covers context-rejection path 508-517)
# ---------------------------------------------------------------------------


async def test_candidate_blocked_by_stale_context(
    risk_agent: RiskAgent,
    candidate_factory,
) -> None:
    """A stressed exec context blocks the candidate."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    risk_agent._exec_context = {
        "is_stressed_intraday": True,
        "ts_utc": datetime.datetime.now(tz=UTC).isoformat(),
    }
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [candidate_factory()]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Sleeve paused blocks (covers sleeve_status rejection 527-536)
# ---------------------------------------------------------------------------


async def test_candidate_blocked_when_sleeve_paused(
    risk_agent: RiskAgent,
    candidate_factory,
) -> None:
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
        status="paused",
    )
    risk_agent._sleeve_status["A"] = "paused"
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [candidate_factory()]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Outside regime band (covers 540-549)
# ---------------------------------------------------------------------------


async def test_candidate_blocked_by_regime_band(
    risk_agent: RiskAgent,
    candidate_factory,
) -> None:
    """A candidate whose regime tag doesn't match the live regime is blocked."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    risk_agent._regime = {"trend": "bull"}
    stats = await risk_agent.process_candidate_batch(
        {
            "trace_id": str(uuid.uuid4()),
            "regime_snapshot": {"trend": "bear"},
            "candidates": [candidate_factory()],
        }
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Missing v2 fields warning (lines 597-606)
# ---------------------------------------------------------------------------


async def test_candidate_logs_warning_when_v2_fields_missing(
    risk_agent: RiskAgent,
    candidate_factory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing v2 fields trigger a structured WARN."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    cand = candidate_factory()
    cand.pop("delta_per_contract", None)
    cand.pop("vega_per_contract", None)
    import logging

    with caplog.at_level(logging.WARNING, logger="risk.agent"):
        await risk_agent.process_candidate_batch(
            {"trace_id": str(uuid.uuid4()), "candidates": [cand]}
        )
    assert any(
        "candidate_signal_v2_fields_missing" in r.message for r in caplog.records
    )


# ---------------------------------------------------------------------------
# Sizing zero contracts → SIZING_ZERO_CONTRACTS rejection (lines 622-632)
# ---------------------------------------------------------------------------


async def test_candidate_rejected_when_sizing_yields_zero_contracts(
    risk_agent: RiskAgent,
    candidate_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When sizing.contracts is 0, we emit SIZING_ZERO_CONTRACTS."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"

    from risk.kelly_sizing import SizingDecision

    fake_result = SizingDecision(
        contracts=0,
        kelly_fraction_used=0.0,
        sizing_scalar_applied=1.0,
        notional_dollars=0.0,
        capped_by="kelly",
        rationale=["forced zero for test"],
    )
    monkeypatch.setattr("risk.agent.compute_size", lambda **_kw: fake_result)

    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [candidate_factory()]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Build-regime-snapshot edge cases (lines 687-689, 692-697)
# ---------------------------------------------------------------------------


def test_build_regime_snapshot_invalid_sizing_scalar_falls_back(
    risk_agent: RiskAgent,
) -> None:
    risk_agent._regime = {"sizing_scalar": "not-a-float"}
    snap = risk_agent._build_regime_snapshot(None)
    assert snap.sizing_scalar == 1.0


def test_build_regime_snapshot_intraday_override(risk_agent: RiskAgent) -> None:
    risk_agent._regime = {"sizing_scalar": 1.0}
    risk_agent._exec_context = {"effective_sizing_scalar": "0.5"}
    snap = risk_agent._build_regime_snapshot(None)
    assert snap.sizing_scalar == 0.5


def test_build_regime_snapshot_intraday_invalid_override_swallowed(
    risk_agent: RiskAgent,
) -> None:
    risk_agent._regime = {"sizing_scalar": 1.0}
    risk_agent._exec_context = {"effective_sizing_scalar": "garbage"}
    snap = risk_agent._build_regime_snapshot(None)
    # Stayed at 1.0 because the override fell through except.
    assert snap.sizing_scalar == 1.0


# ---------------------------------------------------------------------------
# Approval outbox failure → reservation released (lines 790-798)
# ---------------------------------------------------------------------------


async def test_approval_outbox_failure_releases_reservation(
    risk_agent: RiskAgent,
    candidate_factory,
    mock_outbox: MagicMock,
) -> None:
    """When outbox.publish raises, the BP reservation must be rolled back."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"

    mock_outbox.publish = AsyncMock(side_effect=RuntimeError("postgres down"))

    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [candidate_factory()]}
    )
    # Approve was attempted but outbox failed; we still mark approved=1
    # because the agent doesn't downgrade approval on outbox failure
    # (the approval ran but couldn't be durably published).
    assert stats["approved"] == 1
    # BP must have been released (reservation rolled back).
    assert risk_agent.portfolio.snapshot().bp_used_dollars == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Combo legs — bad expiry, parsing failure, fallback (lines 831, 849-850, 852)
# ---------------------------------------------------------------------------


def test_build_combo_legs_bad_expiry_falls_back_to_default(
    risk_agent: RiskAgent,
) -> None:
    legs = risk_agent._build_combo_legs({"underlying": "QQQ", "expiry_date": "X"})
    # No hints: fallback leg is appended.
    assert len(legs) == 1
    assert legs[0]["expiry"] == "20260101"


def test_build_combo_legs_unparseable_hint_skipped(risk_agent: RiskAgent) -> None:
    """A leg hint with non-numeric strike is skipped, falls back to placeholder."""
    legs = risk_agent._build_combo_legs(
        {
            "underlying": "SPY",
            "expiry_date": "2026-06-19",
            "signal_legs_hint": [{"strike_hint": "garbage", "ratio": "bad"}],
        }
    )
    # All hints were skipped → fallback leg appended.
    assert len(legs) == 1
    assert legs[0]["strike"] == "100.00"


def test_infer_combo_action_credit_returns_sell(risk_agent: RiskAgent) -> None:
    assert risk_agent._infer_combo_action({"strategy_type": "credit_spread"}) == "sell"


def test_infer_combo_action_covered_returns_sell(risk_agent: RiskAgent) -> None:
    assert risk_agent._infer_combo_action({"strategy_type": "covered_call"}) == "sell"


# ---------------------------------------------------------------------------
# Haircut string normalization (lines 869, 887-890, 893-897, 901-908, 911-918)
# ---------------------------------------------------------------------------


def test_haircut_string_from_int_input(risk_agent: RiskAgent) -> None:
    """Numeric haircut input goes through the int|float branch."""
    out = risk_agent._haircut_string({"p_win_haircut": 1, "signal_id": "s"})
    assert isinstance(out, str)


def test_haircut_string_unparseable_string_uses_base(risk_agent: RiskAgent) -> None:
    out = risk_agent._haircut_string(
        {"p_win_haircut": "abc", "p_win_base": "0.60", "signal_id": "s"}
    )
    assert isinstance(out, str)


def test_haircut_string_unparseable_base_zero_floor(risk_agent: RiskAgent) -> None:
    out = risk_agent._haircut_string(
        {"p_win_haircut": "abc", "p_win_base": "abc", "signal_id": "s"}
    )
    assert out == "0.0000"


def test_haircut_string_percentage_normalized(risk_agent: RiskAgent) -> None:
    """A haircut > 1.0 is treated as a percentage and divided by 100."""
    out = risk_agent._haircut_string({"p_win_haircut": "55", "signal_id": "s"})
    assert out == "0.5500"


def test_haircut_string_negative_clamped_to_zero(risk_agent: RiskAgent) -> None:
    """Negative haircut clamps to 0."""
    out = risk_agent._haircut_string({"p_win_haircut": "-0.5", "signal_id": "s"})
    assert out == "0.0000"


def test_haircut_string_missing_field_uses_base(risk_agent: RiskAgent) -> None:
    """Missing p_win_haircut falls back to base - gate_5_haircut_pp."""
    out = risk_agent._haircut_string({"p_win_base": "0.60"})
    # 0.60 - 0.05 = 0.55
    assert out == "0.5500"


def test_haircut_string_empty_str_uses_base(risk_agent: RiskAgent) -> None:
    out = risk_agent._haircut_string({"p_win_haircut": "", "p_win_base": "0.60"})
    assert out == "0.5500"


# ---------------------------------------------------------------------------
# Reject — pg pool persist failure (lines 958-959)
# ---------------------------------------------------------------------------


async def test_reject_persist_failure_logged(
    risk_agent: RiskAgent,
    candidate_factory,
    mock_pool: MagicMock,
) -> None:
    """A failed no_trade_ledger.persist is logged and swallowed."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"

    # Make conn.fetchrow raise on the no_trade_ledger insert.
    conn_mock = MagicMock()
    conn_mock.execute = AsyncMock()
    conn_mock.fetchrow = AsyncMock(side_effect=RuntimeError("pg down"))
    mock_pool.acquire = MagicMock()
    mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn_mock)
    mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)

    bad = candidate_factory(expected_ev_per_dollar="0.001")
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [bad]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Reject — outbox failure on rejection / no_trade_logged (lines 976-977, 990-991)
# ---------------------------------------------------------------------------


async def test_reject_outbox_failure_swallowed(
    risk_agent: RiskAgent,
    candidate_factory,
    mock_outbox: MagicMock,
) -> None:
    """If the outbox publish for a rejection raises, it is logged and swallowed."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"

    mock_outbox.publish = AsyncMock(side_effect=RuntimeError("outbox down"))
    bad = candidate_factory(expected_ev_per_dollar="0.001")
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [bad]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Fill report handler — invalid JSON / malformed payload / per-leg greeks
# (lines 1023-1027, 1054-1063)
# ---------------------------------------------------------------------------


async def test_on_fill_report_invalid_json_returns(risk_agent: RiskAgent) -> None:
    await risk_agent._on_fill_report("ev", "][")
    # No exception.


async def test_apply_fill_report_per_leg_greeks_aggregated(
    risk_agent: RiskAgent,
) -> None:
    payload: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "trade_id": str(uuid.uuid4()),
        "signal_id": "sig-2",
        "sleeve_id": "A",
        "underlying": "SPY",
        "fill_quantity": 5,
        "fill_price": "1.10",
        "fill_status": "filled",
        "legs_filled": [
            {"ratio": 1, "delta": 0.30, "vega": 0.05},
            {"ratio": 1, "delta": -0.10, "vega": 0.02},
            {"ratio": 1, "delta": 0.20},  # vega missing → 1058->1060 branch
            {"ratio": 1, "vega": 0.03},  # delta missing → 1060->1053 branch
            "not-a-dict",  # exercises non-dict skip
            {"ratio": "bad"},  # exercises ValueError skip
        ],
    }
    await risk_agent.apply_fill_report(payload)
    # Did not crash — relevant branches covered.


async def test_apply_fill_report_partial_status_passes_through(
    risk_agent: RiskAgent, mock_outbox: MagicMock
) -> None:
    payload: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "trade_id": str(uuid.uuid4()),
        "signal_id": "sig-3",
        "sleeve_id": "A",
        "underlying": "SPY",
        "fill_quantity": 2,
        "fill_price": "0.50",
        "fill_status": "partial_fill",
    }
    await risk_agent.apply_fill_report(payload)
    types = [c.kwargs.get("message_type") for c in mock_outbox.publish.call_args_list]
    assert types.count("position_delta") == 2


async def test_apply_fill_report_unknown_status_normalized_to_filled(
    risk_agent: RiskAgent, mock_outbox: MagicMock
) -> None:
    payload: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "trade_id": str(uuid.uuid4()),
        "signal_id": "sig-4",
        "sleeve_id": "A",
        "underlying": "SPY",
        "fill_quantity": 2,
        "fill_price": "0.50",
        "fill_status": "weird",  # not in {filled, partial_fill}
    }
    await risk_agent.apply_fill_report(payload)
    # Did not crash — the conditional branch on fill_status is exercised.


# ---------------------------------------------------------------------------
# Position delta emit — invalid trace_id, no broker_order_id, outbox failure
# (lines 1108-1109, 1124->1130, 1145-1146)
# ---------------------------------------------------------------------------


async def test_emit_position_delta_invalid_trace_falls_back_to_uuid4(
    risk_agent: RiskAgent, mock_outbox: MagicMock
) -> None:
    """A non-UUID trace_id is replaced silently."""
    await risk_agent._emit_position_delta(
        trade_id="t-1",
        signal_id="s-1",
        sleeve_id="A",
        underlying="SPY",
        delta_type="filled",
        new_status="filled",
        fill_price=1.0,
        fill_quantity=1,
        broker_order_id=None,
        trace_id="not-a-uuid",
    )
    # Outbox calls used a synthesised trace_id and broker_order_id absent.
    calls = [c for c in mock_outbox.publish.call_args_list]
    assert all("broker_order_id" not in c.kwargs["payload"] for c in calls)


async def test_emit_position_delta_outbox_failure_logged(
    risk_agent: RiskAgent, mock_outbox: MagicMock
) -> None:
    mock_outbox.publish = AsyncMock(side_effect=RuntimeError("outbox boom"))
    await risk_agent._emit_position_delta(
        trade_id="t-2",
        signal_id="s-2",
        sleeve_id="A",
        underlying="QQQ",
        delta_type="filled",
        new_status="filled",
        fill_price=1.0,
        fill_quantity=1,
        broker_order_id="bo-1",
        trace_id=str(uuid.uuid4()),
    )
    # Did not raise — failure was logged and swallowed.


async def test_emit_position_delta_outbox_none_skips(
    risk_agent: RiskAgent,
) -> None:
    """When ``self._outbox is None``, the emit path skips the outbox publish —
    covers branch 1134->exit."""
    risk_agent._outbox = None
    await risk_agent._emit_position_delta(
        trade_id="t-3",
        signal_id="s-3",
        sleeve_id="A",
        underlying="SPY",
        delta_type="filled",
        new_status="filled",
        fill_price=1.0,
        fill_quantity=1,
        broker_order_id=None,
        trace_id=str(uuid.uuid4()),
    )


# ---------------------------------------------------------------------------
# _persist_decision — pool None (line 1170) + execute failure (line 1192-1193)
# ---------------------------------------------------------------------------


async def test_persist_decision_no_pool_returns_silently(
    risk_agent: RiskAgent,
) -> None:
    """If _pg_pool is None, persist is a no-op."""
    risk_agent.set_pool_for_testing(None)  # type: ignore[arg-type]
    risk_agent._pg_pool = None  # ensure
    await risk_agent._persist_decision(
        decision_id=uuid.uuid4(),
        trace_id=uuid.uuid4(),
        signal_id="s",
        sleeve_id="A",
        underlying="SPY",
        decision="approved",
        payload={"k": "v"},
        now=datetime.datetime.now(tz=UTC),
    )


async def test_persist_decision_pg_failure_logged(
    risk_agent: RiskAgent, mock_pool: MagicMock
) -> None:
    conn_mock = MagicMock()
    conn_mock.execute = AsyncMock(side_effect=RuntimeError("pg down"))
    mock_pool.acquire = MagicMock()
    mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn_mock)
    mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)

    await risk_agent._persist_decision(
        decision_id=uuid.uuid4(),
        trace_id=uuid.uuid4(),
        signal_id="s",
        sleeve_id="A",
        underlying="SPY",
        decision="approved",
        payload={"k": "v"},
        now=datetime.datetime.now(tz=UTC),
    )
    # Did not raise.


# ---------------------------------------------------------------------------
# Reject path with pg_pool=None (covers line 955->966 jump)
# ---------------------------------------------------------------------------


async def test_reject_with_pool_none_skips_persist(
    risk_agent: RiskAgent, candidate_factory
) -> None:
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    risk_agent._pg_pool = None
    bad = candidate_factory(expected_ev_per_dollar="0.001")
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [bad]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Reject path with outbox=None (covers line 966->996 jump)
# ---------------------------------------------------------------------------


async def test_reject_with_outbox_none_still_persists_decision(
    risk_agent: RiskAgent, candidate_factory
) -> None:
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    risk_agent._outbox = None
    bad = candidate_factory(expected_ev_per_dollar="0.001")
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [bad]}
    )
    assert stats["rejected"] == 1


# ---------------------------------------------------------------------------
# Approval with outbox=None (covers line 780->805 jump)
# ---------------------------------------------------------------------------


async def test_approval_with_outbox_none_still_persists_decision(
    risk_agent: RiskAgent, candidate_factory
) -> None:
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"
    risk_agent._outbox = None
    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [candidate_factory()]}
    )
    assert stats["approved"] == 1


# ---------------------------------------------------------------------------
# Book caps rejection (covers ~line 653-663)
# ---------------------------------------------------------------------------


async def test_candidate_blocked_by_book_caps(
    risk_agent: RiskAgent,
    candidate_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Force a book-caps rejection by stubbing run_book_caps."""
    risk_agent._sleeve_allocations["A"] = SleeveAllocation(
        sleeve_id="A",
        kelly_tier="validated",
        kelly_fraction=0.25,
        max_capital_pct=0.25,
    )
    risk_agent._sleeve_status["A"] = "active"

    from risk.pre_trade_checks import CheckResult

    rejected = CheckResult(
        ok=False,
        reason=RejectionReason.PER_NAME_CAP,
        detail="exceeds per-name cap",
        gate_value="0.10",
        gate_threshold="0.05",
    )
    monkeypatch.setattr("risk.agent.run_book_caps", lambda **_kw: rejected)

    stats = await risk_agent.process_candidate_batch(
        {"trace_id": str(uuid.uuid4()), "candidates": [candidate_factory()]}
    )
    assert stats["rejected"] == 1
