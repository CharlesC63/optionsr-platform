"""Tests for Sleeve QB - Quick Bearish Mean Reversion (Sleeve Plan §2.6).

The §2.6 spec gives the test surface a precise shape:

- The hard regime gate must reject any bull / strong_up trend, no
  matter what the feature dict says (kill criterion §2.6.7).
- The ensemble percentile gate fires only on the top 15 % of the
  trailing 252-day distribution.
- The remaining four gates (close-in-range, volume-declining,
  no-positive-catalyst, RSI(14) ∈ [35, 60]) each individually drop
  candidates that pass everything else.
- The structure must be a put debit vertical (ATM long / ~15-20 % OTM
  short), 7-21 DTE.
- Two scans on identical inputs must produce identical trade_ids
  (replay-safe).

The fixture style mirrors ``test_sleeve_stubs.py``.
"""

from __future__ import annotations

import datetime

import pytest
from optionsr_hypothesis.candidates import Candidate
from optionsr_hypothesis.sleeves import qb
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
    bands_match,
    is_active,
)
from optionsr_hypothesis.sleeves.qb import (
    QB_BOUNCE_VOLUME_RATIO_MAX,
    QB_CLOSE_IN_RANGE_MAX,
    QB_ENSEMBLE_PCTILE_THRESHOLD,
    QB_FORBIDDEN_TRENDS,
    QB_LOOKBACKS,
    QB_RSI14_LOWER,
    QB_RSI14_UPPER,
    QB_TARGET_DTE,
    QB_VALID_TRENDS,
    SCANNER,
    SleeveQB,
    qb_bounce_score,
    qb_ensemble_score,
    qb_gates_pass,
    qb_legs,
    qb_rsi_score,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _bear_regime(
    vol: str = "normal", breadth: str = "contracting", gex: str = "any"
) -> RegimeBands:
    return RegimeBands(trend="bear", vol_level=vol, breadth=breadth, gex=gex)


def _bull_regime() -> RegimeBands:
    return RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="positive")


def _state(
    *,
    regime: RegimeBands,
    universe: tuple[str, ...] = ("SPY",),
    features: dict[str, dict[str, float]] | None = None,
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=regime,
        aum=100_000.0,
        features=features or {},
    )


def _passing_features(**overrides: float | bool) -> dict[str, float | bool]:
    """Feature dict that passes every QB gate by default."""
    base: dict[str, float | bool] = {
        # All four lookbacks at the 95th percentile of overbought.
        "rsi_pctile_2": 0.95,
        "rsi_pctile_5": 0.92,
        "rsi_pctile_10": 0.90,
        "rsi_pctile_20": 0.88,
        # Bounce-anatomy components - also high.
        "ema21_distance_pctile": 0.90,
        "bounce_magnitude_pctile": 0.92,
        "bounce_volume_pctile": 0.40,  # volume can be low - that's the spec
        # Ensemble percentile - pre-computed by the upstream feature
        # pipeline; we give it explicitly so the test does not depend
        # on the back-fill logic.
        "ensemble_pctile": 0.90,
        # Failed-breakout / volume / catalyst gates.
        "close_in_bar_range": 0.30,
        "bounce_volume_ratio": 0.80,
        "has_positive_catalyst": False,
        # B3-equivalent RSI(14) - middle of the [35, 60] band.
        "rsi14": 47.0,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. Constants and protocol shape
# ---------------------------------------------------------------------------


def test_qb_constants_match_sleeve_plan_section_2_6():
    """All numeric constants reflect §2.6.3-§2.6.4 verbatim."""
    assert QB_LOOKBACKS == (2, 5, 10, 20)
    assert pytest.approx(0.85) == QB_ENSEMBLE_PCTILE_THRESHOLD
    assert QB_RSI14_LOWER == 35.0
    assert QB_RSI14_UPPER == 60.0
    assert QB_CLOSE_IN_RANGE_MAX == 0.5
    assert QB_BOUNCE_VOLUME_RATIO_MAX == 1.0
    assert 7 <= QB_TARGET_DTE <= 21
    assert frozenset({"bear", "strong_down"}) == QB_VALID_TRENDS
    assert frozenset({"bull", "strong_up"}) == QB_FORBIDDEN_TRENDS


def test_scanner_conforms_to_protocol():
    assert isinstance(SCANNER, SleeveScanner)
    assert SCANNER.id == "QB"
    assert isinstance(SCANNER.applicable_regimes, tuple)
    assert len(SCANNER.applicable_regimes) >= 1


def test_scanner_applicable_regimes_only_cover_descending_trends():
    """Every declared band must be either bear or strong_down."""
    for band in SCANNER.applicable_regimes:
        assert band.trend in QB_VALID_TRENDS
        # Vol level must be normal or elevated (not extreme - that's B3's
        # capitulation territory; not low - uptrend regime).
        assert band.vol_level in {"normal", "elevated"}


# ---------------------------------------------------------------------------
# 2. Sub-scoring helpers
# ---------------------------------------------------------------------------


def test_qb_rsi_score_equal_weight_of_lookback_percentiles():
    feats = {f"rsi_pctile_{L}": 0.5 for L in QB_LOOKBACKS}
    assert qb_rsi_score(feats) == pytest.approx(0.5)


def test_qb_rsi_score_clamps_out_of_range_inputs():
    feats = {"rsi_pctile_2": 1.7, "rsi_pctile_5": -0.3, "rsi_pctile_10": 0.4, "rsi_pctile_20": 0.6}
    # 1.7 → 1.0; -0.3 → 0.0; 0.4 → 0.4; 0.6 → 0.6 → mean = 0.5
    assert qb_rsi_score(feats) == pytest.approx(0.5)


def test_qb_rsi_score_is_zero_when_no_lookbacks_present():
    assert qb_rsi_score({}) == 0.0


def test_qb_bounce_score_uses_three_components():
    feats = {
        "ema21_distance_pctile": 0.6,
        "bounce_magnitude_pctile": 0.9,
        "bounce_volume_pctile": 0.3,
    }
    assert qb_bounce_score(feats) == pytest.approx(0.6)


def test_qb_ensemble_score_is_50_50_blend():
    feats = {
        "rsi_pctile_2": 1.0,
        "rsi_pctile_5": 1.0,
        "rsi_pctile_10": 1.0,
        "rsi_pctile_20": 1.0,
        "ema21_distance_pctile": 0.0,
        "bounce_magnitude_pctile": 0.0,
        "bounce_volume_pctile": 0.0,
    }
    # 0.5 x 1.0 + 0.5 x 0.0 = 0.5
    assert qb_ensemble_score(feats) == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# 3. Gate evaluation (qb_gates_pass)
# ---------------------------------------------------------------------------


def test_gates_pass_with_textbook_features():
    ok, reason = qb_gates_pass(regime=_bear_regime(), features=_passing_features())
    assert ok
    assert reason is None


def test_gate_kills_bull_regime_unconditionally():
    """Kill criterion §2.6.7 - bull-trend fires must be impossible."""
    ok, reason = qb_gates_pass(regime=_bull_regime(), features=_passing_features())
    assert not ok
    assert reason == "regime_bull_kill"


def test_gate_rejects_neutral_trend():
    neutral = RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="neutral")
    ok, reason = qb_gates_pass(regime=neutral, features=_passing_features())
    assert not ok
    assert reason == "regime_not_descending"


def test_gate_rejects_below_threshold_ensemble():
    feats = _passing_features(ensemble_pctile=0.50)
    ok, reason = qb_gates_pass(regime=_bear_regime(), features=feats)
    assert not ok
    assert reason == "ensemble_below_threshold"


def test_gate_requires_failed_breakout_close_in_lower_half():
    feats = _passing_features(close_in_bar_range=0.80)
    ok, reason = qb_gates_pass(regime=_bear_regime(), features=feats)
    assert not ok
    assert reason == "no_failed_breakout"


def test_gate_rejects_strong_volume_on_bounce():
    feats = _passing_features(bounce_volume_ratio=1.3)
    ok, reason = qb_gates_pass(regime=_bear_regime(), features=feats)
    assert not ok
    assert reason == "bounce_volume_not_declining"


def test_gate_rejects_positive_catalyst():
    feats = _passing_features(has_positive_catalyst=True)
    ok, reason = qb_gates_pass(regime=_bear_regime(), features=feats)
    assert not ok
    assert reason == "positive_catalyst"


def test_gate_rejects_oversold_rsi14_below_35():
    feats = _passing_features(rsi14=20.0)
    ok, reason = qb_gates_pass(regime=_bear_regime(), features=feats)
    assert not ok
    assert reason == "rsi14_out_of_band"


def test_gate_rejects_overbought_rsi14_above_60():
    feats = _passing_features(rsi14=72.0)
    ok, reason = qb_gates_pass(regime=_bear_regime(), features=feats)
    assert not ok
    assert reason == "rsi14_out_of_band"


def test_gate_accepts_strong_down_trend():
    sdown = RegimeBands(
        trend="strong_down", vol_level="elevated", breadth="contracting", gex="negative"
    )
    ok, _ = qb_gates_pass(regime=sdown, features=_passing_features())
    assert ok


# ---------------------------------------------------------------------------
# 4. Leg structure
# ---------------------------------------------------------------------------


def test_qb_legs_are_put_debit_vertical():
    legs = qb_legs()
    assert len(legs) == 2
    rights = [leg.right for leg in legs]
    actions = [leg.action for leg in legs]
    assert rights == ["P", "P"]
    assert actions == ["buy", "sell"]
    # Long ATM, short OTM at a non-ATM offset
    assert legs[0].strike_hint == "ATM"
    assert legs[1].strike_hint != "ATM"


# ---------------------------------------------------------------------------
# 5. End-to-end scan() behaviour
# ---------------------------------------------------------------------------


def test_scan_emits_candidate_when_features_pass_all_gates():
    state = _state(regime=_bear_regime(), features={"SPY": _passing_features()})
    result = SCANNER.scan(state)
    assert isinstance(result, SleeveScanResult)
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert isinstance(cand, Candidate)
    assert cand.sleeve_id == "QB"
    assert cand.underlying == "SPY"
    assert cand.strategy_type == "debit_spread"
    assert cand.target_dte == QB_TARGET_DTE
    assert cand.rank == 1


def test_scan_emits_no_candidates_in_bull_regime_even_with_passing_features():
    """Defense-in-depth - the scanner edge re-asserts the bull kill."""
    state = _state(regime=_bull_regime(), features={"SPY": _passing_features()})
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_scan_drops_symbols_failing_a_single_gate():
    feats = _passing_features(rsi14=80.0)  # overbought RSI(14) - kill
    state = _state(regime=_bear_regime(), features={"SPY": feats})
    result = SCANNER.scan(state)
    assert result.candidates == ()


def test_scan_emits_research_request_for_near_miss_ensemble():
    """Below-threshold ensemble surfaces as a research request, not a candidate."""
    feats = _passing_features(ensemble_pctile=0.50)
    state = _state(regime=_bear_regime(), features={"SPY": feats})
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert len(result.research_requests) == 1
    rr = result.research_requests[0]
    assert rr.sleeve_id == "QB"
    assert rr.underlying == "SPY"
    assert rr.scanner_finding_type == "near_miss"
    assert rr.suggested_lookbacks == QB_LOOKBACKS


def test_scan_falls_back_to_stub_when_features_missing():
    """A symbol with no features still produces a stub candidate so the
    end-to-end pipeline keeps flowing during integration tests."""
    state = _state(regime=_bear_regime(), features={})
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].sleeve_id == "QB"


def test_scan_caps_at_qb_max_candidates():
    """Even with many qualifying symbols, the scanner caps emissions."""
    universe = tuple(f"NAME{i:03d}" for i in range(qb.QB_MAX_CANDIDATES + 5))
    features = {sym: _passing_features() for sym in universe}
    state = _state(regime=_bear_regime(), universe=universe, features=features)
    result = SCANNER.scan(state)
    assert len(result.candidates) == qb.QB_MAX_CANDIDATES


def test_scan_is_deterministic_under_replay():
    """Two scans with identical state must produce identical trade_ids."""
    state = _state(regime=_bear_regime(), features={"SPY": _passing_features()})
    a = SCANNER.scan(state)
    b = SCANNER.scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]


def test_scan_orders_candidates_by_underlying_alphabetically():
    """Universe order must not influence rank - alphabetic sort guarantees
    bit-identical replay even if the caller mutates the universe order."""
    universe = ("ZZZ", "AAA", "MMM")
    features = {sym: _passing_features() for sym in universe}
    state = _state(regime=_bear_regime(), universe=universe, features=features)
    result = SCANNER.scan(state)
    assert [c.underlying for c in result.candidates] == ["AAA", "MMM", "ZZZ"]
    # Ranks are assigned in iteration order.
    assert [c.rank for c in result.candidates] == [1, 2, 3]


def test_scan_assigns_rank_starting_at_one():
    state = _state(
        regime=_bear_regime(),
        universe=("SPY", "QQQ"),
        features={"SPY": _passing_features(), "QQQ": _passing_features()},
    )
    result = SCANNER.scan(state)
    assert {c.rank for c in result.candidates} == {1, 2}


def test_dispatcher_treats_qb_inactive_in_bull_regime():
    """is_active() - used by the dispatcher - must return False for bull."""
    bull = _bull_regime()
    assert not is_active(SCANNER, bull)
    bear = _bear_regime()
    assert is_active(SCANNER, bear)


def test_qb_does_not_overlap_b3_extreme_vol_band():
    """Per §2.6 cross-correlation table, QB is conflict-CON with B3.
    The applicable_regimes deliberately exclude vol_level == 'extreme'."""
    extreme_bands = [b for b in SCANNER.applicable_regimes if b.vol_level == "extreme"]
    assert extreme_bands == []


def test_scan_candidate_is_pydantic_valid():
    """Numeric fields must satisfy the schema decimal-string regex."""
    import re

    decimal_pat = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
    prob_pat = re.compile(r"^0\.[0-9]{2,4}$")
    state = _state(regime=_bear_regime(), features={"SPY": _passing_features()})
    result = SCANNER.scan(state)
    cand = result.candidates[0]
    assert decimal_pat.match(cand.expected_ev_per_dollar)
    assert prob_pat.match(cand.p_win_base)
    assert decimal_pat.match(cand.ensemble_score)
    assert decimal_pat.match(cand.delta_per_contract)


def test_qb_scanner_singleton_dataclass_is_frozen():
    """SleeveQB instances must be immutable - required for replay safety."""
    import dataclasses

    s = SleeveQB()
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.id = "ZZ"  # type: ignore[misc]


def test_scan_empty_universe_returns_empty_result():
    state = _state(regime=_bear_regime(), universe=())
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_each_applicable_regime_band_is_active_under_bands_match():
    """Self-consistency - every declared band must match itself."""
    for band in SCANNER.applicable_regimes:
        assert bands_match(band, band)


def test_features_override_propagates_into_candidate_payload():
    """If the upstream feature pipeline supplies ev/p_win/etc., the
    candidate must reflect those values rather than the deterministic
    backfill."""
    feats = _passing_features()
    feats["ev_per_dollar"] = 0.18  # outside the deterministic 0.05-0.15 band
    feats["p_win_base"] = 0.78
    state = _state(regime=_bear_regime(), features={"SPY": feats})
    result = SCANNER.scan(state)
    cand = result.candidates[0]
    # Decimal-formatted to 4 places.
    assert cand.expected_ev_per_dollar == "0.1800"
    assert cand.p_win_base == "0.7800"
