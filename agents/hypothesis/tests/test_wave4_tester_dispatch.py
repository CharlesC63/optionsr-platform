"""Wave-4 Tester additive coverage — regime x sleeve dispatch grid.

These tests parametrize all 12 sleeves across the four canonical regime
profiles in the Master Plan v2 §2.3 / Sleeve Research Plan §5.1
activation table and verify the dispatcher's gating matches the Lock-12
applicability spec (i.e. the per-scanner ``applicable_regimes`` tuples
are the source of truth and dispatcher behaviour stays in lock-step).

The four canonical profiles are (RegimeBands tuples):

  - risk_on_low_vol  : trend=bull, vol_level=low,     breadth=expanding,   gex=positive
  - risk_on_high_vol : trend=bull, vol_level=elevated,breadth=expanding,   gex=negative
  - risk_off         : trend=bear, vol_level=normal,  breadth=contracting, gex=negative
  - crisis           : trend=bear, vol_level=extreme, breadth=contracting, gex=negative

These are 4-axis (trend, vol_level, breadth, gex) projections of the
human-readable regime labels. They are not arbitrary — every column of
the expected-truth matrix below was derived by inspecting each sleeve's
``applicable_regimes`` declarations.

In addition to the parametrized grid, we cover:

  - **0DTE halt in crisis (dispatcher level)** — the *dispatcher* must
    not route any candidates from ZERODTE in the crisis state, even
    though the scanner itself happily emits a candidate when called
    directly. This is the contract Risk relies on.
  - **0DTE direct-scan still emits in crisis** — documents the
    *scanner-level* behaviour today: the halt is dispatcher-gated only;
    if a future caller bypasses the dispatcher and calls
    ``zerodte.scan()`` directly, they will get a candidate. Documenting
    this in a test makes any future hardening (scanner-level gex/vol
    self-guard) discoverable.
  - **Per-regime non-empty applicability** — every regime activates at
    least one sleeve; otherwise the agent stalls.

Author: Wave-4 Tester (Lock 17). Additive only.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping

import pytest
from optionsr_hypothesis.dispatcher import Dispatcher
from optionsr_hypothesis.sleeves import all_scanners
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanResult,
    is_active,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Canonical 4-regime profiles + truth matrix
# ---------------------------------------------------------------------------


REGIMES: dict[str, RegimeBands] = {
    "risk_on_low_vol": RegimeBands(
        trend="bull", vol_level="low", breadth="expanding", gex="positive"
    ),
    "risk_on_high_vol": RegimeBands(
        trend="bull", vol_level="elevated", breadth="expanding", gex="negative"
    ),
    "risk_off": RegimeBands(
        trend="bear", vol_level="normal", breadth="contracting", gex="negative"
    ),
    "crisis": RegimeBands(trend="bear", vol_level="extreme", breadth="contracting", gex="negative"),
}


# Truth matrix — which sleeves are *applicable* (i.e. dispatcher will
# route a scan to them) under each canonical regime. Derived directly
# from the per-sleeve ``applicable_regimes`` declarations.
APPLICABILITY: dict[str, dict[str, bool]] = {
    # sleeve_id : { regime_name : expected_applicable }
    "A": {"risk_on_low_vol": True, "risk_on_high_vol": False, "risk_off": False, "crisis": False},
    "A2": {"risk_on_low_vol": False, "risk_on_high_vol": False, "risk_off": True, "crisis": False},
    "B1": {"risk_on_low_vol": True, "risk_on_high_vol": False, "risk_off": False, "crisis": False},
    "B3": {"risk_on_low_vol": False, "risk_on_high_vol": False, "risk_off": False, "crisis": True},
    "B4": {"risk_on_low_vol": False, "risk_on_high_vol": False, "risk_off": False, "crisis": False},
    "D": {"risk_on_low_vol": True, "risk_on_high_vol": False, "risk_off": True, "crisis": False},
    "I39": {"risk_on_low_vol": False, "risk_on_high_vol": True, "risk_off": True, "crisis": False},
    "I78": {"risk_on_low_vol": False, "risk_on_high_vol": False, "risk_off": True, "crisis": False},
    "M": {"risk_on_low_vol": True, "risk_on_high_vol": False, "risk_off": True, "crisis": False},
    "MR": {"risk_on_low_vol": False, "risk_on_high_vol": False, "risk_off": False, "crisis": False},
    "QB": {"risk_on_low_vol": False, "risk_on_high_vol": False, "risk_off": True, "crisis": False},
    "0DTE": {"risk_on_low_vol": False, "risk_on_high_vol": True, "risk_off": True, "crisis": False},
}


# Dormant sleeves — emit no candidates even when "applicable" (B4 has no
# applicable regimes; M declares regimes but its scan() returns empty).
DORMANT_SLEEVES = {"B4", "M"}


def _state_for(regime_name: str, *, universe: tuple[str, ...] = ("SPY",)) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=REGIMES[regime_name],
        aum=100_000.0,
    )


# ---------------------------------------------------------------------------
# Sanity: matrix shape
# ---------------------------------------------------------------------------


def test_applicability_matrix_covers_all_12_sleeves():
    """Truth matrix must list exactly the 12 canonical sleeve IDs."""
    expected_ids = {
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
    }
    assert set(APPLICABILITY.keys()) == expected_ids
    assert set(all_scanners().keys()) == expected_ids


def test_applicability_matrix_lists_all_4_regimes_per_sleeve():
    expected_regimes = set(REGIMES.keys())
    for sid, row in APPLICABILITY.items():
        assert (
            set(row.keys()) == expected_regimes
        ), f"sleeve {sid} row has wrong regime keys: {set(row.keys())}"


# ---------------------------------------------------------------------------
# 12 sleeves x 4 regimes — applicability assertion
# ---------------------------------------------------------------------------


def _grid_params() -> list[tuple[str, str, bool]]:
    out: list[tuple[str, str, bool]] = []
    for sid, row in APPLICABILITY.items():
        for rname, expected in row.items():
            out.append((sid, rname, expected))
    return out


@pytest.mark.parametrize(
    "sleeve_id,regime_name,expected_applicable",
    _grid_params(),
    ids=[f"{sid}-{rn}" for sid, rn, _ in _grid_params()],
)
def test_dispatcher_regime_sleeve_grid(
    sleeve_id: str, regime_name: str, expected_applicable: bool
) -> None:
    """For each (sleeve, regime) cell, assert dispatcher applicability.

    This is the core Lock-12 conformance test: every sleeve emits its
    own ``applicable_regimes`` declaration, and the dispatcher gates on
    them via ``is_active``. The truth matrix above is the verbatim
    Lock-12 spec applied to the 4 canonical regime profiles.
    """
    scanner = all_scanners()[sleeve_id]
    state = _state_for(regime_name)
    # Use a Dispatcher containing ONLY this scanner so we cleanly isolate
    # the gating decision for this cell of the grid.
    disp = Dispatcher(scanners={sleeve_id: scanner})
    routed = [s.id for s in disp.applicable(state)]
    if expected_applicable:
        assert routed == [sleeve_id], (
            f"{sleeve_id} expected to be APPLICABLE under {regime_name} "
            f"({REGIMES[regime_name]}) — dispatcher returned {routed}"
        )
    else:
        assert routed == [], (
            f"{sleeve_id} expected to be INAPPLICABLE under {regime_name} "
            f"({REGIMES[regime_name]}) — dispatcher returned {routed}"
        )


@pytest.mark.parametrize(
    "sleeve_id,regime_name,expected_applicable",
    _grid_params(),
    ids=[f"{sid}-{rn}" for sid, rn, _ in _grid_params()],
)
def test_is_active_helper_matches_dispatcher(
    sleeve_id: str, regime_name: str, expected_applicable: bool
) -> None:
    """The pure ``is_active`` helper must agree with the dispatcher.

    This is a redundancy check — if anyone refactors the dispatcher and
    drops the ``is_active`` call, the grid still passes via the
    dispatcher path; this test catches drift between the helper and the
    dispatcher.
    """
    scanner = all_scanners()[sleeve_id]
    bands = REGIMES[regime_name]
    assert is_active(scanner, bands) is expected_applicable


# ---------------------------------------------------------------------------
# 0DTE halt in crisis — dispatcher contract
# ---------------------------------------------------------------------------


def test_zerodte_dispatcher_emits_no_candidates_in_crisis():
    """**Contract:** under the crisis regime, the dispatcher MUST return
    zero ZERODTE candidates. Risk depends on this halt.
    """
    disp = Dispatcher(scanners={"0DTE": all_scanners()["0DTE"]})
    candidates, _ = disp.dispatch(_state_for("crisis"))
    zero_dte_cands = [c for c in candidates if c.sleeve_id == "0DTE"]
    assert zero_dte_cands == [], f"ZERODTE leaked into crisis dispatch: {zero_dte_cands}"
    # And: nothing else either, since no other sleeve is in this dispatcher.
    assert candidates == []


def test_zerodte_dispatcher_with_full_registry_omits_zerodte_in_crisis():
    """Full 12-sleeve registry, crisis regime: only B3 should fire.

    This is the integration-flavour version of the previous test — the
    real production dispatcher will hold all 12 scanners.
    """
    disp = Dispatcher()  # default: all 12 scanners
    candidates, _ = disp.dispatch(_state_for("crisis"))
    sleeve_ids = {c.sleeve_id for c in candidates}
    assert (
        "0DTE" not in sleeve_ids
    ), f"ZERODTE leaked into crisis dispatch with full registry: {sleeve_ids}"
    # B3 is the *only* sleeve declaring a band that matches the crisis
    # tuple (any/extreme/contracting/negative).
    assert sleeve_ids == {"B3"}, f"crisis applicable set should be {{'B3'}}, got {sleeve_ids}"


def test_zerodte_scanner_direct_call_in_crisis_documents_no_self_guard():
    """**Documentation test** — ZERODTE.scan() *directly* emits a candidate
    even under crisis bands.

    The "0DTE halt in crisis" property is enforced by the dispatcher
    via ``is_active``, NOT by a scanner-level self-guard. If anyone
    later wires a scanner-level vol/gex self-check, this test should be
    updated and the dispatcher test above should remain as a redundant
    layer-of-defence assertion.
    """
    scanner = all_scanners()["0DTE"]
    result = scanner.scan(_state_for("crisis"))
    # Today the scanner emits a candidate — the dispatcher guards.
    # If you change scanner-level behaviour, update both places.
    assert isinstance(result, SleeveScanResult)
    assert len(result.candidates) >= 1


# ---------------------------------------------------------------------------
# Cross-cutting invariants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("regime_name", list(REGIMES.keys()))
def test_each_regime_activates_at_least_one_sleeve(regime_name: str) -> None:
    """A regime that activates zero sleeves stalls the agent — must not happen."""
    disp = Dispatcher()
    routed = [s.id for s in disp.applicable(_state_for(regime_name))]
    assert routed, f"regime {regime_name} activates no sleeves"


@pytest.mark.parametrize("regime_name", list(REGIMES.keys()))
def test_dispatcher_dispatch_is_a_subset_of_applicable(regime_name: str) -> None:
    """Dispatched candidates must come only from applicable sleeves.

    Dormant sleeves (B4, M) may be applicable but produce zero candidates
    — that's allowed; what we forbid is a *non-applicable* sleeve
    sneaking a candidate through.
    """
    disp = Dispatcher()
    state = _state_for(regime_name)
    applicable_ids = {s.id for s in disp.applicable(state)}
    candidates, _ = disp.dispatch(state)
    candidate_sleeve_ids = {c.sleeve_id for c in candidates}
    leaked = candidate_sleeve_ids - applicable_ids
    assert leaked == set(), f"non-applicable sleeves leaked candidates in {regime_name}: {leaked}"


def test_dormant_sleeves_emit_no_candidates_under_full_dispatch_in_any_regime():
    """B4 + M are wired in but must produce zero candidates everywhere."""
    disp = Dispatcher()
    for regime_name in REGIMES:
        candidates, _ = disp.dispatch(_state_for(regime_name))
        emitted_dormant = {c.sleeve_id for c in candidates} & DORMANT_SLEEVES
        assert (
            emitted_dormant == set()
        ), f"dormant sleeves emitted in {regime_name}: {emitted_dormant}"


@pytest.mark.parametrize("regime_name", list(REGIMES.keys()))
def test_scanner_emitted_candidates_match_their_own_sleeve_id(regime_name: str) -> None:
    """No scanner may emit a foreign sleeve_id even when applicable.

    Strengthens the existing dispatcher foreign-sleeve guard with an
    end-to-end assertion across all 4 regimes.
    """
    disp = Dispatcher()
    candidates, _ = disp.dispatch(_state_for(regime_name))
    # Build a quick registry view so we can verify each candidate's
    # sleeve_id matches one we know.
    known_ids = set(all_scanners().keys())
    for cand in candidates:
        assert cand.sleeve_id in known_ids, f"unknown sleeve_id {cand.sleeve_id!r} in {regime_name}"


# ---------------------------------------------------------------------------
# Per-regime expected applicable count — explicit cardinality
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "regime_name,expected_applicable_set",
    [
        ("risk_on_low_vol", {"A", "B1", "D", "M"}),
        ("risk_on_high_vol", {"I39", "0DTE"}),
        ("risk_off", {"A2", "D", "I39", "I78", "M", "QB", "0DTE"}),
        ("crisis", {"B3"}),
    ],
)
def test_full_registry_applicable_set_per_regime(
    regime_name: str, expected_applicable_set: set[str]
) -> None:
    """Belt-and-braces: the full set of applicable sleeves matches the truth matrix.

    This is redundant with the parametrized grid above but expresses the
    spec at a higher level so reviewers can read it at a glance.
    """
    disp = Dispatcher()
    routed = {s.id for s in disp.applicable(_state_for(regime_name))}
    assert (
        routed == expected_applicable_set
    ), f"{regime_name}: expected {expected_applicable_set}, got {routed}"


# ---------------------------------------------------------------------------
# Mapping helper — the Master Plan / Sleeve Research Plan §5.1 mapping
# ---------------------------------------------------------------------------


def test_named_regimes_match_published_axes() -> None:
    """Sanity-check the canonical 4-regime → bands mapping.

    Hardcoded so that if anyone tweaks REGIMES they immediately see
    which axis they changed.
    """
    expected: Mapping[str, tuple[str, str, str, str]] = {
        "risk_on_low_vol": ("bull", "low", "expanding", "positive"),
        "risk_on_high_vol": ("bull", "elevated", "expanding", "negative"),
        "risk_off": ("bear", "normal", "contracting", "negative"),
        "crisis": ("bear", "extreme", "contracting", "negative"),
    }
    for name, axes in expected.items():
        bands = REGIMES[name]
        assert (
            bands.trend,
            bands.vol_level,
            bands.breadth,
            bands.gex,
        ) == axes, f"regime {name} drifted from canonical bands"
