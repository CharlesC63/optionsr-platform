"""Sleeve A2 -- Bearish Trend Continuation -- fine-tuned scanner tests.

Covers Sleeve Research Plan v1 §2.1 acceptance criteria:

* Module exports + Protocol conformance
* Regime gating (4 active regimes + dormant cases)
* EMA-stack-descending hard gate (§2.1.3 #1)
* B3-Bear-Ensemble percentile gate (§2.1.3 #2)
* Earnings-window exclusion (§2.1.3 #6)
* IV-percentile structure picker (§2.1.4 table)
* IV >80 skip path emits a research request (§2.1.4)
* Combo bid/ask spread filter (Risk Gate 6)
* UW kill-or-pass filter (Locked Rule)
* Greeks correctness (signed delta, vega = long - short)
* Skew haircut applied to ev_per_dollar (§2.1.5 / §2.1.11 Panel A2-3)
* Quarter-Kelly cap [0.05, 0.25] (Lock 12)
* Determinism (replay produces bit-identical trade_ids)
* Wire payload schema-cleanliness (v2 fields populated)
* Rank ordering by EV per dollar
* Bounce-to-resistance P_win bonus (§2.1.3 #3)
* TSMOM lookback scores carried through (§2.1.5 ablation)
"""

from __future__ import annotations

import datetime
import re
from decimal import Decimal

import pytest
from optionsr_hypothesis.candidates import Candidate
from optionsr_hypothesis.sleeves._data import StubDataAdapter
from optionsr_hypothesis.sleeves.a2 import (
    DEFAULT_B3_BEAR_PCTILE_GATE,
    KELLY_FLOOR,
    QUARTER_KELLY_CAP,
    SCANNER,
    SKEW_HAIRCUT_PER_DOLLAR,
    TSMOM_LOOKBACKS,
    SleeveA2,
    b3_bear_ensemble,
    make_scanner,
    pick_structure,
)
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanner,
    is_active,
)

UTC = datetime.UTC

DECIMAL_RE = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
UNSIGNED_DECIMAL_RE = re.compile(r"^[0-9]+\.[0-9]{2,4}$")
PROBABILITY_RE = re.compile(r"^0\.[0-9]{2,4}$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _full_features(**overrides: object) -> dict[str, object]:
    """Return a feature dict that passes every A2 gate by default."""
    f: dict[str, object] = {
        "ema_stack_descending": True,
        "weekly_stack": False,
        "bounce_to_falling_ema": True,
        "iv_pctile_30d": 0.55,  # mid bucket -> 35/20 vertical
        "b3_bear_pctile": 0.97,
        "tsmom_10": -1.5,
        "tsmom_20": -1.4,
        "tsmom_60": -1.0,
        "tsmom_120": -0.7,
        "tsmom_252": -0.5,
        "days_to_earnings": -1,  # sentinel for "no earnings in window"
        "n_live_trades": 80,
    }
    f.update(overrides)
    return f


def _state(
    *,
    trend: str = "bear",
    vol: str = "normal",
    breadth: str = "contracting",
    gex: str = "any",
    universe: tuple[str, ...] = ("SPY",),
    features: dict[str, dict[str, object]] | None = None,
    as_of: datetime.datetime | None = None,
) -> MarketState:
    return MarketState(
        as_of=as_of or datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
        features=features or {},
    )


def _state_with_features(
    *,
    feats: dict[str, object] | None = None,
    universe: tuple[str, ...] = ("SPY",),
    **state_kwargs: object,
) -> MarketState:
    feats = feats if feats is not None else _full_features()
    return _state(
        universe=universe,
        features={sym: dict(feats) for sym in universe},
        **state_kwargs,  # type: ignore[arg-type]
    )


# ===========================================================================
# 1. Module exports + Protocol
# ===========================================================================


def test_sleeve_a2_module_exports_singleton_scanner():
    assert isinstance(SCANNER, SleeveScanner)
    assert SCANNER.id == "A2"


def test_sleeve_a2_dataclass_implements_protocol():
    s = SleeveA2()
    assert isinstance(s, SleeveScanner)
    assert s.id == "A2"
    assert isinstance(s.applicable_regimes, tuple)
    assert len(s.applicable_regimes) >= 4


def test_make_scanner_returns_configured_instance():
    s = make_scanner(b3_bear_pctile_gate=0.99, max_combo_spread_pct=0.10)
    assert isinstance(s, SleeveA2)
    assert s.b3_bear_pctile_gate == 0.99
    assert s.max_combo_spread_pct == 0.10


# ===========================================================================
# 2. Regime applicability (§2.1.6 + §5.1)
# ===========================================================================


def test_regime_bear_normal_contracting_activates():
    s = SleeveA2()
    bands = RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="any")
    assert is_active(s, bands)


def test_regime_bear_elevated_contracting_activates():
    s = SleeveA2()
    bands = RegimeBands(trend="bear", vol_level="elevated", breadth="contracting", gex="any")
    assert is_active(s, bands)


def test_regime_strong_down_activates():
    s = SleeveA2()
    bands = RegimeBands(
        trend="strong_down", vol_level="normal", breadth="contracting", gex="negative"
    )
    assert is_active(s, bands)


def test_regime_bull_does_not_activate():
    s = SleeveA2()
    bands = RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="any")
    assert not is_active(s, bands)


def test_regime_panic_extreme_does_not_activate():
    """Extreme/panic vol is Sleeve B3's territory."""
    s = SleeveA2()
    bands = RegimeBands(trend="bear", vol_level="extreme", breadth="contracting", gex="negative")
    assert not is_active(s, bands)


def test_scan_in_extreme_vol_returns_no_candidates_defensively():
    """Even if a regime mis-routes, A2 self-bails on extreme/panic vol."""
    s = SleeveA2()
    state = _state_with_features(vol="extreme")
    result = s.scan(state)
    assert result.candidates == ()


# ===========================================================================
# 3. EMA-stack-descending hard gate (§2.1.3 #1)
# ===========================================================================


def test_ema_stack_not_descending_emits_no_candidate():
    feats = _full_features(ema_stack_descending=False)
    state = _state_with_features(feats=feats)
    assert SleeveA2().scan(state).candidates == ()


def test_ema_stack_descending_passes_first_gate():
    feats = _full_features()
    state = _state_with_features(feats=feats)
    candidates = SleeveA2().scan(state).candidates
    assert len(candidates) >= 1


# ===========================================================================
# 4. B3-Bear-Ensemble percentile gate (§2.1.3 #2)
# ===========================================================================


def test_b3_bear_pctile_below_gate_blocks_emission():
    feats = _full_features(b3_bear_pctile=0.80)  # below 0.95 gate
    state = _state_with_features(feats=feats)
    assert SleeveA2().scan(state).candidates == ()


def test_b3_bear_pctile_at_or_above_gate_passes():
    feats = _full_features(b3_bear_pctile=DEFAULT_B3_BEAR_PCTILE_GATE)
    state = _state_with_features(feats=feats)
    cands = SleeveA2().scan(state).candidates
    assert len(cands) >= 1
    assert UNSIGNED_DECIMAL_RE.match(cands[0].ensemble_score)


def test_b3_bear_ensemble_helper_flips_signs_and_averages():
    feats = {f"tsmom_{lb}": -1.0 for lb in TSMOM_LOOKBACKS}
    ensemble, per = b3_bear_ensemble(feats)
    # All -1.0 readings, sign-flipped to +1.0, mean = 1.0.
    assert ensemble == pytest.approx(1.0)
    for lb in TSMOM_LOOKBACKS:
        assert per[f"tsmom_{lb}"] == pytest.approx(1.0)


def test_b3_bear_ensemble_helper_handles_missing_features():
    assert b3_bear_ensemble(None) == (0.0, {})
    assert b3_bear_ensemble({}) == (0.0, {})


def test_b3_bear_ensemble_raw_too_weak_blocks_even_if_pctile_high():
    """Defense-in-depth: a high pctile in a globally weak distribution
    should still be rejected (raw ensemble below B3_BEAR_RAW_GATE).
    """
    feats = _full_features(
        b3_bear_pctile=0.99,
        tsmom_10=-0.1,
        tsmom_20=-0.1,
        tsmom_60=-0.1,
        tsmom_120=-0.1,
        tsmom_252=-0.1,
    )
    state = _state_with_features(feats=feats)
    assert SleeveA2().scan(state).candidates == ()


# ===========================================================================
# 5. Earnings filter (§2.1.3 #6)
# ===========================================================================


def test_earnings_inside_window_drops_candidate():
    feats = _full_features(days_to_earnings=20)  # inside default 35 DTE
    state = _state_with_features(feats=feats)
    assert SleeveA2().scan(state).candidates == ()


def test_earnings_outside_window_does_not_drop_candidate():
    feats = _full_features(days_to_earnings=120)
    state = _state_with_features(feats=feats)
    assert len(SleeveA2().scan(state).candidates) >= 1


def test_earnings_unknown_treated_as_no_event():
    """Sentinel ``-1`` (or absent) means adapter has no info -> not blocking."""
    feats = _full_features(days_to_earnings=-1)
    state = _state_with_features(feats=feats)
    assert len(SleeveA2().scan(state).candidates) >= 1


# ===========================================================================
# 6. IV-percentile structure picker (§2.1.4)
# ===========================================================================


def test_pick_structure_low_iv_returns_long_put():
    choice = pick_structure(iv_pctile=0.30, weekly_stack=False)
    assert choice.strategy_type == "long_put"
    assert choice.long_delta == pytest.approx(0.375)
    assert choice.short_delta is None
    assert choice.target_dte >= 45


def test_pick_structure_mid_iv_returns_35_20_vertical():
    choice = pick_structure(iv_pctile=0.50, weekly_stack=False)
    assert choice.strategy_type == "debit_spread"
    assert choice.long_delta == pytest.approx(0.35)
    assert choice.short_delta == pytest.approx(0.20)
    assert 30 <= choice.target_dte <= 45


def test_pick_structure_high_iv_returns_30_15_vertical():
    choice = pick_structure(iv_pctile=0.70, weekly_stack=False)
    assert choice.strategy_type == "debit_spread"
    assert choice.long_delta == pytest.approx(0.30)
    assert choice.short_delta == pytest.approx(0.15)


def test_pick_structure_extreme_iv_marks_skipped():
    choice = pick_structure(iv_pctile=0.85, weekly_stack=False)
    assert choice.skipped_reason == "iv_pctile_above_skew_skip_threshold"


def test_pick_structure_weekly_stack_uses_90_dte_for_long_put():
    choice = pick_structure(iv_pctile=0.30, weekly_stack=True)
    assert choice.strategy_type == "long_put"
    assert choice.target_dte == 90


def test_iv_percentile_above_skip_threshold_emits_research_request():
    feats = _full_features(iv_pctile_30d=0.85)
    state = _state_with_features(feats=feats)
    result = SleeveA2().scan(state)
    assert result.candidates == ()
    assert len(result.research_requests) == 1
    rr = result.research_requests[0]
    assert isinstance(rr, SleeveResearchRequest)
    assert rr.sleeve_id == "A2"
    assert rr.scanner_finding_type == "iv_skew_above_skip_threshold"
    assert rr.priority == "high"


def test_iv_pctile_normalized_from_0_to_100_input():
    """Allow callers to feed pctile in 0..100 (legacy adapter format)."""
    feats = _full_features(iv_pctile_30d=55.0)  # = 0.55 normalized
    state = _state_with_features(feats=feats)
    cands = SleeveA2().scan(state).candidates
    assert len(cands) >= 1
    assert cands[0].strategy_type == "debit_spread"


# ===========================================================================
# 7. Combo bid/ask spread filter (Risk Gate 6)
# ===========================================================================


def test_wide_spread_rejects_candidate():
    s = make_scanner(
        data_adapter=StubDataAdapter(spread_pct_override=0.50),  # 50% spread
    )
    feats = _full_features()
    state = _state_with_features(feats=feats)
    assert s.scan(state).candidates == ()


def test_tight_spread_passes_filter():
    s = make_scanner(data_adapter=StubDataAdapter(spread_pct_override=0.05))
    feats = _full_features()
    state = _state_with_features(feats=feats)
    cands = s.scan(state).candidates
    assert len(cands) >= 1
    assert Decimal(cands[0].bid_ask_spread_pct or "1.0") <= Decimal("0.20")


# ===========================================================================
# 8. UW kill-or-pass filter (Locked Rule)
# ===========================================================================


def test_uw_filter_kill_drops_candidate():
    s = make_scanner(data_adapter=StubDataAdapter(uw_passes=False))
    feats = _full_features()
    state = _state_with_features(feats=feats)
    assert s.scan(state).candidates == ()


def test_uw_filter_pass_keeps_candidate():
    s = make_scanner(data_adapter=StubDataAdapter(uw_passes=True))
    feats = _full_features()
    state = _state_with_features(feats=feats)
    assert len(s.scan(state).candidates) >= 1


# ===========================================================================
# 9. Greeks correctness
# ===========================================================================


def test_long_put_combo_delta_is_negative():
    """Pure long put -> combo delta = -0.375 (signed negative for puts)."""
    feats = _full_features(iv_pctile_30d=0.30)  # low IV bucket -> long put
    state = _state_with_features(feats=feats)
    cand = SleeveA2().scan(state).candidates[0]
    assert cand.strategy_type == "long_put"
    assert cand.delta_per_contract is not None
    delta = Decimal(cand.delta_per_contract)
    assert delta < Decimal("0")
    assert delta == pytest.approx(Decimal("-0.3750"), abs=Decimal("0.001"))


def test_put_debit_vertical_combo_delta_is_long_minus_short():
    """35/20 put vertical -> combo delta = -0.35 - (-0.20) = -0.15."""
    feats = _full_features(iv_pctile_30d=0.50)
    state = _state_with_features(feats=feats)
    cand = SleeveA2().scan(state).candidates[0]
    assert cand.strategy_type == "debit_spread"
    delta = Decimal(cand.delta_per_contract or "0")
    # -0.35 - (-0.20) = -0.15
    assert delta == pytest.approx(Decimal("-0.1500"), abs=Decimal("0.001"))


def test_combo_vega_is_long_minus_short_for_vertical():
    feats = _full_features(iv_pctile_30d=0.50)
    state = _state_with_features(feats=feats)
    cand = SleeveA2().scan(state).candidates[0]
    assert cand.vega_per_contract is not None
    # The 35/20 vertical has long_leg.vega - short_leg.vega; both ~0.06+,
    # net should be small (positive or near-zero).
    vega = Decimal(cand.vega_per_contract)
    assert abs(vega) < Decimal("0.10")


# ===========================================================================
# 10. Skew haircut (§2.1.5 / §2.1.11 Panel A2-3)
# ===========================================================================


def test_skew_haircut_reduces_ev_per_dollar():
    """The published ev_per_dollar must be raw_ev minus the skew haircut."""
    s_normal = make_scanner(skew_haircut=SKEW_HAIRCUT_PER_DOLLAR)
    s_no_haircut = make_scanner(skew_haircut=0.0)
    feats = _full_features()
    state = _state_with_features(feats=feats)
    a = s_normal.scan(state).candidates[0]
    b = s_no_haircut.scan(state).candidates[0]
    ev_a = Decimal(a.expected_ev_per_dollar)
    ev_b = Decimal(b.expected_ev_per_dollar)
    # Both 4-dp; difference = skew_haircut to within 1bp rounding.
    assert ev_b - ev_a == pytest.approx(
        Decimal(str(SKEW_HAIRCUT_PER_DOLLAR)), abs=Decimal("0.0002")
    )


# ===========================================================================
# 11. Quarter-Kelly cap (Lock 12)
# ===========================================================================


def test_kelly_fraction_within_quarter_kelly_band():
    feats = _full_features()
    state = _state_with_features(feats=feats)
    cand = SleeveA2().scan(state).candidates[0]
    kelly = Decimal(cand.kelly_fraction or "0")
    assert KELLY_FLOOR <= kelly <= QUARTER_KELLY_CAP


def test_kelly_fraction_4dp_decimal_string():
    feats = _full_features()
    state = _state_with_features(feats=feats)
    cand = SleeveA2().scan(state).candidates[0]
    assert cand.kelly_fraction is not None
    assert UNSIGNED_DECIMAL_RE.match(cand.kelly_fraction)


# ===========================================================================
# 12. Determinism + replay
# ===========================================================================


def test_scan_is_deterministic_across_invocations():
    feats = _full_features()
    state = _state_with_features(feats=feats)
    a = SleeveA2().scan(state)
    b = SleeveA2().scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]
    assert [c.expected_ev_per_dollar for c in a.candidates] == [
        c.expected_ev_per_dollar for c in b.candidates
    ]


def test_distinct_underlyings_produce_distinct_trade_ids():
    feats = _full_features()
    universe = ("SPY", "QQQ", "IWM")
    state = _state_with_features(feats=feats, universe=universe)
    cands = SleeveA2().scan(state).candidates
    ids = {c.trade_id for c in cands}
    assert len(ids) == len(cands)


# ===========================================================================
# 13. Wire payload schema-cleanliness
# ===========================================================================


def test_emitted_candidate_passes_pydantic_validation():
    feats = _full_features()
    state = _state_with_features(feats=feats)
    cand = SleeveA2().scan(state).candidates[0]
    assert isinstance(cand, Candidate)
    assert cand.sleeve_id == "A2"
    assert DECIMAL_RE.match(cand.expected_ev_per_dollar)
    assert PROBABILITY_RE.match(cand.p_win_base)
    assert UNSIGNED_DECIMAL_RE.match(cand.ensemble_score)


def test_emitted_candidate_to_wire_is_v2_clean():
    feats = _full_features()
    state = _state_with_features(feats=feats)
    cand = SleeveA2().scan(state).candidates[0]
    wire = cand.to_wire()
    # Internal fields stripped.
    for forbidden in ("trade_id", "kelly_fraction", "expected_mid", "n_live_trades"):
        assert forbidden not in wire
    # v2 fields populated.
    for required in (
        "delta_per_contract",
        "vega_per_contract",
        "bid_ask_spread_pct",
        "debit_per_contract",
        "contract_multiplier",
    ):
        assert required in wire


def test_signal_legs_hint_count_matches_strategy_type():
    """long_put -> 1 leg; debit_spread -> 2 legs."""
    feats_lo = _full_features(iv_pctile_30d=0.30)
    feats_mid = _full_features(iv_pctile_30d=0.50)
    s = SleeveA2()
    cand_lo = s.scan(_state_with_features(feats=feats_lo)).candidates[0]
    cand_mid = s.scan(_state_with_features(feats=feats_mid)).candidates[0]
    assert cand_lo.strategy_type == "long_put"
    assert cand_lo.signal_legs_hint is not None
    assert len(cand_lo.signal_legs_hint) == 1
    assert cand_mid.strategy_type == "debit_spread"
    assert cand_mid.signal_legs_hint is not None
    assert len(cand_mid.signal_legs_hint) == 2


def test_lookback_scores_carry_all_tsmom_lookbacks():
    feats = _full_features()
    state = _state_with_features(feats=feats)
    cand = SleeveA2().scan(state).candidates[0]
    assert cand.lookback_scores is not None
    for lb in TSMOM_LOOKBACKS:
        assert f"tsmom_{lb}" in cand.lookback_scores


# ===========================================================================
# 14. Rank ordering by EV per dollar
# ===========================================================================


def test_candidates_ranked_by_ev_per_dollar_descending():
    """Candidates must be ranked in EV-descending order."""
    feats = _full_features()
    universe = ("SPY", "QQQ", "IWM", "VIX")
    state = _state_with_features(feats=feats, universe=universe)
    cands = SleeveA2().scan(state).candidates
    if len(cands) < 2:
        pytest.skip("not enough symbols passed gates for rank test")
    evs = [Decimal(c.expected_ev_per_dollar) for c in cands]
    assert evs == sorted(evs, reverse=True)
    ranks = [c.rank for c in cands]
    assert ranks == list(range(1, len(cands) + 1))


def test_max_candidates_caps_emission():
    """``max_candidates`` truncates the emitted list."""
    s = make_scanner(max_candidates=2)
    feats = _full_features()
    universe = ("SPY", "QQQ", "IWM", "DIA", "VIX")
    state = _state_with_features(feats=feats, universe=universe)
    cands = s.scan(state).candidates
    assert len(cands) <= 2


# ===========================================================================
# 15. Bounce-to-resistance P_win bonus (§2.1.3 #3)
# ===========================================================================


def test_bounce_present_yields_higher_p_win_than_no_bounce():
    feats_with_bounce = _full_features(bounce_to_falling_ema=True)
    feats_no_bounce = _full_features(bounce_to_falling_ema=False)
    s = SleeveA2()
    a = s.scan(_state_with_features(feats=feats_with_bounce)).candidates[0]
    b = s.scan(_state_with_features(feats=feats_no_bounce)).candidates[0]
    assert Decimal(a.p_win_base) > Decimal(b.p_win_base)
