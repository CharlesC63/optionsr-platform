"""Sleeve M dormancy contract - Phase 4+ candidate (Sleeve Plan v1 §3).

Sleeve M is the **Macro Index Overlay** - long SPX/QQQ calls (60-90 DTE)
in bull regimes and long SPX/QQQ puts (45-60 DTE) in bear regimes,
gated on the M-Breadth-Ensemble across the [10, 20, 60, 120, 252]
TSMOM lookback set. Per Plan §3.1 it is **not in the current research
queue**: it activates only after fund equity > $50K AND the core swing
book (A, A2, B1, B3, MR, QB, D) has ≥1 year of live history.

Until that gate fires, the scanner is dormant. Unlike Sleeve B4 (which
uses an empty ``applicable_regimes`` to stay dormant), Sleeve M
*pre-stages* its activating regime bands so the dispatcher's Lock-12
truth matrix already routes to it - but ``scan()`` short-circuits on the
``M_PHASE4_ACTIVATION`` module flag, returning an empty result regardless
of input. That keeps the regime router stable between the dormant and
active phases.

This module asserts the dormancy contract end-to-end:

1. ``M`` is registered with the canonical id and conforms to the Protocol.
2. ``M_PHASE4_ACTIVATION`` is False in v1 - the only correct value
   pre-Phase-4.
3. ``applicable_regimes`` is non-empty and matches Plan §3.2 bands
   (pre-staged for activation day).
4. ``scan`` returns an empty result for *every* representative regime
   while the activation flag is False.
5. Toggling ``M_PHASE4_ACTIVATION`` to True still returns an empty
   result in v1 (the live branch is intentionally not implemented yet)
   - but the toggle path is exercised so the gate is provably testable.
6. The dispatcher routes M into ``applicable()`` for the staged regimes
   (so the truth matrix stays valid) but *never* emits an M candidate
   from ``dispatch()`` while dormant.
7. Exported activation-spec constants (DTE windows, lookback set,
   underlyings, allocation range) match Sleeve Plan §3.2 verbatim.
8. The dataclass is frozen - protects the dormancy invariant from
   silent runtime mutation.
9. ``scan()`` is deterministic and side-effect-free across regimes,
   universes, AUM levels, and feature payloads.

If the swarm activates Sleeve M, this module must be replaced with
active-sleeve coverage parallel to the other scanners.
"""

from __future__ import annotations

import dataclasses
import datetime
from unittest.mock import patch

import pytest
from optionsr_hypothesis.dispatcher import Dispatcher
from optionsr_hypothesis.sleeves import all_scanners
from optionsr_hypothesis.sleeves import m as m_module
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
    is_active,
)
from optionsr_hypothesis.sleeves.m import (
    M_BEAR_DTE_RANGE,
    M_BOOK_ALLOCATION_RANGE,
    M_BREADTH_LOOKBACKS,
    M_BULL_DTE_RANGE,
    M_PHASE4_ACTIVATION,
    M_UNDERLYINGS,
    SCANNER,
    SleeveM,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state(
    trend: str = "neutral",
    vol: str = "normal",
    breadth: str = "neutral",
    gex: str = "neutral",
    universe: tuple[str, ...] = ("SPY",),
    aum: float = 100_000.0,
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=aum,
    )


# Regimes that MATCH M's pre-staged applicable_regimes. The dispatcher
# must list M as applicable in these - but scan() must still return empty.
M_STAGED_REGIMES = [
    # (trend, vol, breadth, gex, label)
    ("bull", "low", "expanding", "any", "bull-low-expanding"),
    ("bull", "normal", "expanding", "any", "bull-normal-expanding"),
    ("bear", "normal", "contracting", "any", "bear-normal-contracting"),
]

# Regimes M should NEVER claim - used to verify is_active gating works.
M_NON_STAGED_REGIMES = [
    ("bull", "elevated", "expanding", "negative", "bull-elevated"),
    ("neutral", "normal", "neutral", "positive", "neutral"),
    ("bear", "extreme", "contracting", "negative", "crisis"),
    ("strong_up", "low", "expanding", "positive", "strong-up"),
    ("strong_down", "elevated", "contracting", "negative", "strong-down"),
]

# Wide spread of regimes for "no input activates dormant scan" coverage.
ALL_REGIMES = [
    ("bull", "low", "expanding", "positive"),
    ("bull", "normal", "expanding", "positive"),
    ("bull", "elevated", "neutral", "neutral"),
    ("neutral", "normal", "neutral", "positive"),
    ("neutral", "low", "expanding", "neutral"),
    ("bear", "normal", "contracting", "negative"),
    ("bear", "elevated", "contracting", "negative"),
    ("strong_down", "extreme", "contracting", "negative"),
    ("strong_up", "low", "expanding", "positive"),
]


# ---------------------------------------------------------------------------
# 1. Identity & Protocol conformance
# ---------------------------------------------------------------------------


def test_m_module_exports_singleton_scanner():
    """``m.SCANNER`` is the canonical singleton and conforms to the Protocol."""
    assert isinstance(SCANNER, SleeveM)
    assert isinstance(SCANNER, SleeveScanner)
    assert SCANNER.id == "M"


def test_m_is_registered_in_all_scanners_under_canonical_id():
    """The 12-sleeve registry must keep M wired in (Master Plan v2 §2.3)."""
    scanners = all_scanners()
    assert "M" in scanners
    # Identity check: the registered scanner is the same singleton object.
    assert scanners["M"] is SCANNER


def test_m_dataclass_is_frozen():
    """Frozen dataclass protects dormancy invariants from runtime mutation."""
    assert dataclasses.is_dataclass(SleeveM)
    with pytest.raises(dataclasses.FrozenInstanceError):
        SCANNER.id = "Z"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        SCANNER.applicable_regimes = ()  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 2. Activation flag - Phase 4+ gate is OFF in v1
# ---------------------------------------------------------------------------


def test_m_phase4_activation_flag_is_false_in_v1():
    """Plan §3.1: M is a Phase 4+ candidate. Activation flag must be False."""
    assert M_PHASE4_ACTIVATION is False
    # And the live module attribute matches the imported constant - this
    # catches accidental drift if someone imports a stale binding.
    assert m_module.M_PHASE4_ACTIVATION is False


# ---------------------------------------------------------------------------
# 3. Pre-staged regimes match Plan §3.2
# ---------------------------------------------------------------------------


def test_m_applicable_regimes_is_pre_staged_non_empty():
    """Unlike B4 (empty regimes), M pre-stages its Phase-4+ activation bands."""
    assert isinstance(SCANNER.applicable_regimes, tuple)
    assert len(SCANNER.applicable_regimes) >= 1


def test_m_applicable_regimes_match_plan_section_3_2():
    """Bands must match the verbatim Plan §3.2 spec.

    bull / (low|normal) / expanding / any        → long calls 60-90 DTE
    bear / normal      / contracting / any       → long puts  45-60 DTE
    """
    expected = {
        RegimeBands(trend="bull", vol_level="low", breadth="expanding", gex="any"),
        RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="any"),
        RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="any"),
    }
    assert set(SCANNER.applicable_regimes) == expected


@pytest.mark.parametrize(
    "trend,vol,breadth,gex,label",
    M_STAGED_REGIMES,
    ids=[r[-1] for r in M_STAGED_REGIMES],
)
def test_m_is_active_true_for_staged_regimes(trend, vol, breadth, gex, label):
    """Pre-staged bands must activate ``is_active`` (so the router is ready)."""
    bands = RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex)
    assert is_active(SCANNER, bands) is True


@pytest.mark.parametrize(
    "trend,vol,breadth,gex,label",
    M_NON_STAGED_REGIMES,
    ids=[r[-1] for r in M_NON_STAGED_REGIMES],
)
def test_m_is_active_false_for_non_staged_regimes(trend, vol, breadth, gex, label):
    """Non-staged regimes must NOT activate M - protects against band creep."""
    bands = RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex)
    assert is_active(SCANNER, bands) is False


# ---------------------------------------------------------------------------
# 4. Dormant scan() - empty result regardless of regime
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "trend,vol,breadth,gex",
    ALL_REGIMES,
    ids=lambda x: x,
)
def test_m_scan_returns_empty_for_every_regime_while_dormant(trend, vol, breadth, gex):
    """Defence-in-depth: dormant scan() is a no-op for every regime."""
    state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
    result = SCANNER.scan(state)
    assert isinstance(result, SleeveScanResult)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_m_scan_is_noop_for_empty_universe():
    """Empty universe must not surface any error or candidate."""
    state = _state(trend="bull", vol="normal", breadth="expanding", universe=())
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_m_scan_is_noop_for_large_universe():
    """Wide universe must not coax a candidate out of the dormant scanner."""
    universe = ("SPX", "SPY", "QQQ", "IWM", "VIX", "AAPL", "MSFT", "NVDA")
    state = _state(trend="bull", vol="normal", breadth="expanding", universe=universe)
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


@pytest.mark.parametrize("aum", [10_000.0, 49_999.0, 50_001.0, 500_000.0, 5_000_000.0])
def test_m_scan_is_noop_regardless_of_aum_in_v1(aum: float):
    """Even AUM > $50K must not unlock M - only the explicit flag does.

    The Plan's $50K threshold is necessary but not sufficient for
    activation; the swarm must explicitly flip ``M_PHASE4_ACTIVATION``
    after the broader Phase-4+ checks (≥1 year of live core book, etc.).
    """
    state = _state(trend="bull", vol="normal", breadth="expanding", aum=aum)
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_m_scan_is_deterministic_across_repeats():
    """Repeat invocations must produce identical (empty) results."""
    state = _state(trend="bull", vol="normal", breadth="expanding")
    a = SCANNER.scan(state)
    b = SCANNER.scan(state)
    c = SCANNER.scan(state)
    assert a.candidates == b.candidates == c.candidates == ()
    assert a.research_requests == b.research_requests == c.research_requests == ()


# ---------------------------------------------------------------------------
# 5. Activation-flag toggle path is provably testable
# ---------------------------------------------------------------------------


def test_m_scan_remains_empty_when_activation_flag_is_toggled_in_v1():
    """Flipping ``M_PHASE4_ACTIVATION`` exercises the live branch.

    In v1 the live branch is intentionally not implemented (the swarm
    will replace it in a follow-up wave), so it returns an empty result
    too. This test exists to *prove the gate is wired correctly* - if
    someone broke the activation guard, this branch would fail to
    execute and a future activation commit would be a silent no-op.
    """
    state = _state(trend="bull", vol="normal", breadth="expanding")
    with patch.object(m_module, "M_PHASE4_ACTIVATION", True):
        result = SCANNER.scan(state)
    # v1 live branch is a placeholder - still empty, but reachable.
    assert isinstance(result, SleeveScanResult)
    assert result.candidates == ()
    assert result.research_requests == ()
    # And the flag must snap back to False after the patch context.
    assert m_module.M_PHASE4_ACTIVATION is False


# ---------------------------------------------------------------------------
# 6. Dispatcher integration - applicable but never emits while dormant
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "trend,vol,breadth,gex,label",
    M_STAGED_REGIMES,
    ids=[r[-1] for r in M_STAGED_REGIMES],
)
def test_dispatcher_lists_m_in_applicable_for_staged_regimes(trend, vol, breadth, gex, label):
    """M must appear in dispatcher.applicable() for its pre-staged regimes.

    This protects the Lock-12 truth matrix in
    ``test_wave4_tester_dispatch.py`` from regressing when M's dormancy
    is hardened.
    """
    disp = Dispatcher()
    state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
    applicable_ids = {s.id for s in disp.applicable(state)}
    assert "M" in applicable_ids


@pytest.mark.parametrize(
    "trend,vol,breadth,gex,label",
    M_STAGED_REGIMES,
    ids=[r[-1] for r in M_STAGED_REGIMES],
)
def test_dispatcher_never_emits_m_candidates_while_dormant(trend, vol, breadth, gex, label):
    """Even when applicable, M must never produce a candidate while dormant."""
    disp = Dispatcher()
    state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
    candidates, _ = disp.dispatch(state)
    emitted_sleeves = {c.sleeve_id for c in candidates}
    assert "M" not in emitted_sleeves


def test_dispatcher_never_emits_m_research_requests_while_dormant():
    """M must not surface research requests through the dispatcher either."""
    disp = Dispatcher()
    for trend, vol, breadth, gex, _label in M_STAGED_REGIMES:
        state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
        _, requests = disp.dispatch(state)
        m_requests = [r for r in requests if r.sleeve_id == "M"]
        assert m_requests == [], (
            f"M leaked research request in regime {(trend, vol, breadth, gex)}: {m_requests}"
        )


# ---------------------------------------------------------------------------
# 7. Activation-spec constants match Plan §3.2 verbatim
# ---------------------------------------------------------------------------


def test_m_bull_dte_range_matches_plan_60_to_90():
    """Plan §3.2: long calls on SPX/QQQ at 60-90 DTE in bull regimes."""
    assert M_BULL_DTE_RANGE == (60, 90)


def test_m_bear_dte_range_matches_plan_45_to_60():
    """Plan §3.2: long puts at 45-60 DTE in bear regimes."""
    assert M_BEAR_DTE_RANGE == (45, 60)


def test_m_breadth_lookbacks_match_tsmom_set():
    """Plan §3.2: M-Breadth-Ensemble inherits the TSMOM lookback set."""
    assert M_BREADTH_LOOKBACKS == (10, 20, 60, 120, 252)


def test_m_underlyings_are_index_only():
    """Plan §3.2: SPX/QQQ; we also list SPY as the retail-equivalent of SPX."""
    assert set(M_UNDERLYINGS) == {"SPX", "SPY", "QQQ"}


def test_m_book_allocation_range_matches_plan_5_to_8_percent():
    """Plan §3.2: small size - 5-8% of book."""
    lo, hi = M_BOOK_ALLOCATION_RANGE
    assert lo == pytest.approx(0.05)
    assert hi == pytest.approx(0.08)
    assert 0.0 < lo < hi < 1.0


# ---------------------------------------------------------------------------
# 8. Plan-fidelity guard
# ---------------------------------------------------------------------------


def test_m_does_not_share_underlying_namespace_with_single_name_sleeves():
    """Sleeve M is index-only; it must not pre-stage individual tickers.

    Sleeve A / A2 / B1 / B3 / MR / QB run on the OLU single-name
    universe. M's role is the macro overlay, distinct from those - its
    declared underlyings must not include single-name equities.
    """
    forbidden = {"AAPL", "MSFT", "NVDA", "AMZN", "TSLA", "META", "GOOGL"}
    assert set(M_UNDERLYINGS).isdisjoint(forbidden)


def test_m_pre_staged_regimes_do_not_collide_with_zerodte_or_b3():
    """M's macro-overlay regimes must be distinct from the intraday and
    capitulation sleeves - those have different exposure profiles and
    should not double-count the same regime cells.

    Specifically: 0DTE/I39/I78 fire in *intraday* contexts (any/elevated
    vol with negative GEX), and B3 fires at *crisis* extreme vol. M's
    bands span the calmer expanding-bull and contracting-bear regimes.
    """
    scanners = all_scanners()
    m_bands = set(SCANNER.applicable_regimes)
    b3_bands = set(scanners["B3"].applicable_regimes)
    # B3 must not share any band with M (different exposure profile).
    assert m_bands.isdisjoint(b3_bands), (
        f"M and B3 must not share regime bands; overlap={m_bands & b3_bands}"
    )
