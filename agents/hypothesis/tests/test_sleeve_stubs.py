"""Coverage tests for the 12 sleeve scanner stubs.

Each sleeve must:

1. Be registered by ``hypothesis.sleeves.all_scanners`` under its canonical id.
2. Declare a non-empty ``applicable_regimes`` tuple (except the dormant
   sleeves B4 + which intentionally use an empty list to stay paused).
3. Return a :class:`SleeveScanResult` whose candidates carry a matching
   ``sleeve_id`` and pass Pydantic validation.
4. Be deterministic — repeat invocations must return identical
   ``trade_id`` per (sleeve_id, underlying, rank).
"""

from __future__ import annotations

import datetime

import pytest
from optionsr_hypothesis.candidates import Candidate
from optionsr_hypothesis.sleeves import all_scanners
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)

UTC = datetime.UTC

CANONICAL_IDS = (
    "A",
    "A2",
    "B1",
    "B3",
    "B4",
    "MR",
    "0DTE",
    "I39",
    "I78",
    "D",
    "QB",
    "M",
)


def _state(
    trend: str,
    vol: str,
    breadth: str = "neutral",
    gex: str = "neutral",
    features: dict[str, dict[str, float | bool]] | None = None,
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("SPY",),
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
        features=features or {},
    )


# Sleeve D graduated from a stub to a real feature-driven scanner per
# sleeve plan §2.7. Supply a fully-active feature dict (chop, IV-rich,
# contango, no binary events) so the shared coverage tests still see ≥1
# candidate. Keep this in sync with sleeves/d.py thresholds.
_D_ACTIVE_FEATURES: dict[str, dict[str, float | bool]] = {
    "SPY": {
        "adx_14": 14.0,
        "vrp_ensemble_pctile": 65.0,
        "ivp_ensemble": 55.0,
        "vx1": 16.0,
        "vx2": 17.5,
        "rv_ensemble_20": 0.10,
        "rv_ensemble_60": 0.14,
        "pairwise_correlation": 0.30,
        "skew_25d_pctile": 60.0,
        "breadth_above_50ema_pct": 55.0,
        "n_live_trades": 260,
    },
}


# Sleeve A2 graduated from a stub to a real feature-driven scanner; supply a
# fully-active feature dict so the shared coverage tests still see ≥1
# candidate. Keep this in sync with sleeves/a2.py defaults.
_A2_ACTIVE_FEATURES: dict[str, dict[str, float | bool]] = {
    "SPY": {
        "ema_stack_descending": True,
        "earnings_in_window": False,
        "weekly_stack": False,
        "bounce_to_falling_ema": True,
        "iv_pctile_30d": 0.55,
        "iv_30d": 0.22,
        "b3_bear_pctile": 0.97,
        "tsmom_10": -1.5,
        "tsmom_20": -1.4,
        "tsmom_60": -1.0,
        "tsmom_120": -0.7,
        "tsmom_252": -0.5,
        "p_win_base": 0.60,
        "ev_per_dollar_raw": 0.18,
        "kelly_fraction_raw": 0.18,
        "underlying_delta_30d": -0.30,
        "uw_filters_passed": True,
        "n_live_trades": 80,
    },
}


# Per-sleeve activating regimes (taken from each scanner's docstring + bands).
# The dormant sleeves (B4, M) are excluded — they're tested separately.
SLEEVE_ACTIVATING_REGIME = {
    "A": _state(trend="bull", vol="normal", breadth="expanding", gex="any"),
    "A2": _state(
        trend="bear",
        vol="normal",
        breadth="contracting",
        gex="any",
        features=_A2_ACTIVE_FEATURES,
    ),
    "B1": _state(trend="bull", vol="normal", breadth="expanding", gex="positive"),
    "B3": _state(trend="any", vol="elevated", breadth="contracting", gex="negative"),
    "MR": _state(trend="neutral", vol="normal", breadth="neutral", gex="positive"),
    "0DTE": _state(trend="any", vol="normal", breadth="any", gex="negative"),
    "I39": _state(trend="any", vol="normal", breadth="any", gex="negative"),
    "I78": _state(trend="any", vol="normal", breadth="expanding", gex="any"),
    "D": _state(
        trend="neutral",
        vol="normal",
        breadth="neutral",
        gex="positive",
        features=_D_ACTIVE_FEATURES,
    ),
    "QB": _state(trend="bear", vol="normal", breadth="contracting", gex="any"),
}


# ---------------------------------------------------------------------------
# Registry shape
# ---------------------------------------------------------------------------


def test_all_scanners_registers_exactly_12_sleeves():
    scanners = all_scanners()
    assert set(scanners.keys()) == set(CANONICAL_IDS)
    assert len(scanners) == 12


def test_each_scanner_conforms_to_protocol():
    for sid, scanner in all_scanners().items():
        assert isinstance(scanner, SleeveScanner), f"{sid} fails Protocol check"
        assert scanner.id == sid
        assert isinstance(scanner.applicable_regimes, tuple)


# ---------------------------------------------------------------------------
# Per-sleeve scan validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sleeve_id", list(SLEEVE_ACTIVATING_REGIME.keys()))
def test_sleeve_emits_at_least_one_valid_candidate(sleeve_id):
    """In its activating regime, each non-dormant sleeve emits ≥1 valid Candidate."""
    scanner = all_scanners()[sleeve_id]
    state = SLEEVE_ACTIVATING_REGIME[sleeve_id]
    result = scanner.scan(state)
    assert isinstance(result, SleeveScanResult)
    assert len(result.candidates) >= 1, f"{sleeve_id} returned no candidates"
    valid_underlyings = {"SPY", "SPX", "QQQ", "IWM", "VIX"}
    for cand in result.candidates:
        assert isinstance(cand, Candidate)
        assert cand.sleeve_id == sleeve_id, (
            f"{sleeve_id} emitted foreign candidate sleeve_id={cand.sleeve_id}"
        )
        # Most stubs use universe[0] = SPY; ZERODTE is SPX-only by spec.
        assert cand.underlying in valid_underlyings
        assert cand.rank >= 1


@pytest.mark.parametrize("sleeve_id", list(SLEEVE_ACTIVATING_REGIME.keys()))
def test_sleeve_scan_is_deterministic(sleeve_id):
    """Two invocations under identical state must produce identical trade_ids."""
    scanner = all_scanners()[sleeve_id]
    state = SLEEVE_ACTIVATING_REGIME[sleeve_id]
    a = scanner.scan(state)
    b = scanner.scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]


@pytest.mark.parametrize("sleeve_id", list(SLEEVE_ACTIVATING_REGIME.keys()))
def test_sleeve_emitted_candidate_is_pydantic_valid(sleeve_id):
    """All numeric fields must be decimal strings matching the schema regex."""
    import re

    decimal_pat = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
    prob_pat = re.compile(r"^0\.[0-9]{2,4}$")

    scanner = all_scanners()[sleeve_id]
    result = scanner.scan(SLEEVE_ACTIVATING_REGIME[sleeve_id])
    for cand in result.candidates:
        assert decimal_pat.match(cand.expected_ev_per_dollar)
        assert prob_pat.match(cand.p_win_base)
        assert decimal_pat.match(cand.ensemble_score)
        if cand.delta_per_contract:
            assert decimal_pat.match(cand.delta_per_contract)


# ---------------------------------------------------------------------------
# Dormant sleeves
# ---------------------------------------------------------------------------


def test_b4_is_dormant_and_emits_nothing():
    scanner = all_scanners()["B4"]
    # B4 has empty applicable_regimes — never matches anyway.
    assert scanner.applicable_regimes == ()
    result = scanner.scan(_state(trend="bear", vol="normal", breadth="contracting"))
    assert result.candidates == ()
    assert result.research_requests == ()


def test_m_is_dormant_returns_no_candidates():
    """Sleeve M is Phase 4+ — declared regimes but produces zero candidates."""
    scanner = all_scanners()["M"]
    # M may declare regimes but is research-only.
    state = _state(trend="bull", vol="normal", breadth="expanding")
    result = scanner.scan(state)
    assert result.candidates == ()


# ---------------------------------------------------------------------------
# Regime semantics — applicable_regimes are non-empty for active sleeves
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sleeve_id", [s for s in CANONICAL_IDS if s not in {"B4"}])
def test_active_sleeve_has_at_least_one_regime_band(sleeve_id):
    scanner = all_scanners()[sleeve_id]
    assert len(scanner.applicable_regimes) >= 1


def test_b4_applicable_regimes_is_empty():
    """B4 elevated to QB — must stay dormant per the Sleeve Plan."""
    scanner = all_scanners()["B4"]
    assert scanner.applicable_regimes == ()


# ---------------------------------------------------------------------------
# Universe handling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sleeve_id", ["A", "A2", "MR", "I39", "I78"])
def test_sleeve_respects_universe_first_symbol_only(sleeve_id):
    """Stub sleeves that consume universe[:1] return empty when universe is empty.

    ZERODTE is excluded — it is hardcoded to SPX. QB and D may use other
    fixed underlyings per the Sleeve Plan; we only assert this property
    for the fully universe-driven sleeves.
    """
    scanner = all_scanners()[sleeve_id]
    state = SLEEVE_ACTIVATING_REGIME[sleeve_id]
    empty = MarketState(
        as_of=state.as_of,
        universe=(),
        regime=state.regime,
        aum=state.aum,
    )
    result = scanner.scan(empty)
    assert result.candidates == ()


def test_sleeve_a_emits_debit_spread_strategy():
    scanner = all_scanners()["A"]
    result = scanner.scan(SLEEVE_ACTIVATING_REGIME["A"])
    assert result.candidates[0].strategy_type == "debit_spread"


def test_sleeve_b3_targets_negative_gex_panic():
    scanner = all_scanners()["B3"]
    panic = _state(trend="any", vol="extreme", breadth="contracting", gex="negative")
    result = scanner.scan(panic)
    assert len(result.candidates) >= 1
    assert result.candidates[0].sleeve_id == "B3"
