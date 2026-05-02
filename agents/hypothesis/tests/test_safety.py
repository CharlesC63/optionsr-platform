"""Comprehensive coverage on safety.py — every branch is exercised."""

from __future__ import annotations

import datetime

import pytest

from optionsr_hypothesis.models import Hypothesis, ProposalSource, RunRecord, Verdict
from optionsr_hypothesis.safety import (
    GATE_THRESHOLD_KEYS,
    KERNEL_LIMITATION_NOTE,
    MAX_PRS_GLOBAL_7D,
    MAX_PRS_PER_SLEEVE_7D,
    SLEEVE_MUTABLE_PARAMS,
    SafetyDecision,
    can_open_pr,
    check_cooling_period,
    check_earnings_blackout,
    check_manual_pause,
    check_param_allowlist,
    check_rate_limits,
    check_vix_blackout,
)
from tests.conftest import make_history

UTC = datetime.UTC


# ---- SafetyDecision helpers ----


def test_safety_decision_helpers():
    assert SafetyDecision.ok().allowed is True
    assert SafetyDecision.ok("x").reason == "x"
    assert SafetyDecision.ok().reason == "passed"
    block = SafetyDecision.block("nope")
    assert not block.allowed
    assert block.reason == "nope"


# ---- VIX blackout ----


def test_vix_blackout_below_ceiling():
    d = check_vix_blackout(20.0)
    assert d.allowed
    assert "20.00" in d.reason


def test_vix_blackout_at_ceiling():
    d = check_vix_blackout(35.0)
    assert d.allowed  # boundary inclusive at 35.0


def test_vix_blackout_above_ceiling():
    d = check_vix_blackout(36.0)
    assert not d.allowed
    assert "blackout" in d.reason


def test_vix_blackout_missing_data():
    d = check_vix_blackout(None)
    assert not d.allowed
    assert "unavailable" in d.reason


# ---- Manual pause ----


def test_manual_pause_off():
    assert check_manual_pause(False).allowed


def test_manual_pause_on():
    d = check_manual_pause(True)
    assert not d.allowed
    assert "pause" in d.reason


# ---- Param allowlist ----


def _hyp(sleeve: str, delta: dict) -> Hypothesis:
    return Hypothesis(
        sleeve_id=sleeve,
        source=ProposalSource.BAYESIAN,
        param_delta=delta,
        rationale="r",
        expected_improvement=0.05,
        risk_to_existing_lock="low",
    )


def test_param_allowlist_unknown_sleeve():
    h = _hyp("UNKNOWN", {"foo": 1})
    d = check_param_allowlist(h)
    assert not d.allowed
    assert "no mutable-param allowlist" in d.reason


def test_param_allowlist_blocks_gate_threshold():
    h = _hyp("A", {"sharpe_floor": 1.5})
    d = check_param_allowlist(h)
    assert not d.allowed
    assert "gate thresholds" in d.reason


@pytest.mark.parametrize("forbidden_key", sorted(GATE_THRESHOLD_KEYS))
def test_param_allowlist_blocks_every_gate_key(forbidden_key: str):
    h = _hyp("A", {forbidden_key: 1.0})
    d = check_param_allowlist(h)
    assert not d.allowed


def test_param_allowlist_blocks_off_allowlist_key():
    h = _hyp("A", {"random_thing": 1})
    d = check_param_allowlist(h)
    assert not d.allowed
    assert "non-mutable" in d.reason


def test_param_allowlist_passes_for_each_sleeve():
    for sleeve, allowed in SLEEVE_MUTABLE_PARAMS.items():
        any_key = next(iter(allowed))
        h = _hyp(sleeve, {any_key: 1})
        d = check_param_allowlist(h)
        assert d.allowed, f"sleeve {sleeve} key {any_key}"


# ---- Rate limits ----


def test_rate_limit_no_history(now: datetime.datetime):
    d = check_rate_limits("A", [], now=now)
    assert d.allowed


def test_rate_limit_under_sleeve_cap(now: datetime.datetime):
    history = make_history("A", days_ago=2, count=MAX_PRS_PER_SLEEVE_7D - 1, now_dt=now)
    d = check_rate_limits("A", history, now=now)
    assert d.allowed


def test_rate_limit_at_sleeve_cap(now: datetime.datetime):
    history = make_history("A", days_ago=2, count=MAX_PRS_PER_SLEEVE_7D, now_dt=now)
    d = check_rate_limits("A", history, now=now)
    assert not d.allowed
    assert "sleeve A" in d.reason


def test_rate_limit_outside_window(now: datetime.datetime):
    # 30d ago — outside the 7d window
    history = make_history("A", days_ago=30, count=MAX_PRS_PER_SLEEVE_7D, now_dt=now)
    d = check_rate_limits("A", history, now=now)
    assert d.allowed


def test_rate_limit_global_cap(now: datetime.datetime):
    # Spread across many sleeves so the per-sleeve cap doesn't trip.
    history: list[RunRecord] = []
    for i in range(MAX_PRS_GLOBAL_7D):
        history.extend(make_history(f"S{i}", days_ago=1, count=1, now_dt=now))
    d = check_rate_limits("X", history, now=now)
    assert not d.allowed
    assert "global" in d.reason


def test_rate_limit_ignores_non_promote(now: datetime.datetime):
    history = make_history(
        "A", days_ago=1, count=MAX_PRS_PER_SLEEVE_7D + 5,
        verdict=Verdict.HOLD, now_dt=now,
    )
    d = check_rate_limits("A", history, now=now)
    assert d.allowed


def test_rate_limit_malformed_timestamp_treated_as_within():
    bad = RunRecord(
        sleeve_id="A",
        hypothesis_id="hyp-bad",
        verdict=Verdict.PROMOTE,
        created_at="not-a-timestamp",
    )
    d = check_rate_limits("A", [bad] * MAX_PRS_PER_SLEEVE_7D)
    assert not d.allowed


def test_rate_limit_handles_naive_timestamp(now: datetime.datetime):
    # Construct a record with a naive iso timestamp
    naive_ts = datetime.datetime(2026, 5, 1, 12, 0).isoformat()
    history = [
        RunRecord(
            sleeve_id="A",
            hypothesis_id=f"h{i}",
            verdict=Verdict.PROMOTE,
            created_at=naive_ts,
        )
        for i in range(MAX_PRS_PER_SLEEVE_7D)
    ]
    d = check_rate_limits("A", history, now=now)
    assert not d.allowed


# ---- Cooling period ----


def test_cooling_no_prior(now: datetime.datetime):
    d = check_cooling_period("A", [], now=now)
    assert d.allowed


def test_cooling_recent_promotion(now: datetime.datetime):
    history = make_history("A", days_ago=5, count=1, now_dt=now)
    d = check_cooling_period("A", history, now=now)
    assert not d.allowed
    assert "cooling" in d.reason


def test_cooling_old_promotion_ok(now: datetime.datetime):
    history = make_history("A", days_ago=20, count=1, now_dt=now)
    d = check_cooling_period("A", history, now=now)
    assert d.allowed


def test_cooling_other_sleeve_irrelevant(now: datetime.datetime):
    history = make_history("MR", days_ago=1, count=1, now_dt=now)
    d = check_cooling_period("A", history, now=now)
    assert d.allowed


def test_cooling_ignores_non_promote(now: datetime.datetime):
    history = make_history("A", days_ago=1, count=1, verdict=Verdict.HOLD, now_dt=now)
    d = check_cooling_period("A", history, now=now)
    assert d.allowed


# ---- Earnings blackout ----


def test_earnings_blackout_match():
    d = check_earnings_blackout("A", ["A", "B"])
    assert not d.allowed


def test_earnings_blackout_no_match():
    d = check_earnings_blackout("MR", ["A", "B"])
    assert d.allowed


def test_earnings_blackout_empty():
    d = check_earnings_blackout("A", [])
    assert d.allowed


# ---- Composite ----


def test_can_open_pr_passes(now: datetime.datetime):
    h = _hyp("A", {"lookback": 66})
    d = can_open_pr(h, history=[], blackout_sleeves=[], now=now)
    assert d.allowed
    assert "all PR safety checks passed" == d.reason


def test_can_open_pr_blocked_by_allowlist(now: datetime.datetime):
    h = _hyp("A", {"max_dd_ceiling": 0.1})
    d = can_open_pr(h, history=[], blackout_sleeves=[], now=now)
    assert not d.allowed


def test_can_open_pr_blocked_by_blackout(now: datetime.datetime):
    h = _hyp("A", {"lookback": 66})
    d = can_open_pr(h, history=[], blackout_sleeves=["A"], now=now)
    assert not d.allowed
    assert "blackout" in d.reason


def test_can_open_pr_blocked_by_rate(now: datetime.datetime):
    h = _hyp("A", {"lookback": 66})
    history = make_history("A", days_ago=20, count=MAX_PRS_PER_SLEEVE_7D, now_dt=now)
    # Cap promotions inside 7d window
    history += make_history("A", days_ago=2, count=MAX_PRS_PER_SLEEVE_7D, now_dt=now)
    d = can_open_pr(h, history=history, blackout_sleeves=[], now=now)
    assert not d.allowed


def test_can_open_pr_blocked_by_cooling(now: datetime.datetime):
    h = _hyp("A", {"lookback": 66})
    history = make_history("A", days_ago=10, count=1, now_dt=now)
    d = can_open_pr(h, history=history, blackout_sleeves=[], now=now)
    assert not d.allowed
    assert "cooling" in d.reason


# ---- Constants surface ----


def test_kernel_limitation_note_mentions_synthetic():
    assert "synthetic" in KERNEL_LIMITATION_NOTE
    assert "real-kernel" in KERNEL_LIMITATION_NOTE
