"""Unit tests for Sleeve 0DTE — :mod:`optionsr_hypothesis.sleeves.zerodte`.

Coverage map (per Sleeve Research Plan v1 §2.5 + Wave-4 fix F-J-01):

1. Scanner identity + Protocol shape (id == "0DTE", canonical name).
2. Lock-12 crisis halt (CRITICAL) — dispatcher MUST emit zero
   candidates under the canonical crisis tuple. Re-asserted at the
   ``applicable_regimes`` level and at the dispatcher level.
3. Sub-mode selection — Dir-long-call / Dir-long-put / PC-iron-fly /
   PC-iron-condor — across the four regime branches.
4. Tight-wing geometry — iron fly = 4 legs at ATM±2; iron condor =
   4 legs at ATM±1 inner / ATM±3 outer.
5. SPX-only universe contract (§2.5.5).
6. 0 DTE target on every emitted candidate.
7. Determinism — identical state ⇒ identical trade_id.
8. Multi-lookback ensemble exposes [15, 30, 60, 120] minutes (§2.5.3).
9. Schema-clean candidate fields (decimal-string regex).
10. Active under each non-crisis canonical regime that the truth
    matrix says it should fire.
"""

from __future__ import annotations

import dataclasses
import datetime
import re

import pytest
from optionsr_hypothesis.candidates import Candidate, LegHint
from optionsr_hypothesis.dispatcher import Dispatcher
from optionsr_hypothesis.sleeves import all_scanners
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanResult,
    is_active,
)
from optionsr_hypothesis.sleeves.zerodte import (
    ENSEMBLE_LOOKBACKS_MIN,
    PC_VIX_CEILING,
    SCANNER,
    TARGET_DTE,
    UNDERLYING,
    SleeveZeroDTE,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _state(
    *,
    trend: str = "neutral",
    vol: str = "normal",
    breadth: str = "neutral",
    gex: str = "neutral",
    universe: tuple[str, ...] = ("SPX",),
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
    )


# Canonical regime tuples from the Wave-4 dispatcher truth matrix.
_RISK_ON_LOW_VOL = RegimeBands(trend="bull", vol_level="low", breadth="expanding", gex="positive")
_RISK_ON_HIGH_VOL = RegimeBands(
    trend="bull", vol_level="elevated", breadth="expanding", gex="negative"
)
_RISK_OFF = RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="negative")
_CRISIS = RegimeBands(trend="bear", vol_level="extreme", breadth="contracting", gex="negative")


# ---------------------------------------------------------------------------
# 1. Identity / Protocol shape
# ---------------------------------------------------------------------------


def test_scanner_id_is_canonical_zerodte():
    """F-J-01 fixed the id from ZERODTE/ZeroDTE to ``0DTE``."""
    assert SCANNER.id == "0DTE"


def test_scanner_registered_under_canonical_id():
    """``all_scanners()`` must register the SPX 0DTE scanner under ``0DTE``."""
    assert all_scanners()["0DTE"] is SCANNER


def test_scanner_constants_are_spec_aligned():
    """Module constants encode §2.5 contract values."""
    assert UNDERLYING == "SPX"
    assert TARGET_DTE == 0
    assert ENSEMBLE_LOOKBACKS_MIN == (15, 30, 60, 120)
    assert PC_VIX_CEILING == 18.0


# ---------------------------------------------------------------------------
# 2. Lock-12 crisis halt — CRITICAL property
# ---------------------------------------------------------------------------


def test_crisis_regime_yields_empty_applicable_list():
    """Lock-12 0DTE halt — ``is_active`` must be False under crisis bands.

    This is the structural enforcement: ``applicable_regimes`` does
    NOT include ``vol_level="extreme"`` for any band.
    """
    assert is_active(SCANNER, _CRISIS) is False


def test_crisis_regime_yields_empty_dispatcher_candidates():
    """End-to-end Lock-12 contract — Dispatcher emits zero 0DTE candidates."""
    disp = Dispatcher(scanners={"0DTE": SCANNER})
    state = MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("SPX",),
        regime=_CRISIS,
        aum=100_000.0,
    )
    candidates, _ = disp.dispatch(state)
    assert candidates == []
    # And the dispatcher's applicable() helper agrees.
    assert disp.applicable(state) == []


def test_no_applicable_band_uses_extreme_vol():
    """No 0DTE band may include ``vol_level="extreme"`` — Lock-12 invariant."""
    for band in SCANNER.applicable_regimes:
        assert band.vol_level != "extreme", (
            f"0DTE band {band} would activate under crisis — "
            "violates Lock-12. Remove or restrict the band."
        )


# ---------------------------------------------------------------------------
# 3. Sub-mode selection — four regime branches
# ---------------------------------------------------------------------------


def test_negative_gex_neutral_trend_picks_dir_long_call():
    """Negative GEX + neutral/bull trend → 0DTE-Dir long call (default direction)."""
    state = _state(trend="bull", vol="normal", breadth="expanding", gex="negative")
    result = SCANNER.scan(state)
    assert result.candidates[0].strategy_type == "long_call"


def test_negative_gex_bear_trend_picks_dir_long_put():
    """Negative GEX + bear trend → 0DTE-Dir long put."""
    state = _state(trend="bear", vol="normal", breadth="contracting", gex="negative")
    result = SCANNER.scan(state)
    assert result.candidates[0].strategy_type == "long_put"


def test_positive_gex_low_vol_picks_iron_fly():
    """Positive GEX + low vol → 0DTE-PC iron fly (tight 20pt wings)."""
    state = _state(trend="neutral", vol="low", breadth="neutral", gex="positive")
    result = SCANNER.scan(state)
    assert result.candidates[0].strategy_type == "iron_butterfly"


def test_positive_gex_normal_vol_picks_iron_condor():
    """Positive GEX + normal vol → 0DTE-PC iron condor (slightly wider)."""
    state = _state(trend="neutral", vol="normal", breadth="neutral", gex="positive")
    result = SCANNER.scan(state)
    assert result.candidates[0].strategy_type == "iron_condor"


# ---------------------------------------------------------------------------
# 4. Tight-wing geometry
# ---------------------------------------------------------------------------


def test_iron_fly_legs_are_tight_atm_pm2():
    """Iron fly = 4 legs at ATM short / ATM±2 long (≈ 20pt SPX wings)."""
    state = _state(trend="neutral", vol="low", breadth="neutral", gex="positive")
    legs = SCANNER.scan(state).candidates[0].signal_legs_hint
    assert legs is not None
    assert len(legs) == 4
    expected = [
        LegHint(right="P", action="sell", strike_hint="ATM"),
        LegHint(right="P", action="buy", strike_hint="ATM-2"),
        LegHint(right="C", action="sell", strike_hint="ATM"),
        LegHint(right="C", action="buy", strike_hint="ATM+2"),
    ]
    assert list(legs) == expected


def test_iron_condor_legs_are_inner_atm_pm1_outer_pm3():
    """Iron condor = 4 legs at ATM±1 short / ATM±3 long (≈ 30pt SPX)."""
    state = _state(trend="neutral", vol="normal", breadth="neutral", gex="positive")
    legs = SCANNER.scan(state).candidates[0].signal_legs_hint
    assert legs is not None
    assert len(legs) == 4
    expected = [
        LegHint(right="P", action="sell", strike_hint="ATM-1"),
        LegHint(right="P", action="buy", strike_hint="ATM-3"),
        LegHint(right="C", action="sell", strike_hint="ATM+1"),
        LegHint(right="C", action="buy", strike_hint="ATM+3"),
    ]
    assert list(legs) == expected


def test_dir_long_call_is_single_atm_call():
    state = _state(trend="bull", vol="normal", breadth="expanding", gex="negative")
    legs = SCANNER.scan(state).candidates[0].signal_legs_hint
    assert legs == [LegHint(right="C", action="buy", strike_hint="ATM", ratio=1)]


def test_dir_long_put_is_single_atm_put():
    state = _state(trend="bear", vol="normal", breadth="contracting", gex="negative")
    legs = SCANNER.scan(state).candidates[0].signal_legs_hint
    assert legs == [LegHint(right="P", action="buy", strike_hint="ATM", ratio=1)]


# ---------------------------------------------------------------------------
# 5. SPX-only universe contract
# ---------------------------------------------------------------------------


def test_underlying_is_always_spx_regardless_of_universe():
    """0DTE is hard-coded to SPX (§2.5.5) — universe is ignored."""
    state = _state(
        trend="neutral",
        vol="normal",
        breadth="neutral",
        gex="positive",
        universe=("AAPL", "MSFT"),  # equity universe — must be ignored
    )
    cand = SCANNER.scan(state).candidates[0]
    assert cand.underlying == "SPX"


def test_empty_universe_still_emits_spx_candidate():
    """Even with an empty universe, 0DTE must emit its SPX candidate."""
    state = _state(
        trend="neutral",
        vol="normal",
        breadth="neutral",
        gex="positive",
        universe=(),
    )
    result = SCANNER.scan(state)
    assert len(result.candidates) == 1
    assert result.candidates[0].underlying == "SPX"


# ---------------------------------------------------------------------------
# 6. 0 DTE target on every candidate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("trend", "vol", "breadth", "gex"),
    [
        ("bull", "normal", "expanding", "negative"),  # Dir long call
        ("bear", "normal", "contracting", "negative"),  # Dir long put
        ("neutral", "low", "neutral", "positive"),  # PC iron fly
        ("neutral", "normal", "neutral", "positive"),  # PC iron condor
    ],
)
def test_target_dte_is_always_zero(trend, vol, breadth, gex):
    state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
    cand = SCANNER.scan(state).candidates[0]
    assert cand.target_dte == 0


# ---------------------------------------------------------------------------
# 7. Determinism
# ---------------------------------------------------------------------------


def test_scan_is_deterministic_across_invocations():
    state = _state(trend="neutral", vol="low", breadth="neutral", gex="positive")
    a = SCANNER.scan(state)
    b = SCANNER.scan(state)
    assert [c.trade_id for c in a.candidates] == [c.trade_id for c in b.candidates]


def test_different_submodes_produce_different_strategy_types():
    """Different regime branches must produce structurally different candidates.

    Note: ``trade_id`` is keyed off (sleeve_id, underlying, rank, target_dte)
    by the stub factory and is therefore stable across sub-modes by
    design (replay primary key). The differentiating fields are
    ``strategy_type`` and ``signal_legs_hint``.
    """
    fly = SCANNER.scan(_state(trend="neutral", vol="low", gex="positive"))
    condor = SCANNER.scan(_state(trend="neutral", vol="normal", gex="positive"))
    assert fly.candidates[0].strategy_type != condor.candidates[0].strategy_type
    assert fly.candidates[0].signal_legs_hint != condor.candidates[0].signal_legs_hint


# ---------------------------------------------------------------------------
# 8. Multi-lookback ensemble surface
# ---------------------------------------------------------------------------


def test_ensemble_lookbacks_match_research_plan():
    """§"Default Lookback Sets by Signal Family" — 0DTE = [15, 30, 60, 120] min."""
    assert SCANNER.ensemble_lookbacks_min == (15, 30, 60, 120)


def test_pc_vix_ceiling_is_18():
    """§2.5.10 — PC sub-mode launch hypothesis caps VIX at 18."""
    assert SCANNER.pc_vix_ceiling == 18.0


# ---------------------------------------------------------------------------
# 9. Schema-clean candidate fields
# ---------------------------------------------------------------------------


_DECIMAL_RE = re.compile(r"^-?[0-9]+\.[0-9]{2,4}$")
_PROB_RE = re.compile(r"^0\.[0-9]{2,4}$")


def test_emitted_candidate_passes_schema_regex():
    state = _state(trend="neutral", vol="low", breadth="neutral", gex="positive")
    cand = SCANNER.scan(state).candidates[0]
    assert isinstance(cand, Candidate)
    assert _DECIMAL_RE.match(cand.expected_ev_per_dollar)
    assert _PROB_RE.match(cand.p_win_base)
    assert _DECIMAL_RE.match(cand.ensemble_score)
    assert cand.delta_per_contract is not None
    assert _DECIMAL_RE.match(cand.delta_per_contract)
    assert cand.vega_per_contract is not None
    assert _DECIMAL_RE.match(cand.vega_per_contract)
    assert cand.bid_ask_spread_pct is not None


def test_emitted_candidate_carries_v2_greeks():
    """Wave-3 F-F-03 v2 fields must be populated for Risk."""
    state = _state(trend="bull", vol="elevated", breadth="expanding", gex="negative")
    cand = SCANNER.scan(state).candidates[0]
    assert cand.delta_per_contract is not None
    assert cand.vega_per_contract is not None
    assert cand.debit_per_contract is not None
    assert cand.contract_multiplier == 100  # SPX std multiplier


# ---------------------------------------------------------------------------
# 10. Activation across canonical regimes
# ---------------------------------------------------------------------------


def test_active_under_risk_on_high_vol_regime():
    """Truth matrix: 0DTE applicable in risk_on_high_vol (negative GEX)."""
    assert is_active(SCANNER, _RISK_ON_HIGH_VOL) is True


def test_active_under_risk_off_regime():
    """Truth matrix: 0DTE applicable in risk_off (negative GEX, normal vol)."""
    assert is_active(SCANNER, _RISK_OFF) is True


def test_inactive_under_risk_on_low_vol_regime():
    """Truth matrix: 0DTE NOT applicable in risk_on_low_vol (bull/expanding ≠ neutral)."""
    assert is_active(SCANNER, _RISK_ON_LOW_VOL) is False


def test_inactive_under_crisis_regime():
    """The marquee Lock-12 invariant — re-asserted as a top-level test."""
    assert is_active(SCANNER, _CRISIS) is False


def test_scan_returns_sleevescan_result_not_none():
    """Smoke test — every regime path returns a valid SleeveScanResult."""
    state = _state(trend="bull", vol="normal", breadth="expanding", gex="negative")
    result = SCANNER.scan(state)
    assert isinstance(result, SleeveScanResult)
    assert len(result.candidates) == 1
    assert result.research_requests == ()


def test_scanner_class_is_frozen_dataclass():
    """Sleeve scanners must be hashable / frozen so the dispatcher can
    treat them as singleton values.
    """
    s = SleeveZeroDTE()
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.id = "MUTATED"  # type: ignore[misc]
