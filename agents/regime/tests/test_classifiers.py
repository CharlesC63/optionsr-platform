"""Unit tests for the pure-function regime classifiers.

Covers boundaries, missing-input handling, and every regime label / sleeve
override branch. No I/O — fast and deterministic.
"""

from __future__ import annotations

import pytest
from regime.classifiers import (
    RegimeFeatures,
    classify_breadth,
    classify_regime_label,
    classify_term_structure,
    classify_transition,
    classify_vol_level,
    compute_allocation_overrides,
    compute_intraday_stress,
    compute_sizing_scalar,
)
from regime.policies import RegimeLabel, RegimeSettings, TransitionKind


@pytest.fixture()
def s() -> RegimeSettings:
    """Default settings instance shared across tests."""
    return RegimeSettings()


# ---------------------------------------------------------------------------
# classify_vol_level
# ---------------------------------------------------------------------------


def test_vol_level_missing_inputs_returns_normal(s: RegimeSettings) -> None:
    assert classify_vol_level(RegimeFeatures(), s) == "normal"


def test_vol_level_uses_rv_when_present(s: RegimeSettings) -> None:
    assert classify_vol_level(RegimeFeatures(rv_20d=0.10), s) == "low"
    assert classify_vol_level(RegimeFeatures(rv_20d=0.20), s) == "normal"
    assert classify_vol_level(RegimeFeatures(rv_20d=0.35), s) == "elevated"
    assert classify_vol_level(RegimeFeatures(rv_20d=0.55), s) == "extreme"


def test_vol_level_rv_at_thresholds(s: RegimeSettings) -> None:
    # 0.30 is exactly elevated; 0.50 is exactly extreme.
    assert classify_vol_level(RegimeFeatures(rv_20d=0.30), s) == "elevated"
    assert classify_vol_level(RegimeFeatures(rv_20d=0.50), s) == "extreme"


def test_vol_level_falls_back_to_vix(s: RegimeSettings) -> None:
    # No RV — VIX bands take over.
    assert classify_vol_level(RegimeFeatures(vix_spot=12.0), s) == "low"
    assert classify_vol_level(RegimeFeatures(vix_spot=20.0), s) == "normal"
    assert classify_vol_level(RegimeFeatures(vix_spot=30.0), s) == "elevated"
    assert classify_vol_level(RegimeFeatures(vix_spot=45.0), s) == "extreme"


def test_vol_level_vix_exact_boundaries(s: RegimeSettings) -> None:
    # VIX exactly at 15 → normal; at 25 → elevated; at 40 → extreme.
    assert classify_vol_level(RegimeFeatures(vix_spot=15.0), s) == "normal"
    assert classify_vol_level(RegimeFeatures(vix_spot=25.0), s) == "elevated"
    assert classify_vol_level(RegimeFeatures(vix_spot=40.0), s) == "extreme"


# ---------------------------------------------------------------------------
# classify_term_structure
# ---------------------------------------------------------------------------


def test_term_structure_unknown_when_missing(s: RegimeSettings) -> None:
    assert classify_term_structure(RegimeFeatures(), s) == "unknown"


def test_term_structure_contango(s: RegimeSettings) -> None:
    assert classify_term_structure(RegimeFeatures(vix_term_slope=2.0), s) == "contango"


def test_term_structure_backwardation(s: RegimeSettings) -> None:
    assert classify_term_structure(RegimeFeatures(vix_term_slope=-2.0), s) == "backwardation"


def test_term_structure_flat_inside_band(s: RegimeSettings) -> None:
    # Slope tight near zero counts as flat.
    assert classify_term_structure(RegimeFeatures(vix_term_slope=0.0), s) == "flat"
    assert classify_term_structure(RegimeFeatures(vix_term_slope=0.4), s) == "flat"
    assert classify_term_structure(RegimeFeatures(vix_term_slope=-0.4), s) == "flat"


# ---------------------------------------------------------------------------
# classify_breadth
# ---------------------------------------------------------------------------


def test_breadth_unknown_when_missing(s: RegimeSettings) -> None:
    assert classify_breadth(RegimeFeatures(), s) == "unknown"


def test_breadth_expanding(s: RegimeSettings) -> None:
    assert classify_breadth(RegimeFeatures(breadth_ratio=1.2), s) == "expanding"
    assert classify_breadth(RegimeFeatures(breadth_ratio=1.0), s) == "expanding"


def test_breadth_neutral(s: RegimeSettings) -> None:
    assert classify_breadth(RegimeFeatures(breadth_ratio=0.85), s) == "neutral"
    assert classify_breadth(RegimeFeatures(breadth_ratio=0.7), s) == "neutral"


def test_breadth_contracting(s: RegimeSettings) -> None:
    assert classify_breadth(RegimeFeatures(breadth_ratio=0.5), s) == "contracting"
    assert classify_breadth(RegimeFeatures(breadth_ratio=0.2), s) == "contracting"


# ---------------------------------------------------------------------------
# classify_regime_label
# ---------------------------------------------------------------------------


def test_label_default_risk_on_high_vol_with_no_inputs(s: RegimeSettings) -> None:
    # No data → default fallback.
    assert classify_regime_label(RegimeFeatures(), s) is RegimeLabel.risk_on_high_vol


def test_label_crisis_full_trigger(s: RegimeSettings) -> None:
    f = RegimeFeatures(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    assert classify_regime_label(f, s) is RegimeLabel.crisis


def test_label_crisis_requires_all_three(s: RegimeSettings) -> None:
    # Missing breadth — falls through to risk_off (VIX>25).
    f = RegimeFeatures(vix_spot=45.0, vix_term_slope=-3.0, breadth_ratio=0.5)
    assert classify_regime_label(f, s) is RegimeLabel.risk_off
    # Contango term — falls through to risk_off as well.
    f2 = RegimeFeatures(vix_spot=45.0, vix_term_slope=2.0, breadth_ratio=0.2)
    assert classify_regime_label(f2, s) is RegimeLabel.risk_off


def test_label_risk_off_via_vix(s: RegimeSettings) -> None:
    f = RegimeFeatures(vix_spot=30.0, breadth_ratio=0.8, vix_term_slope=1.0)
    assert classify_regime_label(f, s) is RegimeLabel.risk_off


def test_label_risk_off_via_breadth(s: RegimeSettings) -> None:
    f = RegimeFeatures(vix_spot=20.0, breadth_ratio=0.4, vix_term_slope=1.0)
    assert classify_regime_label(f, s) is RegimeLabel.risk_off


def test_label_risk_on_low_vol_full_trigger(s: RegimeSettings) -> None:
    f = RegimeFeatures(vix_spot=12.0, vix_term_slope=2.0, breadth_ratio=1.2)
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_low_vol


def test_label_risk_on_low_vol_requires_contango(s: RegimeSettings) -> None:
    # Backwardation despite low VIX → fallback to high-vol band.
    f = RegimeFeatures(vix_spot=12.0, vix_term_slope=-2.0, breadth_ratio=1.2)
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_high_vol


def test_label_risk_on_high_vol_default_band(s: RegimeSettings) -> None:
    # VIX in the 15-25 corridor with healthy breadth.
    f = RegimeFeatures(vix_spot=18.0, vix_term_slope=1.0, breadth_ratio=0.9)
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_high_vol


def test_label_vix_exactly_at_25_is_risk_on(s: RegimeSettings) -> None:
    # vix_normal_max=25 → strictly greater than triggers risk_off, equal does not.
    f = RegimeFeatures(vix_spot=25.0, breadth_ratio=0.9, vix_term_slope=1.0)
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_high_vol


def test_label_vix_exactly_at_40_does_not_trigger_crisis_alone(
    s: RegimeSettings,
) -> None:
    # 40 is the *boundary*; crisis requires `>` 40 in the rubric.
    f = RegimeFeatures(vix_spot=40.0, vix_term_slope=-3.0, breadth_ratio=0.2)
    # VIX>vix_normal_max=25 still trips risk_off, not crisis.
    assert classify_regime_label(f, s) is RegimeLabel.risk_off


# ---------------------------------------------------------------------------
# compute_allocation_overrides
# ---------------------------------------------------------------------------


def test_overrides_risk_on_high_vol_is_empty(s: RegimeSettings) -> None:
    assert compute_allocation_overrides(RegimeLabel.risk_on_high_vol, s) == {}


def test_overrides_risk_on_low_vol_boosts_mr(s: RegimeSettings) -> None:
    o = compute_allocation_overrides(RegimeLabel.risk_on_low_vol, s)
    assert o == {"MR": pytest.approx(1.15)}


def test_overrides_risk_off_reduces_three_sleeves(s: RegimeSettings) -> None:
    o = compute_allocation_overrides(RegimeLabel.risk_off, s)
    assert o == {"A": pytest.approx(0.75), "A2": pytest.approx(0.75), "I39": pytest.approx(0.75)}


def test_overrides_crisis_halves_all_and_zeroes_zero_dte(s: RegimeSettings) -> None:
    o = compute_allocation_overrides(RegimeLabel.crisis, s)
    # Wildcard is the contract for "halve everything you know about".
    assert o["*"] == pytest.approx(0.50)
    for sid in ("A", "A2", "B1", "B3", "MR", "I39", "I78", "QB", "D"):
        assert o[sid] == pytest.approx(0.50)
    assert o["0DTE"] == pytest.approx(0.0)


def test_overrides_crisis_disable_zero_dte_halt(s: RegimeSettings) -> None:
    s2 = s.model_copy(update={"crisis_halt_zero_dte": False})
    o = compute_allocation_overrides(RegimeLabel.crisis, s2)
    # Without the halt, 0DTE follows the standard halving.
    assert "0DTE" not in o
    assert o["*"] == pytest.approx(0.50)


# ---------------------------------------------------------------------------
# compute_intraday_stress
# ---------------------------------------------------------------------------


def test_stress_crisis_always_stressed(s: RegimeSettings) -> None:
    decision = compute_intraday_stress(RegimeFeatures(), RegimeLabel.crisis, s)
    assert decision.is_stressed is True
    assert decision.regime_override == "vix_spike"
    assert decision.reason == "regime=crisis"


def test_stress_risk_off_stressed_no_override(s: RegimeSettings) -> None:
    decision = compute_intraday_stress(RegimeFeatures(), RegimeLabel.risk_off, s)
    assert decision.is_stressed is True
    assert decision.regime_override is None


def test_stress_vix_spike(s: RegimeSettings) -> None:
    f = RegimeFeatures(vix_spot=30.0, breadth_ratio=0.9, vix_term_slope=1.0)
    decision = compute_intraday_stress(f, RegimeLabel.risk_on_high_vol, s)
    assert decision.is_stressed is True
    assert decision.regime_override == "vix_spike"


def test_stress_gap_down_2pct(s: RegimeSettings) -> None:
    f = RegimeFeatures(vix_spot=18.0, spx_1min_return=-0.01)
    decision = compute_intraday_stress(f, RegimeLabel.risk_on_high_vol, s)
    assert decision.is_stressed is True
    assert decision.regime_override == "gap_down_2pct"


def test_stress_quiet_market(s: RegimeSettings) -> None:
    f = RegimeFeatures(vix_spot=14.0, spx_1min_return=0.0001)
    decision = compute_intraday_stress(f, RegimeLabel.risk_on_low_vol, s)
    assert decision.is_stressed is False
    assert decision.regime_override is None


# ---------------------------------------------------------------------------
# compute_sizing_scalar
# ---------------------------------------------------------------------------


def test_sizing_scalar_crisis_zero(s: RegimeSettings) -> None:
    assert compute_sizing_scalar(RegimeLabel.crisis, RegimeFeatures(), s) == 0.0


def test_sizing_scalar_risk_off_half(s: RegimeSettings) -> None:
    assert compute_sizing_scalar(
        RegimeLabel.risk_off, RegimeFeatures(vix_spot=30.0), s
    ) == pytest.approx(0.50)


def test_sizing_scalar_vix_elevated_but_not_risk_off(s: RegimeSettings) -> None:
    # Label is high_vol with VIX at 26 (>= 25 threshold) but breadth > 0.5.
    f = RegimeFeatures(vix_spot=26.0)
    assert compute_sizing_scalar(RegimeLabel.risk_on_high_vol, f, s) == pytest.approx(0.25)


def test_sizing_scalar_baseline(s: RegimeSettings) -> None:
    f = RegimeFeatures(vix_spot=14.0)
    assert compute_sizing_scalar(RegimeLabel.risk_on_low_vol, f, s) == 1.00


# ---------------------------------------------------------------------------
# classify_transition
# ---------------------------------------------------------------------------


def test_transition_cold_start_lateral() -> None:
    assert classify_transition(None, RegimeLabel.risk_on_high_vol) == TransitionKind.lateral


def test_transition_same_label_lateral() -> None:
    assert classify_transition(RegimeLabel.risk_off, RegimeLabel.risk_off) == TransitionKind.lateral


def test_transition_escalation() -> None:
    assert (
        classify_transition(RegimeLabel.risk_on_low_vol, RegimeLabel.risk_off)
        == TransitionKind.escalation
    )
    assert (
        classify_transition(RegimeLabel.risk_off, RegimeLabel.crisis) == TransitionKind.escalation
    )


def test_transition_de_escalation() -> None:
    assert (
        classify_transition(RegimeLabel.crisis, RegimeLabel.risk_off)
        == TransitionKind.de_escalation
    )
    assert (
        classify_transition(RegimeLabel.risk_off, RegimeLabel.risk_on_high_vol)
        == TransitionKind.de_escalation
    )


def test_transition_lateral_within_risk_on_band() -> None:
    # Both are risk_on but different sub-bands → severity differs slightly,
    # so the rubric returns escalation/de_escalation, not lateral.
    # Verify: low_vol → high_vol is escalation; high → low is de_escalation.
    assert (
        classify_transition(RegimeLabel.risk_on_low_vol, RegimeLabel.risk_on_high_vol)
        == TransitionKind.escalation
    )
    assert (
        classify_transition(RegimeLabel.risk_on_high_vol, RegimeLabel.risk_on_low_vol)
        == TransitionKind.de_escalation
    )
