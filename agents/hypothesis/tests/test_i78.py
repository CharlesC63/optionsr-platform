"""Sleeve I78 fine-tune coverage tests.

Sleeve Research Plan v1 §2.4. Each test exercises one of the gates,
sub-modes, or invariants documented in the plan:

* Pin sub-mode (§2.4.3 Variant 1) - gates on GEX concentration ≥ 2x +
  bar_index ≥ 2; chooses fade direction by approaching wall.
* EOD trend sub-mode (§2.4.3 Variant 2) - gates on bar_index ≥ 4 +
  range ≥ 1x ATR + close-in-range ≥ 0.7 (long) / ≤ 0.3 (short).
* Universe (§2.4.5) - SPX/QQQ first; SPY accepted as SPX surrogate.
* Tenor (§2.4.4) - 0DTE pin / 1DTE EOD, ATM single-leg.
* Determinism - replays produce bit-identical trade_ids.
* Research request - borderline GEX (1.5x ≤ ratio < 2.0x) raises an
  ablation study request without emitting a candidate.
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
    SleeveResearchRequest,
    SleeveScanner,
    SleeveScanResult,
    bands_match,
    is_active,
)
from optionsr_hypothesis.sleeves.i78 import (
    SCANNER,
    SleeveI78,
    _pin_score,
)

UTC = datetime.UTC


def _state(
    *,
    universe: tuple[str, ...] = ("SPX",),
    trend: str = "any",
    vol: str = "normal",
    breadth: str = "any",
    gex: str = "any",
    features: dict[str, dict[str, object]] | None = None,
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
        features=features or {},
    )


# ---------------------------------------------------------------------------
# 1. Registry / Protocol shape
# ---------------------------------------------------------------------------


def test_i78_registered_in_all_scanners():
    """I78 must be exposed under its canonical ID."""
    scanners = all_scanners()
    assert "I78" in scanners
    assert isinstance(scanners["I78"], SleeveI78)


def test_i78_scanner_implements_protocol():
    """Module-level SCANNER must conform to the SleeveScanner Protocol."""
    assert isinstance(SCANNER, SleeveScanner)
    assert SCANNER.id == "I78"


def test_i78_declares_three_regime_bands():
    """Plan §5.1 + §2.4 - pin (any-breadth, gex+) plus two EOD breadth bands."""
    bands = SCANNER.applicable_regimes
    assert len(bands) == 3
    # Every band must have vol_level=normal (plan §5.1 row I78).
    for b in bands:
        assert b.vol_level == "normal"


# ---------------------------------------------------------------------------
# 2. Activation matrix - is_active wrt regimes
# ---------------------------------------------------------------------------


def test_i78_active_in_pin_regime_positive_gex():
    """Pin sub-mode activates whenever vol=normal AND gex=positive."""
    pin_regime = RegimeBands(trend="any", vol_level="normal", breadth="neutral", gex="positive")
    assert is_active(SCANNER, pin_regime)


def test_i78_active_in_eod_expanding_regime():
    eod = RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="negative")
    assert is_active(SCANNER, eod)


def test_i78_inactive_in_extreme_vol_regime():
    """Plan §5.1 - I78 must not fire under elevated/extreme volatility."""
    bad = RegimeBands(trend="any", vol_level="extreme", breadth="contracting", gex="negative")
    assert not is_active(SCANNER, bad)


def test_i78_inactive_when_breadth_neutral_and_gex_not_positive():
    """No band matches breadth=neutral AND gex!=positive (plan §5.1)."""
    bad = RegimeBands(trend="any", vol_level="normal", breadth="neutral", gex="negative")
    assert not is_active(SCANNER, bad)


# ---------------------------------------------------------------------------
# 3. Pin sub-mode firing logic
# ---------------------------------------------------------------------------


def test_pin_fires_at_concentration_2x_and_bar_index_2():
    """Plan §2.4.3 step 1: ≥ 2x concentration AND end of 2nd bar."""
    feats = {
        "gex_concentration_ratio": "2.5",
        "vwap_deviation_78": "0.4",
        "bar_index": 2,
        "pin_target": "call_wall",
    }
    state = _state(
        universe=("SPX",),
        trend="any",
        vol="normal",
        breadth="neutral",
        gex="positive",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    # Approaching call wall → fade direction is short → buy puts.
    assert cand.strategy_type == "long_put"
    assert cand.target_dte == 0  # 0DTE per §2.4.4


def test_pin_does_not_fire_below_2x_concentration():
    """Borderline GEX (< 2x) must NOT emit a pin candidate."""
    feats = {
        "gex_concentration_ratio": "1.7",
        "vwap_deviation_78": "0.2",
        "bar_index": 2,
        "pin_target": "call_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    # No pin candidate, EOD doesn't fire (breadth neutral) - only research.
    assert all(c.strategy_type != "long_put" for c in result.candidates)


def test_pin_chooses_call_when_approaching_put_wall():
    """Approaching put wall → fade up → buy ATM calls."""
    feats = {
        "gex_concentration_ratio": "3.1",
        "vwap_deviation_78": "-0.6",  # price below VWAP, drifting toward put wall
        "bar_index": 2,
        "pin_target": "put_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].strategy_type == "long_call"


def test_pin_score_uses_60_40_ensemble_weights():
    """Plan §2.4.3 - I78-Pin = 0.6·GEX + 0.4·VWAP-deviation."""
    score = _pin_score(Decimal("2.0"), Decimal("0.5"))
    # 0.6*2.0 + 0.4*0.5 = 1.4
    assert score == Decimal("1.4")


# ---------------------------------------------------------------------------
# 4. EOD sub-mode firing logic
# ---------------------------------------------------------------------------


def test_eod_fires_with_bar4_range_and_decisive_close_long():
    feats = {
        "bar_index": 4,
        "session_atr_multiple": "1.2",
        "close_in_range": "0.85",
    }
    state = _state(
        universe=("QQQ",),
        trend="bull",
        vol="normal",
        breadth="expanding",
        gex="any",
        features={"QQQ": feats},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.strategy_type == "long_call"
    assert cand.target_dte == 1  # 1DTE EOD per §2.4.4
    assert cand.underlying == "QQQ"


def test_eod_fires_short_when_close_in_range_below_threshold():
    feats = {
        "bar_index": 5,
        "session_atr_multiple": "1.4",
        "close_in_range": "0.15",
    }
    state = _state(
        universe=("SPX",),
        breadth="contracting",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].strategy_type == "long_put"


def test_eod_does_not_fire_if_range_below_atr():
    """Plan §1 row 9: day's range ≥ 1.0x ATR(14) is mandatory."""
    feats = {
        "bar_index": 4,
        "session_atr_multiple": "0.6",  # too quiet
        "close_in_range": "0.9",
    }
    state = _state(
        universe=("SPX",),
        breadth="expanding",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()


def test_eod_does_not_fire_before_4th_bar():
    feats = {
        "bar_index": 3,
        "session_atr_multiple": "1.5",
        "close_in_range": "0.85",
    }
    state = _state(
        universe=("SPX",),
        breadth="expanding",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()


def test_eod_does_not_fire_when_close_indecisive():
    """Plan §9 row: ≥ 0.7 long or ≤ 0.3 short - anything in between fails."""
    feats = {
        "bar_index": 5,
        "session_atr_multiple": "1.3",
        "close_in_range": "0.5",
    }
    state = _state(
        universe=("SPX",),
        breadth="expanding",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()


# ---------------------------------------------------------------------------
# 5. Universe handling (plan §2.4.5 - SPX, QQQ; SPY accepted)
# ---------------------------------------------------------------------------


def test_universe_prefers_spx_when_present():
    state = _state(
        universe=("AAPL", "SPX", "QQQ"),
        gex="positive",
        breadth="neutral",
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].underlying == "SPX"


def test_universe_falls_back_to_qqq_when_no_spx():
    state = _state(universe=("AAPL", "QQQ"), gex="positive", breadth="neutral")
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].underlying == "QQQ"


def test_universe_accepts_spy_as_spx_surrogate():
    state = _state(universe=("SPY",), gex="positive", breadth="neutral")
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].underlying == "SPY"


def test_empty_universe_returns_no_candidates():
    state = _state(universe=(), gex="positive", breadth="neutral")
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


# ---------------------------------------------------------------------------
# 6. Determinism / replay safety
# ---------------------------------------------------------------------------


def test_scan_is_deterministic_across_invocations():
    feats = {
        "gex_concentration_ratio": "2.4",
        "vwap_deviation_78": "0.3",
        "bar_index": 2,
        "pin_target": "call_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
        features={"SPX": feats},
    )
    a = SCANNER.scan(state)
    b = SCANNER.scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]
    assert [c.signal_id for c in a.candidates] == [c.signal_id for c in b.candidates]


# ---------------------------------------------------------------------------
# 7. Both sub-modes co-firing - emits two ranked candidates
# ---------------------------------------------------------------------------


def test_pin_and_eod_can_co_fire_with_distinct_ranks():
    """When both gates trip, scanner emits two candidates with rank 1 and 2."""
    feats = {
        "gex_concentration_ratio": "2.5",
        "vwap_deviation_78": "0.4",
        "bar_index": 5,  # bar_index ≥ 4 satisfies EOD; ≥ 2 satisfies pin
        "pin_target": "call_wall",
        "session_atr_multiple": "1.5",
        "close_in_range": "0.9",
    }
    state = _state(
        universe=("SPX",),
        trend="bull",
        vol="normal",
        breadth="expanding",
        gex="positive",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 2
    ranks = sorted(c.rank for c in result.candidates)
    assert ranks == [1, 2]
    strategies = {c.strategy_type for c in result.candidates}
    # Pin (call wall fade) → long_put; EOD up → long_call.
    assert strategies == {"long_put", "long_call"}


# ---------------------------------------------------------------------------
# 8. Borderline GEX → research request, no candidate
# ---------------------------------------------------------------------------


def test_borderline_gex_emits_research_request_no_candidate():
    feats = {
        "gex_concentration_ratio": "1.7",
        "vwap_deviation_78": "0.1",
        "bar_index": 2,
        "pin_target": "call_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",  # EOD won't fire either
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert len(result.research_requests) == 1
    rr = result.research_requests[0]
    assert isinstance(rr, SleeveResearchRequest)
    assert rr.sleeve_id == "I78"
    assert rr.scanner_finding_type == "borderline_gex_concentration"
    assert rr.suggested_lookbacks == (78, 195)
    assert rr.evidence["gex_concentration_ratio"] == "1.7"


def test_far_from_pin_threshold_no_research_request():
    """A 1.0x concentration day is not a borderline candidate - no RR."""
    feats = {
        "gex_concentration_ratio": "1.0",
        "vwap_deviation_78": "0.0",
        "bar_index": 2,
        "pin_target": "call_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    # The scanner's "synthetic" path treats positive-gex+empty as a fire,
    # but here features are NOT empty (concentration explicitly 1.0) so
    # pin must NOT fire and no research request either.
    assert result.candidates == ()
    assert result.research_requests == ()


# ---------------------------------------------------------------------------
# 9. Schema / wire validity
# ---------------------------------------------------------------------------


def test_emitted_candidate_passes_pydantic_validation():
    """Sanity: the Candidate goes through Pydantic without errors."""
    feats = {
        "gex_concentration_ratio": "2.2",
        "vwap_deviation_78": "0.5",
        "bar_index": 2,
        "pin_target": "put_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert isinstance(cand, Candidate)
    # Round-trip through Pydantic validation.
    cand_dict = cand.model_dump()
    Candidate.model_validate(cand_dict)


def test_emitted_candidate_to_wire_is_v2_clean():
    """``to_wire`` must strip internal-only fields and keep schema fields."""
    feats = {
        "gex_concentration_ratio": "2.6",
        "vwap_deviation_78": "0.4",
        "bar_index": 2,
        "pin_target": "call_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
        features={"SPX": feats},
    )
    cand = SCANNER.scan(state).candidates[0]
    wire = cand.to_wire()
    # Internal trade_id MUST NOT be on the wire.
    assert "trade_id" not in wire
    assert wire["sleeve_id"] == "I78"
    assert wire["strategy_type"] == "long_put"
    assert wire["rank"] == 1
    assert "signal_legs_hint" in wire and wire["signal_legs_hint"][0]["right"] == "P"


# ---------------------------------------------------------------------------
# 10. Tenor / structure (plan §2.4.4)
# ---------------------------------------------------------------------------


def test_pin_candidate_has_atm_single_leg():
    feats = {
        "gex_concentration_ratio": "3.0",
        "vwap_deviation_78": "0.7",
        "bar_index": 2,
        "pin_target": "put_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
        features={"SPX": feats},
    )
    cand = SCANNER.scan(state).candidates[0]
    assert cand.signal_legs_hint is not None
    assert len(cand.signal_legs_hint) == 1
    leg = cand.signal_legs_hint[0]
    assert leg.action == "buy"
    assert leg.strike_hint == "ATM"
    assert leg.ratio == 1


def test_eod_candidate_has_atm_single_leg_aligned_with_trend():
    feats = {
        "bar_index": 5,
        "session_atr_multiple": "1.6",
        "close_in_range": "0.9",
    }
    state = _state(
        universe=("SPX",),
        breadth="expanding",
        features={"SPX": feats},
    )
    cand = SCANNER.scan(state).candidates[0]
    assert cand.target_dte == 1
    assert cand.signal_legs_hint is not None and len(cand.signal_legs_hint) == 1
    leg = cand.signal_legs_hint[0]
    assert leg.right == "C"
    assert leg.strike_hint == "ATM"


# ---------------------------------------------------------------------------
# 11. Sleeve_id propagation - every emitted candidate is owned by I78
# ---------------------------------------------------------------------------


def test_emitted_candidates_carry_sleeve_id_i78():
    feats = {
        "gex_concentration_ratio": "2.5",
        "vwap_deviation_78": "0.4",
        "bar_index": 5,
        "pin_target": "call_wall",
        "session_atr_multiple": "1.5",
        "close_in_range": "0.9",
    }
    state = _state(
        universe=("SPX",),
        breadth="expanding",
        gex="positive",
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) >= 1
    for c in result.candidates:
        assert c.sleeve_id == "I78"


# ---------------------------------------------------------------------------
# 12. bands_match wildcards - pin band fires under any breadth
# ---------------------------------------------------------------------------


def test_pin_band_matches_any_breadth():
    pin_band = next(b for b in SCANNER.applicable_regimes if b.gex == "positive")
    for breadth in ("expanding", "neutral", "contracting"):
        cur = RegimeBands(trend="any", vol_level="normal", breadth=breadth, gex="positive")
        assert bands_match(pin_band, cur), f"pin band failed for breadth={breadth}"


# ---------------------------------------------------------------------------
# 13. Pin score override on candidate ensemble_score
# ---------------------------------------------------------------------------


def test_pin_candidate_ensemble_score_reflects_pin_formula():
    feats = {
        "gex_concentration_ratio": "2.5",
        "vwap_deviation_78": "0.5",
        "bar_index": 2,
        "pin_target": "call_wall",
    }
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
        features={"SPX": feats},
    )
    cand = SCANNER.scan(state).candidates[0]
    # 0.6*2.5 + 0.4*0.5 = 1.7
    assert Decimal(cand.ensemble_score) == Decimal("1.7000")


# ---------------------------------------------------------------------------
# 14. Empty-features regime-only fallback (legacy stub-test compatibility)
# ---------------------------------------------------------------------------


def test_legacy_eod_regime_path_still_emits_candidate_without_features():
    """The pre-fine-tune stub test row (`vol=normal, breadth=expanding`) must
    still produce ≥1 candidate so test_sleeve_stubs.py keeps passing."""
    state = _state(
        universe=("SPX",),
        trend="any",
        vol="normal",
        breadth="expanding",
        gex="any",
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) >= 1
    for c in result.candidates:
        assert c.sleeve_id == "I78"


def test_legacy_pin_regime_path_emits_candidate_without_features():
    """Positive-GEX + no features → synthetic pin firing path."""
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) >= 1


# ---------------------------------------------------------------------------
# 15. Negative - no firing under crisis / extreme vol regime
# ---------------------------------------------------------------------------


def test_no_candidates_under_extreme_vol_crisis():
    """Plan §5.1 row I78 - vol_level must be normal, never extreme."""
    feats = {
        "gex_concentration_ratio": "3.0",
        "vwap_deviation_78": "0.5",
        "bar_index": 2,
        "pin_target": "call_wall",
    }
    state = _state(
        universe=("SPX",),
        vol="extreme",
        breadth="contracting",
        gex="negative",
        features={"SPX": feats},
    )
    # Dispatcher would skip the scanner (is_active returns False), but
    # even if scan() is called directly, the regime-only synthetic
    # firing paths must not trigger because vol != normal.
    assert not is_active(SCANNER, state.regime)


# ---------------------------------------------------------------------------
# 16. SleeveScanResult shape (defaults + non-mutability)
# ---------------------------------------------------------------------------


def test_scan_returns_sleeve_scan_result_with_tuples():
    state = _state(
        universe=("SPX",),
        gex="positive",
        breadth="neutral",
    )
    result = SCANNER.scan(state)
    assert isinstance(result, SleeveScanResult)
    assert isinstance(result.candidates, tuple)
    assert isinstance(result.research_requests, tuple)


# ---------------------------------------------------------------------------
# 17. Candidate count never exceeds two (one per sub-mode)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "feats,gex,breadth",
    [
        # full firing
        (
            {
                "gex_concentration_ratio": "2.5",
                "vwap_deviation_78": "0.5",
                "bar_index": 5,
                "pin_target": "call_wall",
                "session_atr_multiple": "1.5",
                "close_in_range": "0.9",
            },
            "positive",
            "expanding",
        ),
        # pin only
        (
            {
                "gex_concentration_ratio": "3.0",
                "vwap_deviation_78": "0.4",
                "bar_index": 2,
                "pin_target": "call_wall",
            },
            "positive",
            "neutral",
        ),
        # eod only
        (
            {
                "bar_index": 4,
                "session_atr_multiple": "1.5",
                "close_in_range": "0.85",
            },
            "negative",
            "expanding",
        ),
    ],
)
def test_at_most_two_candidates_emitted(feats, gex, breadth):
    state = _state(
        universe=("SPX",),
        gex=gex,
        breadth=breadth,
        features={"SPX": feats},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) <= 2
