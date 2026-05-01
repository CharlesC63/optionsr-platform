"""Unit tests for :mod:`risk.kelly_sizing`.

Coverage targets every branch of:

- :func:`base_kelly_for_tier`
- :func:`regime_scalar_for_sleeve`
- :func:`compute_size`
- :func:`kelly_fraction_str`
- :func:`sizing_scalar_str`
"""

from __future__ import annotations

import pytest
from risk.kelly_sizing import (
    RegimeSnapshot,
    SleeveAllocation,
    base_kelly_for_tier,
    compute_size,
    kelly_fraction_str,
    regime_scalar_for_sleeve,
    sizing_scalar_str,
)
from risk.policies import RiskSettings

# ---------------------------------------------------------------------------
# base_kelly_for_tier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tier", "expected"),
    [
        ("research", 0.125),
        ("validated", 0.25),
        ("proven", 0.50),
        ("high_conviction", 0.75),
    ],
)
def test_base_kelly_known_tiers(tier: str, expected: float) -> None:
    assert base_kelly_for_tier(tier) == pytest.approx(expected)


def test_base_kelly_unknown_tier_falls_back_to_research() -> None:
    assert base_kelly_for_tier("unrecognised") == pytest.approx(0.125)


# ---------------------------------------------------------------------------
# regime_scalar_for_sleeve
# ---------------------------------------------------------------------------


def test_regime_scalar_neutral_is_unity(risk_settings: RiskSettings) -> None:
    regime = RegimeSnapshot(sizing_scalar=1.0)
    assert regime_scalar_for_sleeve("A", regime, risk_settings) == pytest.approx(1.0)


def test_regime_scalar_death_cross_directional(risk_settings: RiskSettings) -> None:
    regime = RegimeSnapshot(sizing_scalar=1.0, death_cross=True)
    # A is in default directional list
    val = regime_scalar_for_sleeve("A", regime, risk_settings)
    assert val == pytest.approx(0.25)


def test_regime_scalar_death_cross_does_not_apply_to_premium(
    risk_settings: RiskSettings,
) -> None:
    regime = RegimeSnapshot(sizing_scalar=1.0, death_cross=True)
    # MR is in premium-selling list — not directional
    val = regime_scalar_for_sleeve("MR", regime, risk_settings)
    assert val == pytest.approx(1.0)


def test_regime_scalar_vix_elevated_premium(risk_settings: RiskSettings) -> None:
    regime = RegimeSnapshot(sizing_scalar=1.0, vix_elevated=True)
    val = regime_scalar_for_sleeve("MR", regime, risk_settings)
    assert val == pytest.approx(1.50)


def test_regime_scalar_combined(risk_settings: RiskSettings) -> None:
    """A sleeve in *both* groups gets multiplicative scaling."""
    settings = risk_settings.model_copy(
        update={
            "sleeve_directional_ids": ["X"],
            "sleeve_premium_selling_ids": ["X"],
        }
    )
    regime = RegimeSnapshot(sizing_scalar=1.0, death_cross=True, vix_elevated=True)
    val = regime_scalar_for_sleeve("X", regime, settings)
    assert val == pytest.approx(0.25 * 1.50)


def test_regime_scalar_negative_clamped_to_zero(risk_settings: RiskSettings) -> None:
    regime = RegimeSnapshot(sizing_scalar=-2.0)
    assert regime_scalar_for_sleeve("A", regime, risk_settings) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# compute_size
# ---------------------------------------------------------------------------


def _alloc(tier: str = "validated", cap: float = 0.25) -> SleeveAllocation:
    return SleeveAllocation(
        sleeve_id="A",
        kelly_tier=tier,
        kelly_fraction=0.25,
        max_capital_pct=cap,
        status="active",
    )


def test_compute_size_zero_when_ev_non_positive(risk_settings: RiskSettings) -> None:
    decision = compute_size(
        candidate_ev=0.0,
        candidate_p_win=0.5,
        debit_per_contract=1.0,
        contract_multiplier=100.0,
        sleeve_alloc=_alloc(),
        regime=RegimeSnapshot(),
        aum=100_000.0,
        sleeve_used_dollars=0.0,
        name_used_dollars=0.0,
        bp_remaining_dollars=100_000.0,
        settings=risk_settings,
    )
    assert decision.contracts == 0
    assert decision.capped_by == "ev_non_positive"


def test_compute_size_happy_path(risk_settings: RiskSettings) -> None:
    decision = compute_size(
        candidate_ev=0.10,
        candidate_p_win=0.60,
        debit_per_contract=1.25,
        contract_multiplier=100.0,
        sleeve_alloc=_alloc(tier="validated", cap=0.25),
        regime=RegimeSnapshot(sizing_scalar=1.0),
        aum=100_000.0,
        sleeve_used_dollars=0.0,
        name_used_dollars=0.0,
        bp_remaining_dollars=100_000.0,
        settings=risk_settings,
    )
    # base 0.25 * scalar 1.0 * sleeve_budget(25k) = $6,250 raw
    # cap_dollars = min(6250, sleeve_cap=25000, name_cap=5000, bp=100000) = 5000
    # contracts = floor(5000 / 125) = 40
    assert decision.contracts == 40
    assert decision.kelly_fraction_used == pytest.approx(0.25)
    assert decision.sizing_scalar_applied == pytest.approx(1.0)
    assert decision.capped_by == "name_cap"
    assert decision.notional_dollars == pytest.approx(40 * 125.0)


def test_compute_size_kelly_capped_by_max(risk_settings: RiskSettings) -> None:
    """High-conviction x 1.5 VIX scalar would exceed cap -> clamped to 0.75."""
    settings = risk_settings.model_copy(update={"sleeve_premium_selling_ids": ["A"]})
    regime = RegimeSnapshot(sizing_scalar=1.0, vix_elevated=True)
    decision = compute_size(
        candidate_ev=0.10,
        candidate_p_win=0.60,
        debit_per_contract=1.0,
        contract_multiplier=100.0,
        sleeve_alloc=_alloc(tier="high_conviction", cap=1.0),
        regime=regime,
        aum=10_000.0,
        sleeve_used_dollars=0.0,
        name_used_dollars=0.0,
        bp_remaining_dollars=10_000.0,
        settings=settings,
    )
    assert decision.kelly_fraction_used == pytest.approx(0.75)


def test_compute_size_capped_by_bp(risk_settings: RiskSettings) -> None:
    decision = compute_size(
        candidate_ev=0.10,
        candidate_p_win=0.60,
        debit_per_contract=1.0,
        contract_multiplier=100.0,
        sleeve_alloc=_alloc(tier="validated", cap=1.0),
        regime=RegimeSnapshot(sizing_scalar=1.0),
        aum=1_000_000.0,
        sleeve_used_dollars=0.0,
        name_used_dollars=0.0,
        # raw_dollars = 0.25 * 1.0 * 1m = 250k; name_cap = 50k; bp_remaining = 1k
        bp_remaining_dollars=1_000.0,
        settings=risk_settings,
    )
    assert decision.capped_by == "bp_remaining"
    assert decision.contracts == 10  # floor(1000/100)


def test_compute_size_capped_by_sleeve(risk_settings: RiskSettings) -> None:
    """Sleeve already heavily used."""
    decision = compute_size(
        candidate_ev=0.10,
        candidate_p_win=0.60,
        debit_per_contract=1.0,
        contract_multiplier=100.0,
        sleeve_alloc=_alloc(tier="validated", cap=0.25),
        regime=RegimeSnapshot(sizing_scalar=1.0),
        aum=100_000.0,
        sleeve_used_dollars=24_500.0,  # leaves $500 in sleeve
        name_used_dollars=0.0,
        bp_remaining_dollars=100_000.0,
        settings=risk_settings,
    )
    assert decision.capped_by == "sleeve_cap"
    assert decision.contracts == 5  # floor(500/100)


def test_compute_size_zero_cost(risk_settings: RiskSettings) -> None:
    """Zero per-contract cost short-circuits to zero contracts."""
    decision = compute_size(
        candidate_ev=0.10,
        candidate_p_win=0.60,
        debit_per_contract=0.0,
        contract_multiplier=100.0,
        sleeve_alloc=_alloc(),
        regime=RegimeSnapshot(),
        aum=100_000.0,
        sleeve_used_dollars=0.0,
        name_used_dollars=0.0,
        bp_remaining_dollars=100_000.0,
        settings=risk_settings,
    )
    assert decision.contracts == 0
    assert decision.capped_by == "cost_non_positive"


def test_compute_size_negative_after_caps(risk_settings: RiskSettings) -> None:
    """Name already over-allocated → cap_dollars goes negative → clamps to 0."""
    decision = compute_size(
        candidate_ev=0.10,
        candidate_p_win=0.60,
        debit_per_contract=1.0,
        contract_multiplier=100.0,
        sleeve_alloc=_alloc(tier="validated", cap=0.25),
        regime=RegimeSnapshot(sizing_scalar=1.0),
        aum=100_000.0,
        sleeve_used_dollars=0.0,
        name_used_dollars=10_000.0,  # already > 5% cap
        bp_remaining_dollars=100_000.0,
        settings=risk_settings,
    )
    assert decision.contracts == 0


# ---------------------------------------------------------------------------
# Wire-format helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.25, "0.2500"),
        (0.0, "0.0000"),
        (1.0, "0.9999"),  # clamped to satisfy ^0\.[0-9]{2,4}$
        (-0.5, "0.0000"),
        (0.123456, "0.1235"),
    ],
)
def test_kelly_fraction_str(value: float, expected: str) -> None:
    assert kelly_fraction_str(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1.0, "1.0000"),
        (0.25, "0.2500"),
        (1.5, "1.5000"),
        (-1.0, "0.0000"),
    ],
)
def test_sizing_scalar_str(value: float, expected: str) -> None:
    assert sizing_scalar_str(value) == expected
