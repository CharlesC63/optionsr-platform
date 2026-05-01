"""Wave-4 Tester additive coverage — boundary classifier tests for Quant-I.

These tests are *additive* (no edits to existing source or test files).
They lock down the exact regime decisions at the published numerical
boundaries (VIX 15 / 25 / 40), which are the most common source of
off-by-one classification regressions when thresholds are tuned.

They also property-test the Lock 12 (Quarter-Kelly) cap on every
allocation override path, and verify that ``compute_intraday_stress``
reports the exact field values consumed by the Wave-3 Risk agent.

Tags applied during the audit:
    G-001  Boundary classifier coverage at VIX = {14.99, 15, 15.01,
           24.99, 25, 25.01, 39.99, 40, 40.01} was missing.
    G-002  No property test on allocation override sums / caps.
    G-003  No exact-value assertion on the Wave-3 contract fields
           (``is_stressed_intraday`` + ``regime_override``).
"""

from __future__ import annotations

import pytest
from regime.classifiers import (
    RegimeFeatures,
    classify_regime_label,
    classify_vol_level,
    compute_allocation_overrides,
    compute_intraday_stress,
    compute_sizing_scalar,
)
from regime.policies import RegimeLabel, RegimeSettings


# Default settings used by the tests. The fixture in the package conftest
# also provides ``regime_settings`` but redeclaring keeps this file
# self-contained and additive.
@pytest.fixture()
def s() -> RegimeSettings:
    """RegimeSettings instance with task-spec defaults."""
    return RegimeSettings()


# ---------------------------------------------------------------------------
# Boundary tests at VIX = 15 (low-vol band edge)
# ---------------------------------------------------------------------------


def test_vix_14_99_is_below_low_threshold(s: RegimeSettings) -> None:
    """VIX 14.99 with full risk-on feature set must be ``risk_on_low_vol``."""
    f = RegimeFeatures(vix_spot=14.99, vix_term_slope=2.0, breadth_ratio=1.2)
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_low_vol


def test_vix_15_00_exact_is_not_low_vol(s: RegimeSettings) -> None:
    """At exactly the boundary the rubric uses strict <, so 15.0 is *not* low_vol."""
    f = RegimeFeatures(vix_spot=15.00, vix_term_slope=2.0, breadth_ratio=1.2)
    # vix_low_max=15 → risk_on_low_vol requires `vix < 15`. 15.00 falls through.
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_high_vol


def test_vix_15_01_is_high_vol(s: RegimeSettings) -> None:
    """Just above the low boundary → high-vol band."""
    f = RegimeFeatures(vix_spot=15.01, vix_term_slope=2.0, breadth_ratio=1.2)
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_high_vol


# ---------------------------------------------------------------------------
# Boundary tests at VIX = 25 (risk-off trigger edge)
# ---------------------------------------------------------------------------


def test_vix_24_99_with_healthy_breadth_is_high_vol(s: RegimeSettings) -> None:
    """Just under risk-off threshold → still high-vol band."""
    f = RegimeFeatures(vix_spot=24.99, vix_term_slope=1.0, breadth_ratio=0.9)
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_high_vol


def test_vix_25_00_exact_is_high_vol(s: RegimeSettings) -> None:
    """vix_normal_max=25 — strict >, so equality stays in high-vol band."""
    f = RegimeFeatures(vix_spot=25.00, vix_term_slope=1.0, breadth_ratio=0.9)
    assert classify_regime_label(f, s) is RegimeLabel.risk_on_high_vol


def test_vix_25_01_trips_risk_off(s: RegimeSettings) -> None:
    """One basis-point above 25 → risk_off."""
    f = RegimeFeatures(vix_spot=25.01, vix_term_slope=1.0, breadth_ratio=0.9)
    assert classify_regime_label(f, s) is RegimeLabel.risk_off


# ---------------------------------------------------------------------------
# Boundary tests at VIX = 40 (crisis edge)
# ---------------------------------------------------------------------------


def test_vix_39_99_with_crisis_inputs_is_risk_off_not_crisis(
    s: RegimeSettings,
) -> None:
    """Just under crisis threshold → falls through to risk_off."""
    f = RegimeFeatures(vix_spot=39.99, vix_term_slope=-3.0, breadth_ratio=0.2)
    assert classify_regime_label(f, s) is RegimeLabel.risk_off


def test_vix_40_00_exact_does_not_trigger_crisis(s: RegimeSettings) -> None:
    """40 itself is *not* crisis (rubric uses strict ``>``)."""
    f = RegimeFeatures(vix_spot=40.00, vix_term_slope=-3.0, breadth_ratio=0.2)
    assert classify_regime_label(f, s) is RegimeLabel.risk_off


def test_vix_40_01_with_full_crisis_inputs_triggers_crisis(s: RegimeSettings) -> None:
    """One basis-point above 40 with backwardation + low breadth → crisis."""
    f = RegimeFeatures(vix_spot=40.01, vix_term_slope=-3.0, breadth_ratio=0.2)
    assert classify_regime_label(f, s) is RegimeLabel.crisis


# ---------------------------------------------------------------------------
# Vol level boundary at 15/25/40 cross-checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("vix", "expected"),
    [
        (14.99, "low"),
        (15.00, "normal"),
        (15.01, "normal"),
        (24.99, "normal"),
        (25.00, "elevated"),
        (25.01, "elevated"),
        (39.99, "elevated"),
        (40.00, "extreme"),
        (40.01, "extreme"),
    ],
)
def test_vol_level_at_exact_boundaries(vix: float, expected: str, s: RegimeSettings) -> None:
    """`classify_vol_level` returns the right band at each documented edge."""
    assert classify_vol_level(RegimeFeatures(vix_spot=vix), s) == expected


# ---------------------------------------------------------------------------
# Property tests: Quarter-Kelly cap on allocation overrides (G-002)
# ---------------------------------------------------------------------------


def test_no_override_ever_exceeds_quarter_kelly_cap(s: RegimeSettings) -> None:
    """Lock 12: every override multiplier must remain in [0.0, 1.15].

    The MR boost (1.15) is the hard ceiling. No regime path is allowed
    to emit a multiplier above that — anything higher would breach
    Quarter-Kelly capping and is a bug.
    """
    cap = 1.15
    for label in RegimeLabel:
        overrides = compute_allocation_overrides(label, s)
        for sleeve, mult in overrides.items():
            assert 0.0 <= mult <= cap, (
                f"label={label.value} sleeve={sleeve} mult={mult} "
                f"breaches Quarter-Kelly cap [0, {cap}]"
            )


def test_crisis_overrides_halve_or_zero_only(s: RegimeSettings) -> None:
    """Under crisis every multiplier must be either 0.0 (0DTE halt) or
    the configured halve multiplier — never a boost or a partial cut."""
    overrides = compute_allocation_overrides(RegimeLabel.crisis, s)
    halve = s.crisis_sleeve_multiplier
    for sleeve, mult in overrides.items():
        assert mult in (0.0, halve), f"crisis sleeve {sleeve} unexpectedly emitted mult={mult}"


def test_risk_off_overrides_only_reduce_listed_sleeves(s: RegimeSettings) -> None:
    """Risk-off must touch exactly the configured reduction set."""
    overrides = compute_allocation_overrides(RegimeLabel.risk_off, s)
    assert set(overrides.keys()) == set(s.risk_off_sleeve_reduction_set)
    # Every multiplier equals the configured reduction multiplier.
    for sid in overrides:
        assert overrides[sid] == s.risk_off_reduction_multiplier


def test_risk_on_low_vol_overrides_only_boost_listed_sleeves(
    s: RegimeSettings,
) -> None:
    """Risk-on-low-vol must touch only the boost set."""
    overrides = compute_allocation_overrides(RegimeLabel.risk_on_low_vol, s)
    assert set(overrides.keys()) == set(s.risk_on_low_vol_boost_set)
    for sid in overrides:
        assert overrides[sid] == s.risk_on_low_vol_boost_multiplier


def test_risk_on_high_vol_emits_no_overrides(s: RegimeSettings) -> None:
    """The fallback band touches no sleeves — empty dict."""
    assert compute_allocation_overrides(RegimeLabel.risk_on_high_vol, s) == {}


def test_post_override_kelly_never_exceeded_property(s: RegimeSettings) -> None:
    """Compose: baseline (1.0) x override never exceeds 1.15 anywhere."""
    baseline = 1.0
    cap = s.risk_on_low_vol_boost_multiplier  # 1.15
    for label in RegimeLabel:
        for mult in compute_allocation_overrides(label, s).values():
            post = baseline * mult
            assert post <= cap + 1e-12, (
                f"label={label.value} produced post-override {post:.4f} > cap"
            )


# ---------------------------------------------------------------------------
# Wave-3 contract fields (G-003): exact field VALUES on stress decisions
# ---------------------------------------------------------------------------


def test_stress_crisis_emits_exact_wave3_contract_values(s: RegimeSettings) -> None:
    """Risk reads ``is_stressed_intraday`` (bool) and ``regime_override``
    (string|null). Crisis → True / 'vix_spike'."""
    decision = compute_intraday_stress(RegimeFeatures(), RegimeLabel.crisis, s)
    assert decision.is_stressed is True
    assert decision.regime_override == "vix_spike"


def test_stress_risk_off_uses_none_override(s: RegimeSettings) -> None:
    """Risk-off is_stressed but regime_override stays ``None`` — Risk agent
    decides on its own whether to halt orders."""
    decision = compute_intraday_stress(RegimeFeatures(), RegimeLabel.risk_off, s)
    assert decision.is_stressed is True
    assert decision.regime_override is None


def test_stress_quiet_returns_pure_falsey_decision(s: RegimeSettings) -> None:
    """Quiet market → all three fields cleanly negative.

    Locks down that ``is_stressed_intraday=False`` is paired with
    ``regime_override=None`` (no orphan override values shipped to Risk)."""
    f = RegimeFeatures(vix_spot=14.0, spx_1min_return=0.0001, breadth_ratio=1.2)
    decision = compute_intraday_stress(f, RegimeLabel.risk_on_low_vol, s)
    assert decision.is_stressed is False
    assert decision.regime_override is None
    assert decision.reason is None


def test_stress_vix_at_25_exact_is_stressed(s: RegimeSettings) -> None:
    """VIX=25 hits the >= comparison in compute_intraday_stress.

    Note this is the *stress* function, which uses ``>=`` (in contrast to
    ``classify_regime_label`` which uses strict ``>``). This is by design:
    Risk is conservative on the intraday side."""
    f = RegimeFeatures(vix_spot=25.0)
    decision = compute_intraday_stress(f, RegimeLabel.risk_on_high_vol, s)
    assert decision.is_stressed is True
    assert decision.regime_override == "vix_spike"


def test_stress_spx_drop_at_exact_threshold_not_stressed(s: RegimeSettings) -> None:
    """spx_1min_return == threshold uses strict `<`, so equality is *not*
    stressed. -0.005 itself does NOT trip ``gap_down_2pct``."""
    f = RegimeFeatures(vix_spot=18.0, spx_1min_return=-0.005)
    decision = compute_intraday_stress(f, RegimeLabel.risk_on_high_vol, s)
    assert decision.is_stressed is False
    assert decision.regime_override is None


def test_stress_spx_drop_just_below_threshold_is_stressed(
    s: RegimeSettings,
) -> None:
    """-0.0050001 trips the gap-down override."""
    f = RegimeFeatures(vix_spot=18.0, spx_1min_return=-0.0050001)
    decision = compute_intraday_stress(f, RegimeLabel.risk_on_high_vol, s)
    assert decision.is_stressed is True
    assert decision.regime_override == "gap_down_2pct"


# ---------------------------------------------------------------------------
# Sizing scalar boundaries (G-001 cross-check)
# ---------------------------------------------------------------------------


def test_sizing_scalar_at_vix_25_exact_is_quarter(s: RegimeSettings) -> None:
    """vix_normal_max=25 with strict ``>=`` in sizing scalar → 0.25 cut."""
    f = RegimeFeatures(vix_spot=25.0)
    assert compute_sizing_scalar(RegimeLabel.risk_on_high_vol, f, s) == 0.25


def test_sizing_scalar_at_vix_24_99_is_baseline(s: RegimeSettings) -> None:
    """Just under the elevated threshold → baseline 1.00."""
    f = RegimeFeatures(vix_spot=24.99)
    assert compute_sizing_scalar(RegimeLabel.risk_on_high_vol, f, s) == 1.00
