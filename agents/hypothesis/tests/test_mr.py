"""Sleeve MR — fine-tuned scanner tests.

Sleeve Research Plan v1 §MR. Mean-reversion scanner on liquid index ETFs
that maps RSI / Bollinger / VWAP extremes to v2 credit-spread or
iron-condor candidates.

Target ≥15 tests. Coverage:

* Registration + Protocol shape
* Applicable-regimes table mirrors Sleeve Plan §5.1 + Lock 12
* :func:`classify` lookup table (RSI, BB, VWAP combinations)
* Strategy / leg geometry per finding kind
* End-to-end scan: oversold, overbought, compressed, vwap_divergence, none
* Determinism across invocations
* Universe whitelist (off-list symbols ignored)
* Empty universe / paused-style returns empty
* Stub-back-compat path (no features → 1 IC in compressed regime)
* Per-scan candidate cap (defence-in-depth)
* Pydantic validity of every emitted candidate
* Lock 12: applicable_regimes covers ``risk_on_low_vol``-projecting band
"""

from __future__ import annotations

import datetime
import re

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
from optionsr_hypothesis.sleeves.mr import (
    BB_LOWER_TOUCH,
    BB_UPPER_TOUCH,
    BB_WIDTH_COMPRESSION,
    DEFAULT_UNIVERSE,
    RSI_DEEP_OVERBOUGHT,
    RSI_DEEP_OVERSOLD,
    RSI_NEUTRAL_HIGH,
    RSI_NEUTRAL_LOW,
    RSI_OVERBOUGHT,
    RSI_OVERSOLD,
    SCANNER,
    VWAP_Z_EXTREME,
    MRFinding,
    SleeveMR,
    classify,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state(
    *,
    trend: str = "neutral",
    vol: str = "normal",
    breadth: str = "neutral",
    gex: str = "positive",
    universe: tuple[str, ...] = DEFAULT_UNIVERSE,
    features: dict[str, dict[str, float]] | None = None,
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
        features=features or {},
    )


# ---------------------------------------------------------------------------
# 1. Registration & Protocol shape
# ---------------------------------------------------------------------------


def test_mr_registered_in_all_scanners() -> None:
    scanners = all_scanners()
    assert "MR" in scanners
    assert scanners["MR"].id == "MR"


def test_module_singleton_is_sleevemr_instance() -> None:
    assert isinstance(SCANNER, SleeveMR)
    assert SCANNER.id == "MR"
    # And conforms to the SleeveScanner protocol structurally.
    assert isinstance(SCANNER, SleeveScanner)


def test_default_universe_is_liquid_index_etfs() -> None:
    """Sleeve Plan §MR scopes MR to SPY / QQQ / IWM."""
    assert DEFAULT_UNIVERSE == ("SPY", "QQQ", "IWM")
    assert SleeveMR().universe_whitelist == frozenset(DEFAULT_UNIVERSE)


# ---------------------------------------------------------------------------
# 2. Applicable regimes (Sleeve Plan §5.1 + Lock 12)
# ---------------------------------------------------------------------------


def test_applicable_regimes_cover_lock12_risk_on_low_vol_band() -> None:
    """``risk_on_low_vol`` projects to (neutral, low, neutral, positive).

    Lock 12 boosts MR by +15% in that regime, so it MUST be in our
    activation set.
    """
    target = RegimeBands(trend="neutral", vol_level="low", breadth="neutral", gex="positive")
    assert is_active(SCANNER, target)


def test_applicable_regimes_include_normal_vol_compressed_band() -> None:
    """The classic neutral/normal/positive-GEX iron-condor band activates MR."""
    target = RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="positive")
    assert is_active(SCANNER, target)


def test_applicable_regimes_include_iv_rich_one_sided_band() -> None:
    """IV-rich (elevated vol) but neutral trend + breadth still activates MR."""
    target = RegimeBands(trend="neutral", vol_level="elevated", breadth="neutral", gex="positive")
    assert is_active(SCANNER, target)


def test_applicable_regimes_exclude_extreme_vol() -> None:
    """vol_level=extreme is Sleeve B3's territory — MR must NOT activate."""
    panic = RegimeBands(trend="neutral", vol_level="extreme", breadth="contracting", gex="negative")
    assert not is_active(SCANNER, panic)


def test_applicable_regimes_exclude_directional_trends() -> None:
    """MR is for neutral tape — bull/bear/strong_up trends must NOT activate it."""
    for trend in ("bull", "bear", "strong_up", "strong_down"):
        band = RegimeBands(trend=trend, vol_level="normal", breadth="neutral", gex="positive")
        assert not is_active(SCANNER, band), f"trend={trend} unexpectedly active"


def test_applicable_regimes_exclude_negative_gex() -> None:
    """Negative GEX is sleeve 0DTE-Dir / B3 territory; MR must stay quiet."""
    band = RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="negative")
    assert not is_active(SCANNER, band)


# ---------------------------------------------------------------------------
# 3. classify() lookup table
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rsi, expected_kind, expected_seed",
    [
        (15.0, "oversold", 1),  # deep oversold
        (25.0, "oversold", 2),  # moderate oversold
        (RSI_OVERSOLD, "oversold", 2),  # boundary inclusive
        (RSI_DEEP_OVERSOLD, "oversold", 1),  # boundary deep inclusive
        (50.0, "none", 99),  # neutral, no extra signal
        (RSI_OVERBOUGHT, "overbought", 2),  # boundary inclusive
        (75.0, "overbought", 2),  # moderate
        (RSI_DEEP_OVERBOUGHT, "overbought", 1),  # deep boundary inclusive
        (90.0, "overbought", 1),  # deep
    ],
)
def test_classify_rsi_branches(rsi: float, expected_kind: str, expected_seed: int) -> None:
    """RSI alone (BB & VWAP neutral) maps to the right kind / rank seed."""
    f = {"rsi_14": rsi, "bb_pct_b": 0.5, "bb_width_pct": 0.06, "vwap_z": 0.0}
    finding = classify(f)
    assert finding.kind == expected_kind
    assert finding.rank_seed == expected_seed


def test_classify_compressed_iron_condor() -> None:
    """Neutral RSI + tight BB width → 2-sided iron-condor finding."""
    f = {
        "rsi_14": 50.0,
        "bb_pct_b": 0.5,
        "bb_width_pct": BB_WIDTH_COMPRESSION - 0.005,
        "vwap_z": 0.0,
    }
    finding = classify(f)
    assert finding.kind == "compressed"
    assert finding.rank_seed == 3


def test_classify_vwap_divergence_research_only() -> None:
    """|z|≥2 with RSI in [40,60] and no BB compression → research-only."""
    f = {"rsi_14": 50.0, "bb_pct_b": 0.5, "bb_width_pct": 0.06, "vwap_z": 2.5}
    finding = classify(f)
    assert finding.kind == "vwap_divergence"
    assert finding.vwap_confirms is True


def test_classify_bb_confirms_oversold() -> None:
    """Lower-band touch reinforces the oversold finding."""
    f = {
        "rsi_14": 25.0,
        "bb_pct_b": BB_LOWER_TOUCH - 0.01,
        "bb_width_pct": 0.06,
        "vwap_z": -2.5,
    }
    finding = classify(f)
    assert finding.kind == "oversold"
    assert finding.bb_confirms is True
    assert finding.vwap_confirms is True  # negative z confirms oversold direction


def test_classify_bb_confirms_overbought() -> None:
    """Upper-band touch reinforces the overbought finding."""
    f = {
        "rsi_14": 75.0,
        "bb_pct_b": BB_UPPER_TOUCH + 0.01,
        "bb_width_pct": 0.06,
        "vwap_z": 2.5,
    }
    finding = classify(f)
    assert finding.kind == "overbought"
    assert finding.bb_confirms is True
    assert finding.vwap_confirms is True


def test_classify_vwap_z_sign_must_match_rsi_extreme() -> None:
    """A positive VWAP z paired with oversold RSI must NOT count as confirming."""
    f = {"rsi_14": 25.0, "bb_pct_b": 0.5, "bb_width_pct": 0.06, "vwap_z": 2.5}
    finding = classify(f)
    assert finding.kind == "oversold"
    assert finding.vwap_confirms is False  # sign mismatch


def test_classify_thresholds_constants_are_sane() -> None:
    """Threshold constants match the Sleeve Plan §MR locked values."""
    assert RSI_OVERSOLD == 30.0
    assert RSI_OVERBOUGHT == 70.0
    assert RSI_DEEP_OVERSOLD == 20.0
    assert RSI_DEEP_OVERBOUGHT == 80.0
    assert RSI_NEUTRAL_LOW == 40.0
    assert RSI_NEUTRAL_HIGH == 60.0
    assert BB_WIDTH_COMPRESSION == 0.04
    assert VWAP_Z_EXTREME == 2.0


# ---------------------------------------------------------------------------
# 4. End-to-end scan() — strategy selection & legs
# ---------------------------------------------------------------------------


def test_scan_oversold_emits_put_credit_spread() -> None:
    feats = {"SPY": {"rsi_14": 18.0, "bb_pct_b": 0.0, "bb_width_pct": 0.06, "vwap_z": -2.5}}
    result = SCANNER.scan(_state(features=feats))
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.strategy_type == "credit_spread"
    assert cand.target_dte == 21
    assert cand.signal_legs_hint is not None
    rights = [leg.right for leg in cand.signal_legs_hint]
    assert rights == ["P", "P"]
    actions = [leg.action for leg in cand.signal_legs_hint]
    assert actions == ["sell", "buy"]


def test_scan_overbought_emits_call_credit_spread() -> None:
    feats = {"SPY": {"rsi_14": 82.0, "bb_pct_b": 1.0, "bb_width_pct": 0.06, "vwap_z": 2.5}}
    result = SCANNER.scan(_state(features=feats))
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.strategy_type == "credit_spread"
    assert cand.target_dte == 21
    assert cand.signal_legs_hint is not None
    rights = [leg.right for leg in cand.signal_legs_hint]
    assert rights == ["C", "C"]


def test_scan_compressed_emits_iron_condor() -> None:
    feats = {
        "SPY": {
            "rsi_14": 50.0,
            "bb_pct_b": 0.5,
            "bb_width_pct": 0.02,
            "vwap_z": 0.0,
        }
    }
    result = SCANNER.scan(_state(features=feats))
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.strategy_type == "iron_condor"
    assert cand.target_dte == 14
    assert cand.signal_legs_hint is not None
    assert len(cand.signal_legs_hint) == 4


def test_scan_vwap_divergence_emits_research_request_not_candidate() -> None:
    feats = {"SPY": {"rsi_14": 50.0, "bb_pct_b": 0.5, "bb_width_pct": 0.06, "vwap_z": 2.5}}
    result = SCANNER.scan(_state(features=feats))
    assert result.candidates == ()
    assert len(result.research_requests) == 1
    req = result.research_requests[0]
    assert isinstance(req, SleeveResearchRequest)
    assert req.sleeve_id == "MR"
    assert req.underlying == "SPY"
    assert req.scanner_finding_type == "vwap_divergence"
    assert req.suggested_lookbacks == (5, 10, 20, 60)


def test_scan_none_finding_emits_nothing_when_features_provided() -> None:
    """Provided-but-uninteresting features yield zero candidates and zero requests."""
    feats = {"SPY": {"rsi_14": 50.0, "bb_pct_b": 0.5, "bb_width_pct": 0.06, "vwap_z": 0.0}}
    result = SCANNER.scan(_state(features=feats))
    assert result == SleeveScanResult(candidates=(), research_requests=())


# ---------------------------------------------------------------------------
# 5. Multi-symbol ranking + cap
# ---------------------------------------------------------------------------


def test_scan_ranks_deep_extreme_above_moderate_extreme() -> None:
    """A deep-oversold SPY out-ranks a moderately-overbought QQQ."""
    feats = {
        "SPY": {"rsi_14": 18.0, "bb_pct_b": 0.0, "bb_width_pct": 0.06, "vwap_z": -2.5},
        "QQQ": {"rsi_14": 72.0, "bb_pct_b": 1.0, "bb_width_pct": 0.06, "vwap_z": 2.5},
    }
    result = SCANNER.scan(_state(features=feats))
    assert [c.underlying for c in result.candidates] == ["SPY", "QQQ"]
    assert [c.rank for c in result.candidates] == [1, 2]


def test_scan_caps_emitted_candidates() -> None:
    """Per-scan cap applies even with many qualifying symbols."""
    scanner = SleeveMR(
        universe_whitelist=frozenset({"SPY", "QQQ", "IWM"}),
        max_candidates_per_scan=2,
    )
    feats = {
        s: {"rsi_14": 18.0, "bb_pct_b": 0.0, "bb_width_pct": 0.06, "vwap_z": -2.5}
        for s in ("SPY", "QQQ", "IWM")
    }
    result = scanner.scan(_state(features=feats))
    assert len(result.candidates) == 2


# ---------------------------------------------------------------------------
# 6. Determinism
# ---------------------------------------------------------------------------


def test_scan_is_deterministic_across_invocations() -> None:
    feats = {"SPY": {"rsi_14": 18.0, "bb_pct_b": 0.0, "bb_width_pct": 0.06, "vwap_z": -2.5}}
    a = SCANNER.scan(_state(features=feats))
    b = SCANNER.scan(_state(features=feats))
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]


def test_different_strategies_produce_different_trade_ids() -> None:
    """Iron-condor SPY vs put-credit-spread SPY must have distinct trade_ids."""
    ic = SCANNER.scan(
        _state(
            features={
                "SPY": {
                    "rsi_14": 50.0,
                    "bb_pct_b": 0.5,
                    "bb_width_pct": 0.02,
                    "vwap_z": 0.0,
                }
            }
        )
    )
    pcs = SCANNER.scan(
        _state(
            features={
                "SPY": {
                    "rsi_14": 18.0,
                    "bb_pct_b": 0.0,
                    "bb_width_pct": 0.06,
                    "vwap_z": -2.5,
                }
            }
        )
    )
    assert ic.candidates[0].trade_id != pcs.candidates[0].trade_id


# ---------------------------------------------------------------------------
# 7. Universe filter
# ---------------------------------------------------------------------------


def test_scan_skips_off_whitelist_symbols() -> None:
    """Symbols outside the liquid-index-ETF whitelist must be ignored."""
    feats = {"AAPL": {"rsi_14": 18.0, "bb_pct_b": 0.0, "bb_width_pct": 0.06, "vwap_z": -2.5}}
    result = SCANNER.scan(_state(universe=("AAPL",), features=feats))
    assert result.candidates == ()
    assert result.research_requests == ()


def test_scan_returns_empty_on_empty_universe() -> None:
    result = SCANNER.scan(_state(universe=()))
    assert result.candidates == ()
    assert result.research_requests == ()


# ---------------------------------------------------------------------------
# 8. Stub-back-compat (no features supplied) + Pydantic validity
# ---------------------------------------------------------------------------


def test_scan_stub_back_compat_iron_condor_when_no_features() -> None:
    """In an activating regime with NO feature dict, emit one iron-condor.

    This preserves the v2-pipeline smoke-test contract from the original
    stub: ``test_sleeve_emits_at_least_one_valid_candidate[MR]``.
    """
    result = SCANNER.scan(_state(universe=("SPY",), features={}))
    assert len(result.candidates) == 1
    assert result.candidates[0].strategy_type == "iron_condor"
    assert result.candidates[0].target_dte == 14
    assert result.candidates[0].underlying == "SPY"


def test_scan_stub_back_compat_does_not_fire_outside_activating_band() -> None:
    """Stub fallback only fires when the regime would have activated us."""
    # Bull/normal/expanding/positive — regime is NOT in MR's activation set.
    state = _state(
        trend="bull",
        vol="normal",
        breadth="expanding",
        gex="positive",
        universe=("SPY",),
        features={},
    )
    result = SCANNER.scan(state)
    assert result.candidates == ()


def test_emitted_candidates_pass_pydantic_schema() -> None:
    """Every emitted candidate must round-trip Pydantic + decimal regex."""
    decimal_pat = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
    prob_pat = re.compile(r"^0\.[0-9]{2,4}$")
    feats = {
        "SPY": {"rsi_14": 18.0, "bb_pct_b": 0.0, "bb_width_pct": 0.06, "vwap_z": -2.5},
        "QQQ": {"rsi_14": 82.0, "bb_pct_b": 1.0, "bb_width_pct": 0.06, "vwap_z": 2.5},
        "IWM": {"rsi_14": 50.0, "bb_pct_b": 0.5, "bb_width_pct": 0.02, "vwap_z": 0.0},
    }
    result = SCANNER.scan(_state(features=feats))
    assert len(result.candidates) == 3
    for cand in result.candidates:
        assert isinstance(cand, Candidate)
        assert cand.sleeve_id == "MR"
        assert decimal_pat.match(cand.expected_ev_per_dollar)
        assert prob_pat.match(cand.p_win_base)
        assert decimal_pat.match(cand.ensemble_score)
        # to_wire produces a v2-clean payload
        wire = cand.to_wire()
        assert "trade_id" not in wire
        assert wire["sleeve_id"] == "MR"


# ---------------------------------------------------------------------------
# 9. MRFinding dataclass behaviour
# ---------------------------------------------------------------------------


def test_mrfinding_is_frozen() -> None:
    import dataclasses

    finding = MRFinding(kind="oversold", rank_seed=1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        finding.kind = "overbought"


def test_mrfinding_default_flags_are_false() -> None:
    finding = MRFinding(kind="oversold", rank_seed=1)
    assert finding.bb_confirms is False
    assert finding.vwap_confirms is False


# ---------------------------------------------------------------------------
# 10. Bands-match smoke for risk_on_low_vol target band
# ---------------------------------------------------------------------------


def test_bands_match_finds_lock12_band_in_applicable_set() -> None:
    """Direct ``bands_match`` check against the Lock 12 boost band."""
    target = RegimeBands(trend="neutral", vol_level="low", breadth="neutral", gex="positive")
    assert any(bands_match(b, target) for b in SCANNER.applicable_regimes)
