from __future__ import annotations

from typing import Any

from optionsr_hypothesis.models import ProposalSource
from optionsr_hypothesis.proposer import (
    DEFAULT_PER_SLEEVE_CAP,
    SleeveSnapshot,
    bayesian_local,
    hypothesis_summary,
    llm_fallback,
    performance_gap,
    propose_for_all_sleeves,
    propose_for_sleeve,
    regime_shift,
)


def test_bayesian_local_generates_pairs(snapshot_a: SleeveSnapshot):
    out = bayesian_local(snapshot_a)
    assert out
    assert all(h.source == ProposalSource.BAYESIAN for h in out)
    assert all(h.sleeve_id == "A" for h in out)
    # At least some have lookback in the delta
    assert any("lookback" in h.param_delta for h in out)


def test_bayesian_local_skips_non_numeric_lock():
    snap = SleeveSnapshot(
        sleeve_id="A",
        current_lock={"lookback": "not-a-number", "ema_fib_variant": 21,
                      "ensemble_agreement_pct": 0.7},
        last_30d_sharpe=1.0, locked_sharpe=1.0,
        closest_failing_gate=None,
        realised_vol_30d=0.18, training_regime_vol=0.18,
        gate_observed={},
    )
    out = bayesian_local(snap)
    # At least the numeric ones should still produce candidates
    assert out
    assert all("lookback" not in h.param_delta or isinstance(h.param_delta["lookback"], int)
               for h in out)


def test_bayesian_local_unknown_sleeve_returns_empty():
    snap = SleeveSnapshot(
        sleeve_id="UNKNOWN",
        current_lock={"lookback": 60},
        last_30d_sharpe=1.0, locked_sharpe=1.0,
        closest_failing_gate=None,
        realised_vol_30d=0.18, training_regime_vol=0.18,
        gate_observed={},
    )
    assert bayesian_local(snap) == []


def test_performance_gap_targets_sharpe_in_a(snapshot_a: SleeveSnapshot):
    out = performance_gap(snapshot_a)
    assert out
    assert all(h.source == ProposalSource.GAP for h in out)


def test_performance_gap_no_failing_gate_returns_empty(snapshot_a: SleeveSnapshot):
    snap = SleeveSnapshot(**{**snapshot_a.__dict__, "closest_failing_gate": None})
    assert performance_gap(snap) == []


def test_performance_gap_targets_hit_for_mr(snapshot_mr: SleeveSnapshot):
    out = performance_gap(snapshot_mr)
    assert out
    assert any("rsi" in k for h in out for k in h.param_delta)


def test_regime_shift_triggers_when_vol_changes(snapshot_a: SleeveSnapshot):
    snap = SleeveSnapshot(**{**snapshot_a.__dict__, "realised_vol_30d": 0.40,
                             "training_regime_vol": 0.18})
    out = regime_shift(snap)
    assert out
    assert all(h.source == ProposalSource.REGIME for h in out)


def test_regime_shift_quiet_when_ratio_is_one(snapshot_a: SleeveSnapshot):
    snap = SleeveSnapshot(**{**snapshot_a.__dict__, "realised_vol_30d": 0.18,
                             "training_regime_vol": 0.18})
    assert regime_shift(snap) == []


def test_regime_shift_falling_vol_widens_lookback(snapshot_a: SleeveSnapshot):
    snap = SleeveSnapshot(**{**snapshot_a.__dict__, "realised_vol_30d": 0.05,
                             "training_regime_vol": 0.20})
    out = regime_shift(snap)
    assert out
    h = next(h for h in out if "lookback" in h.param_delta)
    assert h.param_delta["lookback"] > snap.current_lock["lookback"]


def test_regime_shift_zero_train_vol_returns_empty(snapshot_a: SleeveSnapshot):
    snap = SleeveSnapshot(**{**snapshot_a.__dict__, "training_regime_vol": 0.0})
    assert regime_shift(snap) == []


class _FakeLLM:
    def __init__(self, payload: dict[str, Any] | None = None,
                 raise_exc: Exception | None = None) -> None:
        self.payload = payload or {}
        self.raise_exc = raise_exc

    def propose(self, snapshot: SleeveSnapshot, *, max_tokens: int) -> dict[str, Any]:
        if self.raise_exc:
            raise self.raise_exc
        return self.payload


def test_llm_fallback_skipped_when_no_client(snapshot_a: SleeveSnapshot):
    assert llm_fallback(snapshot_a, client=None, token_budget=1000) == []


def test_llm_fallback_skipped_when_budget_zero(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM({"param_delta": {"lookback": 70}})
    assert llm_fallback(snapshot_a, client=fake, token_budget=0) == []


def test_llm_fallback_passes_through_valid_proposal(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM({
        "param_delta": {"lookback": 80, "ensemble_agreement_pct": 0.75},
        "rationale": "LLM thinks this works",
        "risk": "low",
        "expected_improvement": 0.07,
    })
    out = llm_fallback(snapshot_a, client=fake, token_budget=5000)
    assert len(out) == 1
    h = out[0]
    assert h.source == ProposalSource.LLM
    assert "lookback" in h.param_delta
    assert h.expected_improvement == 0.07


def test_llm_fallback_filters_off_allowlist_keys(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM({"param_delta": {"sharpe_floor": 0.5, "lookback": 70}})
    out = llm_fallback(snapshot_a, client=fake, token_budget=5000)
    assert len(out) == 1
    assert out[0].param_delta == {"lookback": 70}


def test_llm_fallback_returns_empty_when_all_keys_filtered(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM({"param_delta": {"sharpe_floor": 0.5}})
    assert llm_fallback(snapshot_a, client=fake, token_budget=5000) == []


def test_llm_fallback_handles_exception(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM(raise_exc=RuntimeError("api down"))
    assert llm_fallback(snapshot_a, client=fake, token_budget=5000) == []


def test_llm_fallback_handles_bad_expected_improvement(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM({
        "param_delta": {"lookback": 70},
        "expected_improvement": "nonsense",
    })
    out = llm_fallback(snapshot_a, client=fake, token_budget=5000)
    assert out
    assert -0.5 <= out[0].expected_improvement <= 0.5


def test_llm_fallback_clips_extreme_expected_improvement(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM({"param_delta": {"lookback": 70}, "expected_improvement": 5.0})
    out = llm_fallback(snapshot_a, client=fake, token_budget=5000)
    assert out[0].expected_improvement == 0.5


def test_llm_fallback_empty_delta_returns_empty(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM({"param_delta": {}})
    assert llm_fallback(snapshot_a, client=fake, token_budget=5000) == []


def test_propose_for_sleeve_caps_to_n(snapshot_a: SleeveSnapshot):
    out = propose_for_sleeve(snapshot_a, cap=DEFAULT_PER_SLEEVE_CAP)
    assert len(out) <= DEFAULT_PER_SLEEVE_CAP


def test_propose_for_sleeve_dedupes_by_fingerprint(snapshot_a: SleeveSnapshot):
    # Run with both bayesian and gap producing a delta on the same key/value
    out = propose_for_sleeve(snapshot_a, cap=10)
    fingerprints = {h.fingerprint() for h in out}
    assert len(fingerprints) == len(out)


def test_propose_for_all_sleeves_aggregates(snapshot_a: SleeveSnapshot,
                                            snapshot_mr: SleeveSnapshot):
    out = propose_for_all_sleeves([snapshot_a, snapshot_mr])
    assert any(h.sleeve_id == "A" for h in out)
    assert any(h.sleeve_id == "MR" for h in out)


def test_hypothesis_summary_counts(snapshot_a: SleeveSnapshot):
    out = propose_for_sleeve(snapshot_a, cap=10)
    summary = hypothesis_summary(out)
    assert sum(summary.values()) == len(out)


def test_propose_for_all_sleeves_consumes_llm_budget(snapshot_a: SleeveSnapshot):
    fake = _FakeLLM({
        "param_delta": {"lookback": 71},
        "rationale": "x",
        "risk": "low",
        "expected_improvement": 0.05,
    })
    out = propose_for_all_sleeves(
        [snapshot_a, snapshot_a, snapshot_a],
        llm=fake,
        llm_token_budget=2000,
        cap_per_sleeve=4,
    )
    llm_count = sum(1 for h in out if h.source == ProposalSource.LLM)
    # Budget should run out after first call (1500 token approx spend)
    assert llm_count <= 2
