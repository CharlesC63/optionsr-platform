"""Sleeve I39 fine-tune coverage tests.

Per the Sleeve Research Plan §I39, this scanner is:

* a 39-minute intraday strategy on index ETFs (SPY, QQQ),
* with two sub-modes (directional + VWAP fade), and
* honours the Lock-12 ``risk_off`` allocation override by haircutting
  size 25% (and capping the candidate count to one).

These tests target the sleeve module directly (without spinning up the
agent or dispatcher) and assert the *behaviours* required by the plan.
"""

from __future__ import annotations

import datetime
from decimal import Decimal

import pytest
from optionsr_hypothesis.candidates import Candidate
from optionsr_hypothesis.sleeves import all_scanners
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanResult,
    is_active,
)
from optionsr_hypothesis.sleeves.i39 import (
    ELIGIBLE_UNDERLYINGS,
    MAX_CANDIDATES_DEFAULT,
    MAX_CANDIDATES_RISK_OFF,
    RISK_OFF_KELLY_HAIRCUT,
    RISK_OFF_THRESHOLD,
    SCANNER,
    SleeveI39,
    _mode_for,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# State-builder
# ---------------------------------------------------------------------------


def _state(
    *,
    trend: str = "neutral",
    vol: str = "normal",
    breadth: str = "neutral",
    gex: str = "negative",
    universe: tuple[str, ...] = ("SPY", "QQQ"),
    overrides: dict[str, float] | None = None,
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
        sleeve_overrides=overrides or {},
    )


# ---------------------------------------------------------------------------
# 1. Registration & Protocol shape
# ---------------------------------------------------------------------------


def test_i39_registered_in_all_scanners() -> None:
    """The dispatcher registry must expose I39 by its canonical id."""
    scanners = all_scanners()
    assert "I39" in scanners
    assert scanners["I39"].id == "I39"


def test_i39_singleton_scanner_is_sleeve_i39_instance() -> None:
    """Module-level SCANNER is the canonical singleton."""
    assert isinstance(SCANNER, SleeveI39)
    assert SCANNER.id == "I39"


def test_i39_applicable_regimes_non_empty_and_well_formed() -> None:
    """Three regime bands are declared; each carries 4 axes."""
    bands = SCANNER.applicable_regimes
    assert len(bands) >= 3
    for b in bands:
        assert isinstance(b, RegimeBands)
        # All four axes must be set.
        assert b.trend and b.vol_level and b.breadth and b.gex


# ---------------------------------------------------------------------------
# 2. Sub-mode selection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "regime, expected_mode",
    [
        (RegimeBands("any", "normal", "any", "negative"), "directional"),
        (RegimeBands("any", "elevated", "any", "negative"), "directional"),
        (RegimeBands("any", "normal", "any", "positive"), "vwap_fade"),
        # Mismatches fall through to no-mode.
        (RegimeBands("any", "low", "any", "negative"), None),
        (RegimeBands("any", "extreme", "any", "negative"), None),
        (RegimeBands("any", "elevated", "any", "positive"), None),
        (RegimeBands("any", "normal", "any", "neutral"), None),
    ],
)
def test_mode_for_regime_matrix(regime: RegimeBands, expected_mode: str | None) -> None:
    """`_mode_for` honours the activation table from the Sleeve Plan §I39."""
    assert _mode_for(regime) == expected_mode


# ---------------------------------------------------------------------------
# 3. Index-ETF universe filter
# ---------------------------------------------------------------------------


def test_eligible_universe_constant_is_spy_qqq() -> None:
    """Spec: I39 trades index ETFs only — SPY and QQQ."""
    assert ELIGIBLE_UNDERLYINGS == ("SPY", "QQQ")


def test_scan_returns_empty_when_universe_lacks_index_etf() -> None:
    """A universe of single-name stocks must produce zero candidates."""
    state = _state(universe=("AAPL", "TSLA"), gex="negative")
    result = SCANNER.scan(state)
    assert isinstance(result, SleeveScanResult)
    assert result.candidates == ()


def test_scan_filters_universe_down_to_index_etfs() -> None:
    """Mixed universe: candidates only for SPY/QQQ; off-list symbols dropped."""
    state = _state(universe=("AAPL", "QQQ", "TSLA", "SPY"), gex="negative")
    result = SCANNER.scan(state)
    underlyings = {c.underlying for c in result.candidates}
    assert underlyings.issubset({"SPY", "QQQ"})
    assert "AAPL" not in underlyings
    assert "TSLA" not in underlyings


def test_scan_prefers_spy_at_rank_one() -> None:
    """SPY ranks first when both ETFs are present (ADV/liquidity preference)."""
    state = _state(universe=("QQQ", "SPY"), gex="negative")
    result = SCANNER.scan(state)
    assert result.candidates[0].underlying == "SPY"


def test_scan_returns_empty_when_universe_is_empty() -> None:
    """An empty universe yields no candidates regardless of regime."""
    state = _state(universe=(), gex="negative")
    assert SCANNER.scan(state).candidates == ()


# ---------------------------------------------------------------------------
# 4. Term structure & strategy selection
# ---------------------------------------------------------------------------


def test_directional_mode_is_zero_dte_long_call_in_neutral_or_bull_trend() -> None:
    """Directional w/ neutral or bull → 0 DTE long-call."""
    state = _state(trend="neutral", gex="negative")
    cand = SCANNER.scan(state).candidates[0]
    assert cand.target_dte == 0
    assert cand.strategy_type == "long_call"
    assert cand.signal_legs_hint is not None
    assert cand.signal_legs_hint[0].right == "C"


def test_directional_mode_uses_long_put_on_bear_trend() -> None:
    """Directional w/ bear trend → 0 DTE long-put."""
    state = _state(trend="bear", gex="negative")
    cand = SCANNER.scan(state).candidates[0]
    assert cand.strategy_type == "long_put"
    assert cand.signal_legs_hint is not None
    assert cand.signal_legs_hint[0].right == "P"
    assert cand.target_dte == 0


def test_vwap_fade_mode_uses_one_dte_debit_spread() -> None:
    """VWAP-fade sub-mode emits a 1 DTE debit spread (two legs)."""
    state = _state(gex="positive")
    cand = SCANNER.scan(state).candidates[0]
    assert cand.target_dte == 1
    assert cand.strategy_type == "debit_spread"
    assert cand.signal_legs_hint is not None
    assert len(cand.signal_legs_hint) == 2


# ---------------------------------------------------------------------------
# 5. Regime gating — Lock 12 risk_off haircut
# ---------------------------------------------------------------------------


def test_default_emits_two_candidates_when_universe_has_both_etfs() -> None:
    """Without overrides we cap at 2 candidates (SPY + QQQ)."""
    state = _state(gex="negative")
    result = SCANNER.scan(state)
    assert len(result.candidates) == MAX_CANDIDATES_DEFAULT == 2


def test_risk_off_override_caps_candidates_to_one() -> None:
    """Allocation override at the 0.75 threshold forces a single-candidate scan."""
    state = _state(gex="negative", overrides={"I39": 0.75})
    result = SCANNER.scan(state)
    assert len(result.candidates) == MAX_CANDIDATES_RISK_OFF == 1
    # SPY remains rank-1 (top-of-list survives the cut).
    assert result.candidates[0].underlying == "SPY"


def test_risk_off_haircut_applies_kelly_multiplier() -> None:
    """A risk-off override haircuts kelly_fraction by 25% (x0.75)."""
    base = _state(gex="negative")
    haircut = _state(gex="negative", overrides={"I39": 0.75})
    base_kelly = Decimal(base_cand := SCANNER.scan(base).candidates[0].kelly_fraction)
    cut_kelly = Decimal(SCANNER.scan(haircut).candidates[0].kelly_fraction)
    expected = (base_kelly * RISK_OFF_KELLY_HAIRCUT).quantize(Decimal("0.0001"))
    assert cut_kelly == expected
    assert cut_kelly < base_kelly
    # Sanity: stub features produce a kelly_fraction string.
    assert base_cand is not None


def test_zero_allocation_override_pauses_scanner_defensively() -> None:
    """Allocation override of 0.0 short-circuits to an empty result."""
    state = _state(gex="negative", overrides={"I39": 0.0})
    result = SCANNER.scan(state)
    assert result.candidates == ()


def test_full_allocation_override_does_not_haircut() -> None:
    """Override of 1.0 is *not* risk-off; full size and full count emitted."""
    state = _state(gex="negative", overrides={"I39": 1.0})
    result = SCANNER.scan(state)
    assert len(result.candidates) == MAX_CANDIDATES_DEFAULT
    # Kelly equals the un-haircut baseline.
    base_kelly = Decimal(SCANNER.scan(_state(gex="negative")).candidates[0].kelly_fraction)
    assert Decimal(result.candidates[0].kelly_fraction) == base_kelly


def test_other_sleeve_override_does_not_affect_i39() -> None:
    """An override targeting a different sleeve must be ignored."""
    state = _state(gex="negative", overrides={"A": 0.25, "B3": 0.0})
    result = SCANNER.scan(state)
    assert len(result.candidates) == MAX_CANDIDATES_DEFAULT
    # No haircut applied — full kelly survives.
    base = SCANNER.scan(_state(gex="negative")).candidates[0]
    assert result.candidates[0].kelly_fraction == base.kelly_fraction


# ---------------------------------------------------------------------------
# 6. Determinism & schema validity
# ---------------------------------------------------------------------------


def test_scan_is_deterministic_under_identical_state() -> None:
    """Two scans under identical state yield identical trade_ids."""
    state = _state(gex="negative")
    a = SCANNER.scan(state)
    b = SCANNER.scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]


def test_emitted_candidates_pass_pydantic_validation() -> None:
    """Every emitted candidate is a valid Pydantic Candidate (decimal fields well-formed)."""
    import re

    decimal_pat = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
    prob_pat = re.compile(r"^0\.[0-9]{2,4}$")

    for regime in (
        RegimeBands("any", "normal", "any", "negative"),
        RegimeBands("any", "normal", "any", "positive"),
        RegimeBands("any", "elevated", "any", "negative"),
    ):
        state = MarketState(
            as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
            universe=("SPY", "QQQ"),
            regime=regime,
            aum=100_000.0,
        )
        for cand in SCANNER.scan(state).candidates:
            assert isinstance(cand, Candidate)
            assert cand.sleeve_id == "I39"
            assert decimal_pat.match(cand.expected_ev_per_dollar)
            assert prob_pat.match(cand.p_win_base)
            assert decimal_pat.match(cand.ensemble_score)
            assert cand.kelly_fraction is not None
            # Wire serialization must round-trip for downstream Risk.
            wire = cand.to_wire()
            assert wire["sleeve_id"] == "I39"
            assert wire["target_dte"] in {0, 1}


def test_is_active_matches_each_declared_band() -> None:
    """`is_active` returns True under each declared activation band."""
    for band in SCANNER.applicable_regimes:
        # `is_active` requires a *concrete* RegimeBands — substitute "any"
        # axes with concrete neutral values so wildcards still match.
        concrete = RegimeBands(
            trend="neutral" if band.trend == "any" else band.trend,
            vol_level=band.vol_level if band.vol_level != "any" else "normal",
            breadth="neutral" if band.breadth == "any" else band.breadth,
            gex=band.gex if band.gex != "any" else "neutral",
        )
        assert is_active(SCANNER, concrete), f"Sleeve I39 should be active under {concrete}"


def test_inactive_regime_returns_empty_result() -> None:
    """A regime outside any declared band yields zero candidates."""
    state = _state(vol="extreme", gex="negative")
    result = SCANNER.scan(state)
    assert result.candidates == ()


def test_threshold_constant_aligns_with_lock_12_25_percent_reduction() -> None:
    """0.75 multiplier (= 25% reduction) is the Lock-12 risk-off threshold."""
    assert RISK_OFF_THRESHOLD == 0.75
    assert Decimal("0.75") == RISK_OFF_KELLY_HAIRCUT


def test_n_live_trades_differs_between_sub_modes() -> None:
    """Risk's tier selection depends on n_live_trades — modes must be distinguishable."""
    directional = SCANNER.scan(_state(gex="negative")).candidates[0]
    fade = SCANNER.scan(_state(gex="positive")).candidates[0]
    assert directional.n_live_trades != fade.n_live_trades


def test_directional_and_vwap_fade_emit_distinct_trade_ids() -> None:
    """Different sub-modes for the same symbol produce different trade_ids (seed differs)."""
    directional = SCANNER.scan(_state(gex="negative")).candidates[0]
    fade = SCANNER.scan(_state(gex="positive")).candidates[0]
    # Same underlying, same sleeve, but different DTE → trade_id derived from
    # (sleeve, underlying, rank, target_dte) must differ.
    assert directional.underlying == fade.underlying == "SPY"
    assert directional.trade_id != fade.trade_id
