import pytest
from pydantic import ValidationError

from optionsr_hypothesis.models import Hypothesis, NightlyBudget, ProposalSource, Verdict


def test_hypothesis_fingerprint_stable():
    h1 = Hypothesis(
        sleeve_id="A",
        source=ProposalSource.BAYESIAN,
        param_delta={"lookback": 66},
        rationale="r",
        expected_improvement=0.05,
        risk_to_existing_lock="low",
    )
    h2 = Hypothesis(
        sleeve_id="A",
        source=ProposalSource.BAYESIAN,
        param_delta={"lookback": 66},
        rationale="different rationale",
        expected_improvement=0.10,
        risk_to_existing_lock="med",
    )
    assert h1.fingerprint() == h2.fingerprint()


def test_hypothesis_fingerprint_differs_by_delta():
    h1 = Hypothesis(
        sleeve_id="A",
        source=ProposalSource.BAYESIAN,
        param_delta={"lookback": 66},
        rationale="r",
        expected_improvement=0.05,
        risk_to_existing_lock="low",
    )
    h2 = Hypothesis(
        sleeve_id="A",
        source=ProposalSource.BAYESIAN,
        param_delta={"lookback": 70},
        rationale="r",
        expected_improvement=0.05,
        risk_to_existing_lock="low",
    )
    assert h1.fingerprint() != h2.fingerprint()


def test_empty_param_delta_rejected():
    with pytest.raises(ValidationError):
        Hypothesis(
            sleeve_id="A",
            source=ProposalSource.BAYESIAN,
            param_delta={},
            rationale="r",
            expected_improvement=0.05,
            risk_to_existing_lock="low",
        )


def test_empty_rationale_rejected():
    with pytest.raises(ValidationError):
        Hypothesis(
            sleeve_id="A",
            source=ProposalSource.BAYESIAN,
            param_delta={"lookback": 66},
            rationale="   ",
            expected_improvement=0.05,
            risk_to_existing_lock="low",
        )


def test_oversized_rationale_rejected():
    with pytest.raises(ValidationError):
        Hypothesis(
            sleeve_id="A",
            source=ProposalSource.BAYESIAN,
            param_delta={"lookback": 66},
            rationale="x" * 2001,
            expected_improvement=0.05,
            risk_to_existing_lock="low",
        )


def test_budget_can_afford():
    b = NightlyBudget()
    assert b.can_afford(5.0)
    assert not b.can_afford(11.0)  # exceeds per-hypothesis cap
    b.spent_usd = 70.0
    assert not b.can_afford(8.0)  # would exceed nightly cap
    assert b.remaining() == 5.0


def test_verdict_enum_values():
    assert Verdict.PROMOTE.value == "PROMOTE"
    assert Verdict.HOLD.value == "HOLD"
    assert Verdict.KILL.value == "KILL"
    assert Verdict.SKIPPED.value == "SKIPPED"
