"""Sleeve B3 (Capitulation Reversal) - focused unit tests.

Companion to ``tests/test_sleeve_stubs.py``: that module enforces the
shared 12-sleeve stub contract; this module exercises the v2 B3
ensemble logic in
``agents/hypothesis/src/optionsr_hypothesis/sleeves/b3.py`` against the
locked spec in ``optionsr_logs/research/sleeve_B3_ensemble_design.md``
and the Sleeve Research Plan v1 §1.3.

Coverage targets (≥15 tests, per the task brief):

* per_lookback_score sign convention + winsorization + scaling (§2.7)
* ensemble_score equal-weight aggregation (§3.2 / Lock 11)
* lookback_agreement_count gate (§3.3 / Lock 11)
* full gate stack: earnings, ensemble<thresh, agreement<3, IV>0.85,
  sector_breadth_60<0.50, sleeve_A conflict, cooldown (§4.1 / Locks 7-9)
* VIX-conditional structure selection (§1.3.4 / §4.2):
  - VIX > 30: call_debit_spread @ 14-21 DTE
  - VIX 20-30: long_call @ 21-30 DTE
  - VIX < 20: long_call only when ≥5 of 8 categorical filters fire
* Daily new-trade cap (§4.1 #10)
* Research-request emission for near-misses (§7.5 + §1.3.7)
* Backwards compatibility: no-features fallback to stub
* Determinism: trade_id reproducibility under identical inputs
* Candidate validity: lookback_scores populated, sleeve_id matches
"""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from optionsr_hypothesis.candidates import Candidate
from optionsr_hypothesis.sleeves.b3 import (
    B3_COMPONENT_KEYS,
    B3_LOOKBACKS,
    DAILY_NEW_TRADE_CAP,
    ENSEMBLE_SCORE_THRESHOLD,
    IV_RANK_CEILING,
    LOW_VIX_FILTER_COUNT_MIN,
    PER_LOOKBACK_AGREEMENT_COUNT_MIN,
    PER_LOOKBACK_AGREEMENT_THRESHOLD,
    SCANNER,
    SECTOR_BREADTH_FLOOR_60D,
    SleeveB3,
    ensemble_score,
    lookback_agreement_count,
    per_lookback_score,
    select_structure,
)
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanResult,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _panic_regime() -> RegimeBands:
    """Locked B3 activation regime: extreme vol, contracting breadth, neg GEX."""
    return RegimeBands(trend="bear", vol_level="extreme", breadth="contracting", gex="negative")


def _state(
    *,
    universe: tuple[str, ...] = ("SPY",),
    regime: RegimeBands | None = None,
    features: dict[str, dict[str, Any]] | None = None,
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=regime or _panic_regime(),
        aum=100_000.0,
        features=features or {},
    )


def _strong_capitulation_components() -> dict[str, float]:
    """Component values that maximally signal capitulation (each ≥ +3sigma side).

    After sign flips:
    - trend_zscore = -3 (deeply negative return; -1 sign → +3 contribution)
    - persistence_count = +3 (many consecutive down-closes)
    - drawdown_depth = -1 (-100% drawdown; -1 sign → +1 - clipped to +3)
    - volume_confirmation = +3 (panic-volume z-score)
    - sector_breadth = +3 (full sector down)
    - iv_regime_percentile = +3 (post-clipping)

    Resulting raw sum after winsorization: 6 x 3 = 18 → scaled to 20.
    """
    return {
        "trend_zscore": -3.0,
        "persistence_count": 3.0,
        "drawdown_depth": -3.0,
        "volume_confirmation": 3.0,
        "sector_breadth": 3.0,
        "iv_regime_percentile": 3.0,
    }


def _flat_capitulation_components(strength: float = 1.6) -> dict[str, float]:
    """Moderate capitulation - every component +strength after sign flip."""
    return {
        "trend_zscore": -strength,
        "persistence_count": strength,
        "drawdown_depth": -strength,
        "volume_confirmation": strength,
        "sector_breadth": strength,
        "iv_regime_percentile": strength,
    }


def _b3_features(
    *,
    per_lookback: dict[int, dict[str, float]] | None = None,
    iv_rank: float = 0.50,
    sector_breadth_60: float = 0.55,
    vix_level: float = 32.0,
    earnings_blackout: bool = False,
    sleeve_a_open: bool = False,
    cooldown: bool = False,
    categorical_filters: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Build a feature dict for one symbol that the v2 scanner consumes."""
    if per_lookback is None:
        comp = _strong_capitulation_components()
        per_lookback = {L: dict(comp) for L in B3_LOOKBACKS}
    feat: dict[str, Any] = {
        "b3_components": per_lookback,
        "iv_rank": iv_rank,
        "sector_breadth_60": sector_breadth_60,
        "vix_level": vix_level,
        "earnings_blackout": earnings_blackout,
        "sleeve_a_open": sleeve_a_open,
        "b3_cooldown_active": cooldown,
    }
    if categorical_filters is not None:
        feat["b3_categorical_filters"] = categorical_filters
    return feat


# ---------------------------------------------------------------------------
# 1. per_lookback_score - sign, winsorization, scaling
# ---------------------------------------------------------------------------


def test_per_lookback_score_strong_capitulation_caps_at_20() -> None:
    """All six components at maximum capitulation → scaled score = 20."""
    score = per_lookback_score(_strong_capitulation_components())
    assert score == pytest.approx(20.0)


def test_per_lookback_score_neutral_inputs_returns_midpoint() -> None:
    """Six zero components → raw sum = 0 → scaled to mid (10.0)."""
    score = per_lookback_score(dict.fromkeys(B3_COMPONENT_KEYS, 0.0))
    assert score == pytest.approx(10.0)


def test_per_lookback_score_strong_anti_capitulation_floors_at_0() -> None:
    """Inverse signs → raw sum = -18 → scaled to 0."""
    inv = {
        "trend_zscore": 3.0,  # rally; with -1 sign becomes -3 → winsorized to -3
        "persistence_count": -3.0,
        "drawdown_depth": 3.0,
        "volume_confirmation": -3.0,
        "sector_breadth": -3.0,
        "iv_regime_percentile": -3.0,
    }
    assert per_lookback_score(inv) == pytest.approx(0.0)


def test_per_lookback_score_winsorizes_extreme_inputs() -> None:
    """A 100-sigma trend_zscore must not produce > 20 - clipped at 3sigma."""
    extreme = _strong_capitulation_components()
    extreme["trend_zscore"] = -100.0
    extreme["persistence_count"] = 100.0
    assert per_lookback_score(extreme) == pytest.approx(20.0)


def test_per_lookback_score_missing_component_returns_zero() -> None:
    """Partial component dicts → 0.0 (graceful degradation, not partial sum)."""
    incomplete = _strong_capitulation_components()
    incomplete.pop("iv_regime_percentile")
    assert per_lookback_score(incomplete) == 0.0


# ---------------------------------------------------------------------------
# 2. ensemble_score - equal-weight aggregation (Decision Lock 11)
# ---------------------------------------------------------------------------


def test_ensemble_score_equal_weights_all_lookbacks() -> None:
    """Mean of per-lookback scores; verifies Decision Lock 11 (equal-weight)."""
    per = {10: 8.0, 20: 12.0, 40: 14.0, 60: 16.0, 120: 10.0}
    assert ensemble_score(per) == pytest.approx(60.0 / 5)


def test_ensemble_score_empty_returns_zero() -> None:
    assert ensemble_score({}) == 0.0


def test_lookback_agreement_count_gate() -> None:
    """≥3 of 5 above 11.0 floor - Plan §1.3.3 / Design §3.3."""
    per = {10: 12.0, 20: 11.0, 40: 9.0, 60: 13.0, 120: 8.0}
    assert lookback_agreement_count(per, threshold=PER_LOOKBACK_AGREEMENT_THRESHOLD) == 3


# ---------------------------------------------------------------------------
# 3. select_structure - VIX-conditional Plan §1.3.4 + Design §4.2
# ---------------------------------------------------------------------------


def test_select_structure_high_vix_emits_call_debit_spread_14_21_dte() -> None:
    out = select_structure(vix_level=35.0, categorical_filter_count=0)
    assert out is not None
    strategy_type, dte_min, dte_max, legs = out
    assert strategy_type == "debit_spread"
    assert (dte_min, dte_max) == (14, 21)
    assert len(legs) == 2  # debit spread = 2 legs


def test_select_structure_mid_vix_emits_long_call_21_30_dte() -> None:
    out = select_structure(vix_level=25.0, categorical_filter_count=0)
    assert out is not None
    strategy_type, dte_min, dte_max, legs = out
    assert strategy_type == "long_call"
    assert (dte_min, dte_max) == (21, 30)
    assert len(legs) == 1


def test_select_structure_low_vix_requires_5_of_8_categorical_filters() -> None:
    """VIX < 20 with < 5 filters → no structure (Plan §1.3.4 row 3)."""
    blocked = select_structure(vix_level=15.0, categorical_filter_count=4)
    assert blocked is None
    allowed = select_structure(vix_level=15.0, categorical_filter_count=LOW_VIX_FILTER_COUNT_MIN)
    assert allowed is not None
    assert allowed[0] == "long_call"


# ---------------------------------------------------------------------------
# 4. Scanner - happy path + gate stack (Design §4.1)
# ---------------------------------------------------------------------------


def test_scanner_emits_candidate_when_all_gates_pass() -> None:
    """Strong capitulation across all 5 lookbacks + clean gates → 1 candidate."""
    feat = _b3_features()
    state = _state(features={"NVDA": feat})
    state = MarketState(
        as_of=state.as_of,
        universe=("NVDA",),
        regime=state.regime,
        aum=state.aum,
        features=state.features,
    )
    result = SCANNER.scan(state)
    assert isinstance(result, SleeveScanResult)
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert isinstance(cand, Candidate)
    assert cand.sleeve_id == "B3"
    assert cand.underlying == "NVDA"
    # High VIX path → debit spread, target_dte mid-band of 14-21 = 17.
    assert cand.strategy_type == "debit_spread"
    # Per-lookback breakdown surfaced in lookback_scores for the wire payload.
    assert cand.lookback_scores is not None
    assert set(cand.lookback_scores.keys()) == {f"B3_{L}" for L in B3_LOOKBACKS}
    # ensemble_score should match the equal-weight mean (and be ≥ threshold).
    assert float(cand.ensemble_score) >= ENSEMBLE_SCORE_THRESHOLD


def test_scanner_blocks_on_iv_rank_above_ceiling() -> None:
    """IV rank > 0.85 (Decision Lock 7) blocks entry but emits research request."""
    feat = _b3_features(iv_rank=0.95)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()
    # The ensemble is at 20.0 (max) - far above the agreement threshold -
    # so a near-miss research request fires.
    assert len(result.research_requests) == 1
    rr = result.research_requests[0]
    assert isinstance(rr, SleeveResearchRequest)
    assert "iv_rank_above_ceiling" in rr.evidence["failed_gates"]


def test_scanner_blocks_on_low_sector_breadth() -> None:
    """sector_breadth_60 < 0.50 (Decision Lock 8) blocks entry."""
    feat = _b3_features(sector_breadth_60=0.30)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert len(result.research_requests) == 1
    assert "sector_breadth_below_floor" in result.research_requests[0].evidence["failed_gates"]


def test_scanner_blocks_on_earnings_blackout_no_research_request() -> None:
    """Mechanical (earnings) blocks emit no research request - pure operational gate."""
    feat = _b3_features(earnings_blackout=True)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_scanner_blocks_on_sleeve_a_conflict() -> None:
    """Sleeve A open on same name → suppress B3 (Design §4.1 #8)."""
    feat = _b3_features(sleeve_a_open=True)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()
    # Sleeve A conflict is mechanical → no research request.
    assert result.research_requests == ()


def test_scanner_blocks_on_active_cooldown() -> None:
    """5-day cooldown after exit → suppress B3 (Design §4.1 #9)."""
    feat = _b3_features(cooldown=True)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_scanner_blocks_on_low_ensemble_score() -> None:
    """Ensemble below 12 → no candidate, no research (not even close)."""
    # strength=0.1 → per-lookback score ~10.3, ensemble well below the
    # near-miss research floor of 11 → research request also suppressed.
    weak = _flat_capitulation_components(strength=0.1)
    feat = _b3_features(per_lookback={L: dict(weak) for L in B3_LOOKBACKS})
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()
    # Ensemble below the agreement floor → research request suppressed.
    assert result.research_requests == ()


def test_scanner_blocks_on_insufficient_lookback_agreement() -> None:
    """Only 2 of 5 lookbacks above the agreement floor → blocked."""
    strong = _strong_capitulation_components()
    weak = dict.fromkeys(B3_COMPONENT_KEYS, 0.0)
    per = {
        10: dict(strong),
        20: dict(strong),
        40: dict(weak),
        60: dict(weak),
        120: dict(weak),
    }
    feat = _b3_features(per_lookback=per)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    # Mean = (20+20+10+10+10)/5 = 14 → ensemble passes; agreement = 2 → blocks.
    assert result.candidates == ()


# ---------------------------------------------------------------------------
# 5. Daily new-trade cap (Design §4.1 #10)
# ---------------------------------------------------------------------------


def test_scanner_caps_daily_new_entries() -> None:
    """≥3 candidates eligible → only DAILY_NEW_TRADE_CAP emitted; rest deferred."""
    feat = _b3_features()
    universe = ("NVDA", "AAPL", "TSLA", "META")
    features = {sym: dict(feat) for sym in universe}
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=_panic_regime(),
        aum=100_000.0,
        features=features,
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == DAILY_NEW_TRADE_CAP
    # Displaced names get a low-priority research request.
    assert len(result.research_requests) == len(universe) - DAILY_NEW_TRADE_CAP
    for rr in result.research_requests:
        assert rr.scanner_finding_type == "b3_daily_cap_displaced"


# ---------------------------------------------------------------------------
# 6. VIX-conditional structure on the scanner end-to-end
# ---------------------------------------------------------------------------


def test_scanner_picks_long_call_in_mid_vix_regime() -> None:
    feat = _b3_features(vix_level=24.0)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.strategy_type == "long_call"
    assert cand.target_dte == (21 + 30) // 2


def test_scanner_low_vix_requires_categorical_filters_else_no_candidate() -> None:
    feat = _b3_features(
        vix_level=18.0,
        categorical_filters={
            k: False
            for k in (
                "vix_99_pct_and_term_inverted",
                "rsi2_extreme",
                "price_2sd_below_sma20",
                "volume_3x_avg",
            )
        },
    )
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()


def test_scanner_low_vix_emits_when_5_filters_fire() -> None:
    cats = {
        "vix_99_pct_and_term_inverted": True,
        "rsi2_extreme": True,
        "price_2sd_below_sma20": True,
        "volume_3x_avg": True,
        "down_5pct_in_3_sessions": True,
    }
    feat = _b3_features(vix_level=18.0, categorical_filters=cats)
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].strategy_type == "long_call"


# ---------------------------------------------------------------------------
# 7. Determinism + identity
# ---------------------------------------------------------------------------


def test_scanner_is_deterministic() -> None:
    """Two invocations under identical state → identical trade_ids."""
    feat = _b3_features()
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": feat},
    )
    a = SCANNER.scan(state)
    b = SCANNER.scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]


def test_scanner_id_and_applicable_regimes() -> None:
    sleeve = SleeveB3()
    assert sleeve.id == "B3"
    # Three locked bands per Plan §5.1: elevated / extreme / panic vol.
    assert len(sleeve.applicable_regimes) == 3
    for band in sleeve.applicable_regimes:
        assert band.breadth == "contracting"
        assert band.gex == "negative"
        assert band.vol_level in {"elevated", "extreme", "panic"}


# ---------------------------------------------------------------------------
# 8. Backwards compatibility - no-features fallback to legacy stub
# ---------------------------------------------------------------------------


def test_scanner_falls_back_to_stub_when_no_features_supplied() -> None:
    """``state.features = {}`` → produce one stub candidate (legacy contract)."""
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("SPY",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.sleeve_id == "B3"
    assert cand.underlying == "SPY"


def test_scanner_does_not_emit_stub_when_some_features_present() -> None:
    """If any name has features, no stub fallback - real path only."""
    bad_feat = {"random_unrelated_feature": 1.0}  # no b3_components
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": bad_feat},
    )
    result = SCANNER.scan(state)
    # No b3_components → no candidate. Not a stub fallback.
    assert result.candidates == ()


# ---------------------------------------------------------------------------
# 9. Flat-shape feature surface (alternative input format)
# ---------------------------------------------------------------------------


def test_scanner_accepts_flat_feature_keys() -> None:
    """Tests the b3_<component>_<L> flat shape from _data adapter style."""
    flat: dict[str, Any] = {}
    for lookback in B3_LOOKBACKS:
        for k, v in _strong_capitulation_components().items():
            flat[f"b3_{k}_{lookback}"] = v
    flat.update(
        iv_rank=0.50,
        sector_breadth_60=0.55,
        vix_level=32.0,
    )
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("NVDA",),
        regime=_panic_regime(),
        aum=100_000.0,
        features={"NVDA": flat},
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1


# ---------------------------------------------------------------------------
# 10. Constants sanity - Decision Lock 7-12 enforcement
# ---------------------------------------------------------------------------


def test_locked_constants_match_decision_locks() -> None:
    """Decision Locks 7-11: parameters frozen 2026-05-01 - guard against drift."""
    # Lock 2: 5 lookbacks
    assert B3_LOOKBACKS == (10, 20, 40, 60, 120)
    # Lock 7: IV rank ceiling
    assert IV_RANK_CEILING == 0.85
    # Lock 8: sector breadth floor
    assert SECTOR_BREADTH_FLOOR_60D == 0.50
    # Lock 10: ensemble threshold
    assert ENSEMBLE_SCORE_THRESHOLD == 12.0
    # Lock 11: per-lookback agreement
    assert PER_LOOKBACK_AGREEMENT_THRESHOLD == 11.0
    assert PER_LOOKBACK_AGREEMENT_COUNT_MIN == 3
    # Daily cap
    assert DAILY_NEW_TRADE_CAP == 2
    # Six components
    assert len(B3_COMPONENT_KEYS) == 6
