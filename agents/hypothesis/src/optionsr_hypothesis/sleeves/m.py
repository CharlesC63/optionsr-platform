"""Sleeve M - Macro Index Overlay (Phase 4+ candidate, currently DORMANT).

Per Sleeve Research Plan v1 §3.1, Sleeve M is **not in the current
research queue**. It is a Phase-4+ candidate: it activates only when
the fund matures past $50K in equity AND the core swing book
(A, A2, B1, B3, MR, QB, D) is validated and live for ≥1 year.

Until that gate fires, the scanner is dormant.

Twin dormancy pattern (B4 vs M)
-------------------------------

The 12-sleeve registry has *two* intentionally-dormant sleeves with
deliberately different patterns:

* **B4** - *retired/reserved*. Plan §2.6 elevated B4's thesis into
  Sleeve QB; B4 has no defined band set. Empty
  ``applicable_regimes = ()`` keeps it permanently inactive.
* **M** - *fully-specified Phase-4+ candidate*. Plan §3.2 hardcodes the
  60-90 DTE / 45-60 DTE bands and the M-Breadth-Ensemble lookback set.
  Pre-staging the regime tuples lets the Lock-12 dispatcher truth-matrix
  (``tests/test_wave4_tester_dispatch.py``) treat M as a first-class
  citizen on day 1 of activation, with no schema/matrix migration.
  Dormancy is enforced *inside* :meth:`SleeveM.scan` via the explicit
  :data:`M_PHASE4_ACTIVATION` module flag.

Activation checklist
--------------------

When the swarm is ready to activate Sleeve M (post-Phase-4+ gate):

1. Confirm fund equity > $50K AND core swing book ≥1 year live.
2. Replace the placeholder live branch in :meth:`SleeveM.scan` with the
   real M-Breadth-Ensemble scanner.
3. Flip :data:`M_PHASE4_ACTIVATION` to ``True``.
4. Replace ``tests/test_sleeve_m_dormancy.py`` with active-sleeve
   coverage parallel to ``tests/test_sleeve_a.py`` /
   ``tests/test_sleeve_b1.py``.
5. Add Sleeve M's row to the activating-regime map in
   ``tests/test_sleeve_stubs.py::SLEEVE_ACTIVATING_REGIME`` and remove
   M from any ``DORMANT_SLEEVES`` set.

The pre-staged bands and ``M_*`` spec constants are designed so that
steps 4-5 do not require schema, matrix, or dispatcher changes.

Cross-references
----------------

* ``optionsr_logs/reviews/2026-05-01_sleeve_m_fine_tune.md`` -
  this module's ship memo.
* ``optionsr_logs/reviews/2026-05-01_wave4_auditor_quant_j.md`` §192 -
  audit notes on B4 + M dormant pattern.
* ``optionsr_logs/reviews/2026-05-01_wave4_tester_quant_j.md`` §242 -
  B4/M dormant test gating.
"""

from __future__ import annotations

from dataclasses import dataclass

from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)

# ---------------------------------------------------------------------------
# Phase-4+ activation gate - MUST stay False until the swarm activates M.
# ---------------------------------------------------------------------------

#: Master Phase-4+ activation flag. Set to ``True`` only after the
#: activation checklist in the module docstring is satisfied. Every
#: :meth:`SleeveM.scan` call checks this; toggling it (e.g. via
#: ``unittest.mock.patch.object``) immediately unmasks the live branch.
M_PHASE4_ACTIVATION: bool = False


# ---------------------------------------------------------------------------
# Pre-staged Phase-4+ activation spec (Plan §3.2 verbatim).
# ---------------------------------------------------------------------------

#: Long-call DTE window in bull regimes (Plan §3.2: "long calls on
#: SPX/QQQ at 60-90 DTE in bull regimes").
M_BULL_DTE_RANGE: tuple[int, int] = (60, 90)

#: Long-put DTE window in bear regimes (Plan §3.2: "long puts at
#: 45-60 DTE in bear regimes").
M_BEAR_DTE_RANGE: tuple[int, int] = (45, 60)

#: M-Breadth-Ensemble lookback set (Plan §3.2: "inherits the TSMOM
#: lookback set").
M_BREADTH_LOOKBACKS: tuple[int, ...] = (10, 20, 60, 120, 252)

#: Index-only universe (Plan §3.2). SPY is the retail-equivalent of SPX
#: where SPX market data isn't wired yet.
M_UNDERLYINGS: tuple[str, ...] = ("SPX", "SPY", "QQQ")

#: Book allocation range (Plan §3.2: "small size - 5-8% of book").
M_BOOK_ALLOCATION_RANGE: tuple[float, float] = (0.05, 0.08)


@dataclass(frozen=True)
class SleeveM:
    """Macro index overlay scanner - DORMANT until Phase 4+ activates."""

    id: str = "M"
    # Pre-staged regime bands per Plan §3.2. GEX is left as ``"any"``
    # because the M-Breadth-Ensemble is breadth-driven; GEX is consumed
    # at strike-selection time post-activation, not at the activation
    # gate. These bands match the Lock-12 dispatcher truth matrix in
    # ``test_wave4_tester_dispatch.py`` so dispatcher tests continue to
    # pass unchanged the day M flips active.
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="bull", vol_level="low", breadth="expanding", gex="any"),
        RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="any"),
        RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="any"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        # Phase-4+ activation gate. Re-read the module attribute every
        # call so test patches (and future production toggles) take
        # effect immediately without an import-time cache.
        from optionsr_hypothesis.sleeves import m as _m_module

        if not _m_module.M_PHASE4_ACTIVATION:
            return SleeveScanResult()

        # --- Phase-4+ live branch (placeholder). ----------------------
        # Provably reachable via ``patch.object(m_module,
        # "M_PHASE4_ACTIVATION", True)`` - see
        # ``tests/test_sleeve_m_dormancy.py::
        # test_m_scan_remains_empty_when_activation_flag_is_toggled_in_v1``.
        # The real M-Breadth-Ensemble scanner lands in a follow-up wave.
        _ = state  # static-analysis touch so ``state`` is "used" here.
        return SleeveScanResult()


SCANNER: SleeveScanner = SleeveM()


__all__ = [
    "M_BEAR_DTE_RANGE",
    "M_BOOK_ALLOCATION_RANGE",
    "M_BREADTH_LOOKBACKS",
    "M_BULL_DTE_RANGE",
    "M_PHASE4_ACTIVATION",
    "M_UNDERLYINGS",
    "SCANNER",
    "SleeveM",
]
