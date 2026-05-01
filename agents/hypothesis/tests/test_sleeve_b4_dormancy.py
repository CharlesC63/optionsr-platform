"""Sleeve B4 dormancy contract.

Per Sleeve Research Plan v1 §2.6, the underspecified B4 placeholder was
elevated to **Sleeve QB — Quick Bearish Mean Reversion**. There is no §B4
specification in the plan; B4 stays in the 12-sleeve registry (Master Plan
v2 §2.3) only as a reserved slot for a distinct future hypothesis.

This module asserts the dormancy contract end-to-end:

1. B4 is registered with the canonical id ``"B4"`` and conforms to the
   :class:`SleeveScanner` Protocol.
2. ``applicable_regimes`` is empty so the dispatcher cannot route to it.
3. ``scan`` is a defence-in-depth no-op: zero candidates and zero
   research requests, regardless of input ``MarketState``.
4. ``is_active`` returns False for *every* representative regime — there
   is no input that activates B4.
5. The dispatcher never lists B4 in ``applicable()`` and never emits B4
   candidates from ``dispatch()``.
6. Module-level invariants: ``SCANNER`` is a singleton instance of
   ``SleeveB4`` and is exported by :func:`all_scanners` under id ``"B4"``.
7. The dataclass is frozen (immutable) — protects the dormancy invariant
   from being silently mutated at runtime.

If a future research wave revives B4 with a distinct thesis, this file
must be replaced with active-sleeve coverage parallel to the other
scanners — see ``b4.py`` module docstring for the revival checklist.
"""

from __future__ import annotations

import dataclasses
import datetime

import pytest
from optionsr_hypothesis.dispatcher import Dispatcher
from optionsr_hypothesis.sleeves import all_scanners
from optionsr_hypothesis.sleeves.b4 import SCANNER, SleeveB4
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
    is_active,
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
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
    )


# Representative regimes spanning the 4-axis activation table from
# Sleeve Research Plan §5.1. If B4 is dormant, none of these may activate it.
ALL_REGIMES = [
    # (trend, vol, breadth, gex)
    ("bull", "low", "expanding", "positive"),
    ("bull", "normal", "expanding", "positive"),
    ("bull", "elevated", "neutral", "neutral"),
    ("neutral", "normal", "neutral", "positive"),
    ("neutral", "low", "expanding", "neutral"),
    ("bear", "normal", "contracting", "negative"),
    ("bear", "elevated", "contracting", "negative"),
    ("strong_down", "elevated", "contracting", "negative"),
    ("strong_down", "extreme", "contracting", "negative"),
    ("strong_up", "low", "expanding", "positive"),
    # Bearish-fade-looking regimes — the original B4 thesis. These are
    # exactly the regimes QB is allowed to claim. B4 must NOT activate.
    ("bear", "normal", "neutral", "any"),
    ("bear", "elevated", "neutral", "any"),
]


# ---------------------------------------------------------------------------
# Identity & Protocol conformance
# ---------------------------------------------------------------------------


def test_b4_module_exports_singleton_scanner():
    """``b4.SCANNER`` is the canonical singleton and conforms to the Protocol."""
    assert isinstance(SCANNER, SleeveB4)
    assert isinstance(SCANNER, SleeveScanner)
    assert SCANNER.id == "B4"


def test_b4_is_registered_in_all_scanners_under_canonical_id():
    """The 12-sleeve registry must keep B4 wired in (Master Plan v2 §2.3)."""
    scanners = all_scanners()
    assert "B4" in scanners
    # Identity check: the registered scanner is the same singleton object.
    assert scanners["B4"] is SCANNER


def test_b4_dataclass_is_frozen():
    """Frozen dataclass protects dormancy invariants from runtime mutation."""
    assert dataclasses.is_dataclass(SleeveB4)
    # Cannot mutate id or applicable_regimes after construction.
    with pytest.raises(dataclasses.FrozenInstanceError):
        SCANNER.id = "QB"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        SCANNER.applicable_regimes = (  # type: ignore[misc]
            RegimeBands(trend="bear", vol_level="normal", breadth="neutral", gex="any"),
        )


# ---------------------------------------------------------------------------
# Dormancy contract — empty regimes + no-op scan
# ---------------------------------------------------------------------------


def test_b4_applicable_regimes_is_empty_tuple():
    """Per Plan §2.6: B4 elevated to QB; no regime activates B4."""
    assert SCANNER.applicable_regimes == ()
    assert isinstance(SCANNER.applicable_regimes, tuple)


@pytest.mark.parametrize(
    "trend,vol,breadth,gex",
    ALL_REGIMES,
    ids=lambda x: x,
)
def test_b4_is_active_returns_false_for_every_regime(trend, vol, breadth, gex):
    """``is_active`` must be False for every representative regime."""
    bands = RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex)
    assert is_active(SCANNER, bands) is False


@pytest.mark.parametrize(
    "trend,vol,breadth,gex",
    ALL_REGIMES,
    ids=lambda x: x,
)
def test_b4_scan_returns_empty_result_for_every_regime(trend, vol, breadth, gex):
    """Defence-in-depth: even if directly invoked, scan must be a no-op."""
    state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
    result = SCANNER.scan(state)
    assert isinstance(result, SleeveScanResult)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_b4_scan_is_noop_for_empty_universe():
    """Empty universe must not surface any error or candidate."""
    state = _state(universe=())
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_b4_scan_is_noop_for_large_universe():
    """Wide universe must not coax a candidate out of the dormant scanner."""
    universe = ("SPY", "QQQ", "IWM", "VIX", "SPX", "AAPL", "MSFT", "TSLA")
    state = _state(universe=universe)
    result = SCANNER.scan(state)
    assert result.candidates == ()
    assert result.research_requests == ()


def test_b4_scan_is_deterministic():
    """Repeat invocations must produce identical (empty) results."""
    state = _state(trend="bear", vol="elevated", breadth="contracting", gex="negative")
    a = SCANNER.scan(state)
    b = SCANNER.scan(state)
    assert a.candidates == b.candidates == ()
    assert a.research_requests == b.research_requests == ()


# ---------------------------------------------------------------------------
# Dispatcher integration — B4 never appears in the active fan-out
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "trend,vol,breadth,gex",
    ALL_REGIMES,
    ids=lambda x: x,
)
def test_dispatcher_never_lists_b4_in_applicable(trend, vol, breadth, gex):
    """``Dispatcher.applicable()`` must skip B4 because its bands are empty."""
    disp = Dispatcher()
    state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
    applicable_ids = {s.id for s in disp.applicable(state)}
    assert "B4" not in applicable_ids


@pytest.mark.parametrize(
    "trend,vol,breadth,gex",
    ALL_REGIMES,
    ids=lambda x: x,
)
def test_dispatcher_never_emits_b4_candidates(trend, vol, breadth, gex):
    """Full dispatch must never produce a candidate carrying ``sleeve_id='B4'``."""
    disp = Dispatcher()
    state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
    candidates, _ = disp.dispatch(state)
    emitted_sleeves = {c.sleeve_id for c in candidates}
    assert "B4" not in emitted_sleeves


def test_dispatcher_never_emits_b4_research_requests():
    """B4 must not surface research requests through the dispatcher either."""
    disp = Dispatcher()
    for trend, vol, breadth, gex in ALL_REGIMES:
        state = _state(trend=trend, vol=vol, breadth=breadth, gex=gex)
        _, requests = disp.dispatch(state)
        b4_requests = [r for r in requests if r.sleeve_id == "B4"]
        assert b4_requests == [], (
            f"B4 leaked research request in regime {(trend, vol, breadth, gex)}: {b4_requests}"
        )


# ---------------------------------------------------------------------------
# Plan-fidelity guard
# ---------------------------------------------------------------------------


def test_b4_does_not_shadow_qb_active_regimes():
    """QB owns the bearish-fade alpha (Plan §2.6); B4 must not duplicate any
    of QB's bands. If B4 is ever revived it must declare a *distinct* band
    set — this guard prevents accidental shadowing during a future revival.
    """
    scanners = all_scanners()
    qb_bands = set(scanners["QB"].applicable_regimes)
    b4_bands = set(SCANNER.applicable_regimes)
    assert b4_bands.isdisjoint(qb_bands)
    # And — for the dormancy phase — B4's band set is empty.
    assert b4_bands == set()
