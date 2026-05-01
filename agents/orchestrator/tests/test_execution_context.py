"""Tests for orchestrator.execution_context."""

from __future__ import annotations

import datetime
import uuid

from orchestrator.execution_context import (
    ExecutionContextState,
    build_execution_context_from_regime,
    build_execution_context_manual_halt,
)

UTC = datetime.UTC


def _make_regime_payload(**overrides: object) -> dict[str, object]:
    """Build a minimal valid regime_update payload."""
    base: dict[str, object] = {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": "2026-05-04T20:20:00+00:00",
        "as_of_date": "2026-05-04",
        "as_of_ts": "2026-05-04T20:20:00+00:00",
        "vol_level": "normal",
        "term_structure": "contango",
        "trajectory": "stable",
        "trend": "bull",
        "state_hmm": 0,
        "state_posterior": [0.8, 0.15, 0.05],
        "confidence": 0.8,
        "transitioned": False,
        "death_cross": False,
        "vix_elevated": False,
    }
    base.update(overrides)
    return base


class TestBuildFromRegime:
    def test_normal_regime_not_stressed(self) -> None:
        payload = _make_regime_payload()
        ctx = build_execution_context_from_regime(payload)
        assert ctx.is_stressed is False
        assert ctx.stress_reason is None
        assert ctx.effective_sizing_scalar == 1.0

    def test_vix_elevated_is_stressed(self) -> None:
        payload = _make_regime_payload(vix_elevated=True)
        ctx = build_execution_context_from_regime(payload)
        assert ctx.is_stressed is True
        assert ctx.stress_reason is not None
        assert "VIX >= 25" in ctx.stress_reason
        assert ctx.effective_sizing_scalar == 1.50

    def test_death_cross_is_stressed(self) -> None:
        payload = _make_regime_payload(death_cross=True)
        ctx = build_execution_context_from_regime(payload)
        assert ctx.is_stressed is True
        assert "death_cross" in (ctx.stress_reason or "")
        assert ctx.effective_sizing_scalar == 0.25

    def test_death_cross_takes_priority_over_vix(self) -> None:
        # death_cross scalar (0.25) is more conservative than vix (1.5)
        payload = _make_regime_payload(death_cross=True, vix_elevated=True)
        ctx = build_execution_context_from_regime(payload)
        assert ctx.effective_sizing_scalar == 0.25  # death_cross branch

    def test_extreme_vol_level_is_stressed(self) -> None:
        payload = _make_regime_payload(vol_level="extreme")
        ctx = build_execution_context_from_regime(payload)
        assert ctx.is_stressed is True

    def test_trace_id_propagated(self) -> None:
        original_trace = str(uuid.uuid4())
        payload = _make_regime_payload(trace_id=original_trace)
        ctx = build_execution_context_from_regime(payload)
        assert str(ctx.trace_id) == original_trace

    def test_invalid_trace_id_generates_new_one(self) -> None:
        payload = _make_regime_payload(trace_id="not-a-uuid")
        ctx = build_execution_context_from_regime(payload)
        assert isinstance(ctx.trace_id, uuid.UUID)

    def test_bar_close_ts_parsed(self) -> None:
        ts = "2026-05-04T20:20:00+00:00"
        payload = _make_regime_payload(as_of_ts=ts)
        ctx = build_execution_context_from_regime(payload)
        assert ctx.bar_close_ts.year == 2026
        assert ctx.bar_close_ts.month == 5

    def test_invalid_ts_defaults_to_now(self) -> None:
        payload = _make_regime_payload(as_of_ts="not-a-timestamp")
        before = datetime.datetime.now(tz=UTC)
        ctx = build_execution_context_from_regime(payload)
        after = datetime.datetime.now(tz=UTC)
        assert before <= ctx.bar_close_ts <= after

    def test_missing_all_stress_fields_gives_clean_context(self) -> None:
        payload = {}
        ctx = build_execution_context_from_regime(payload)
        assert ctx.is_stressed is False
        assert ctx.effective_sizing_scalar == 1.0


class TestBuildManualHalt:
    def test_manual_halt_is_stressed(self) -> None:
        ctx = build_execution_context_manual_halt("news event")
        assert ctx.is_stressed is True
        assert ctx.stress_reason == "news event"
        assert ctx.effective_sizing_scalar == 0.0

    def test_manual_halt_uses_provided_override_type(self) -> None:
        ctx = build_execution_context_manual_halt("circuit halt", override_type="circuit_halt")
        assert ctx.regime_override == "circuit_halt"

    def test_manual_halt_uses_provided_trace_id(self) -> None:
        tid = uuid.uuid4()
        ctx = build_execution_context_manual_halt("test", trace_id=tid)
        assert ctx.trace_id == tid

    def test_manual_halt_generates_trace_id_if_none(self) -> None:
        ctx = build_execution_context_manual_halt("test")
        assert isinstance(ctx.trace_id, uuid.UUID)


class TestExecutionContextStatePayload:
    def test_payload_schema_conformance(self) -> None:
        ctx = ExecutionContextState(
            bar_close_ts=datetime.datetime(2026, 5, 4, 20, 20, tzinfo=UTC),
            is_stressed=False,
            vix_spot=15.0,
            spx_1min_return=0.0,
            stress_reason=None,
            regime_override=None,
            effective_sizing_scalar=1.0,
            trace_id=uuid.uuid4(),
        )
        payload = ctx.to_outbox_payload()
        required = {
            "trace_id",
            "schema_version",
            "emitted_at",
            "bar_close_ts",
            "is_stressed_intraday",
            "vix_spot",
            "spx_1min_return",
        }
        assert required.issubset(payload.keys())
        assert payload["schema_version"] == 1
        assert isinstance(payload["is_stressed_intraday"], bool)

    def test_vix_spot_decimal_string_format(self) -> None:
        ctx = ExecutionContextState(
            bar_close_ts=datetime.datetime(2026, 5, 4, 20, 20, tzinfo=UTC),
            is_stressed=True,
            vix_spot=25.5,
            spx_1min_return=-0.0012,
            stress_reason="VIX >= 25",
            regime_override="vix_spike",
            effective_sizing_scalar=1.50,
            trace_id=uuid.uuid4(),
        )
        payload = ctx.to_outbox_payload()
        vix_str = str(payload["vix_spot"])
        assert "." in vix_str

    def test_none_regime_override_becomes_none_string(self) -> None:
        ctx = ExecutionContextState(
            bar_close_ts=datetime.datetime(2026, 5, 4, 20, 20, tzinfo=UTC),
            is_stressed=False,
            vix_spot=15.0,
            spx_1min_return=0.0,
            stress_reason=None,
            regime_override=None,
            effective_sizing_scalar=1.0,
            trace_id=uuid.uuid4(),
        )
        payload = ctx.to_outbox_payload()
        # Schema allows "none" string per execution_context_update.v1.json
        assert payload["regime_override"] == "none"
