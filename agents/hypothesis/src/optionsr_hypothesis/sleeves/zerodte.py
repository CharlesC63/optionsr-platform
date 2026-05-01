"""Sleeve 0DTE — SPX Zero-Day Expiry.

Sleeve Research Plan §2.5. SPX-only on the same-day expiration.

Two sub-modes per the research plan:

- **0DTE-Dir (Directional)** — long ATM calls (or puts on a bearish
  setup) on negative-GEX days where dealers are short gamma and
  amplifying intraday moves. Multi-lookback momentum ensemble across
  [15, 30, 60, 120] minute lookbacks; entry at the close of the third
  5-minute bar (≈09:54 ET) when the ensemble crosses into the top/bottom
  10th percentile.
- **0DTE-PC (Premium Collection)** — short iron fly (20-point wings) or
  iron condor (slightly wider wings, two-step move expected) on
  GEX-positive, VIX < 18 sessions. The 4-lookback intraday VRP ensemble
  must be positive at every horizon (15/30/60/120 min realized vol).
  Hard veto on VIX term-structure inversion intraday — handled by Risk.

**Lock-12 0DTE crisis halt (Wave-4 F-J-01).** Under the canonical
``crisis`` regime (``vol_level="extreme"`` AND ``gex="negative"`` AND
``breadth="contracting"``), the 0DTE sleeve MUST emit zero candidates.
This is enforced two ways:

1. **Dispatcher gate (primary).** ``applicable_regimes`` deliberately
   omits ``vol_level="extreme"``. The dispatcher's ``is_active`` will
   return False on crisis, and ``scan()`` is never called.
2. **Allocation override (secondary).** Quant-I (Regime Agent) emits
   ``allocation_overrides = {"0DTE": 0.0, ...}`` on every crisis
   classification. The Hypothesis agent's ``apply_regime_context``
   pauses the sleeve in the dispatcher registry.

A scanner-level self-guard is intentionally **NOT** added: the
applicable-regime contract is the source of truth, and the
``test_wave4_tester_dispatch.py`` documentation test asserts the
direct-call path still emits a candidate to detect drift between the
helper and the dispatcher. If a future change adds a self-guard, both
the documentation test and the memo for this sleeve must be updated.

Compounding profile (§2.5.9):
- Target Sharpe at maturity 1.5+, capacity ceiling tight (< $500K /
  session block-trade visibility), expected drawdown 20-35%.
- Sizing tier path: Eighth-Kelly → Quarter-Kelly @ 100 trades →
  Half-Kelly @ 250 trades.

Wing geometry (§2.5.4):
- Iron fly: short ATM put + ATM call, long wings ATM±2 strikes (≈ 20pt
  on SPX).
- Iron condor: short OTM put + OTM call (ATM±1), long wings ATM±3 (≈
  30pt on SPX, slightly more vol expected).
- Long call/put: pure ATM, 0 DTE.

The scanner returns at most one candidate per scan tick (Risk routes the
sub-mode to the appropriate sizing tier).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from optionsr_hypothesis.candidates import LegHint, StrategyType
from optionsr_hypothesis.sleeves._stub_factory import build_stub_candidate
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)

# ---------------------------------------------------------------------------
# Constants — keep tight wings; SPX-only universe.
# ---------------------------------------------------------------------------

#: Universe gating — 0DTE is SPX-only per §2.5.5.
UNDERLYING: Final[str] = "SPX"

#: Default DTE — same-day expiry by definition.
TARGET_DTE: Final[int] = 0

#: Multi-lookback ensemble lookbacks in minutes (§2.5.3 + §"Default
#: Lookback Sets by Signal Family"). Stored on the scanner so tests can
#: assert the contract.
ENSEMBLE_LOOKBACKS_MIN: Final[tuple[int, ...]] = (15, 30, 60, 120)

#: VIX threshold above which 0DTE-PC must NOT activate (§2.5.10 launch
#: hypothesis). Used by the regime-band declaration: PC bands require
#: ``vol_level="low"`` or ``vol_level="normal"``, never elevated/extreme.
PC_VIX_CEILING: Final[float] = 18.0

#: Live-trade count carried in the candidate payload — used by Risk to
#: select the sizing tier. Quarter-Kelly fires at 100 live trades
#: (§2.5.9); the stub assumes paper-trading-only (0 trades) so Risk
#: routes to Eighth-Kelly. Real scanner reads this from the live
#: trade_history table.
N_LIVE_TRADES: Final[int] = 0


# Leg shapes — constructed once per module import for determinism.

# 0DTE-Dir long call (negative GEX, bullish momentum ensemble).
_LEGS_DIR_LONG_CALL: Final[tuple[LegHint, ...]] = (
    LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),
)

# 0DTE-Dir long put (negative GEX, bearish momentum ensemble).
_LEGS_DIR_LONG_PUT: Final[tuple[LegHint, ...]] = (
    LegHint(right="P", action="buy", strike_hint="ATM", ratio=1),
)

# 0DTE-PC iron fly — tight 20pt wings centered ATM (§2.5.4).
_LEGS_PC_IRON_FLY: Final[tuple[LegHint, ...]] = (
    LegHint(right="P", action="sell", strike_hint="ATM", ratio=1),
    LegHint(right="P", action="buy", strike_hint="ATM-2", ratio=1),
    LegHint(right="C", action="sell", strike_hint="ATM", ratio=1),
    LegHint(right="C", action="buy", strike_hint="ATM+2", ratio=1),
)

# 0DTE-PC iron condor — slightly wider wings (≈ 30pt on SPX) for
# sessions where slightly more vol is expected (§2.5.4 alt).
_LEGS_PC_IRON_CONDOR: Final[tuple[LegHint, ...]] = (
    LegHint(right="P", action="sell", strike_hint="ATM-1", ratio=1),
    LegHint(right="P", action="buy", strike_hint="ATM-3", ratio=1),
    LegHint(right="C", action="sell", strike_hint="ATM+1", ratio=1),
    LegHint(right="C", action="buy", strike_hint="ATM+3", ratio=1),
)


# ---------------------------------------------------------------------------
# Sub-mode selector
# ---------------------------------------------------------------------------


SubMode = Literal[
    "dir_long_call",
    "dir_long_put",
    "pc_iron_fly",
    "pc_iron_condor",
]


def _select_submode(state: MarketState) -> SubMode:
    """Pick the structurally-appropriate sub-mode for *state*'s regime.

    Mapping:

    - ``gex == "negative"`` → 0DTE-Dir.
      - Bearish trend hint → long put.
      - Otherwise default to long call (ensemble-direction is resolved
        by the real scanner; the stub picks bull-side for determinism).
    - ``gex == "positive"`` → 0DTE-PC.
      - ``vol_level == "low"`` → iron fly (tight 20pt wings).
      - ``vol_level == "normal"`` → iron condor (≈30pt wings, slightly
        wider for the larger expected daily range).
    - Anything else (``gex == "neutral"`` or vol levels not in the
      declared band set) is unreachable via the dispatcher because it
      would not match any ``applicable_regimes`` tuple. We still pick a
      safe default (iron fly) so a direct ``scan()`` call from tests
      doesn't blow up — the documentation test in
      ``test_wave4_tester_dispatch.py`` exercises this path.
    """
    if state.regime.gex == "negative":
        if state.regime.trend in ("bear", "strong_down"):
            return "dir_long_put"
        return "dir_long_call"
    if state.regime.gex == "positive":
        if state.regime.vol_level == "low":
            return "pc_iron_fly"
        return "pc_iron_condor"
    # Defensive default — only reachable from a direct scan() call, not
    # via the dispatcher. Picks the most conservative leg shape.
    return "pc_iron_fly"


def _legs_for_submode(submode: SubMode) -> tuple[LegHint, ...]:
    if submode == "dir_long_call":
        return _LEGS_DIR_LONG_CALL
    if submode == "dir_long_put":
        return _LEGS_DIR_LONG_PUT
    if submode == "pc_iron_fly":
        return _LEGS_PC_IRON_FLY
    return _LEGS_PC_IRON_CONDOR


def _strategy_for_submode(submode: SubMode) -> StrategyType:
    if submode == "dir_long_call":
        return "long_call"
    if submode == "dir_long_put":
        return "long_put"
    if submode == "pc_iron_fly":
        return "iron_butterfly"
    return "iron_condor"


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SleeveZeroDTE:
    """0DTE SPX scanner.

    The ``applicable_regimes`` set is intentionally narrow:

    - **0DTE-Dir** activates on ``gex="negative"`` with vol in
      ``{"low", "normal", "elevated"}``. ``vol_level="extreme"`` is
      omitted to satisfy Lock-12 (crisis halt) — the crisis regime
      tuple is ``(trend="bear", vol_level="extreme", breadth="contracting", gex="negative")``
      which would otherwise match the negative-GEX 0DTE-Dir bands.
    - **0DTE-PC** activates on ``gex="positive"`` with vol in
      ``{"low", "normal"}`` and a ``neutral`` trend / breadth. The VIX
      < 18 ceiling from §2.5.10 is encoded structurally by excluding
      ``vol_level="elevated"`` and ``vol_level="extreme"`` from the PC
      bands.

    Result: under the canonical crisis tuple, ``is_active`` returns
    False, the dispatcher does not call ``scan``, and zero 0DTE
    candidates are emitted — the Lock-12 invariant.
    """

    id: str = "0DTE"
    applicable_regimes: tuple[RegimeBands, ...] = (
        # 0DTE-Dir bands — negative GEX, NOT crisis (no extreme vol).
        RegimeBands(trend="any", vol_level="low", breadth="any", gex="negative"),
        RegimeBands(trend="any", vol_level="normal", breadth="any", gex="negative"),
        RegimeBands(trend="any", vol_level="elevated", breadth="any", gex="negative"),
        # 0DTE-PC bands — positive GEX, low/normal vol only (VIX < 18
        # surrogate). Trend and breadth must be neutral so we don't
        # short premium into a strong trend.
        RegimeBands(trend="neutral", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="positive"),
    )

    #: Multi-lookback ensemble lookbacks (§2.5.3). Stored on the
    #: instance so unit tests + Signal Research can assert the contract.
    ensemble_lookbacks_min: tuple[int, ...] = ENSEMBLE_LOOKBACKS_MIN

    #: VIX ceiling for the PC sub-mode. The dispatcher does the gating
    #: structurally; this constant documents the threshold.
    pc_vix_ceiling: float = PC_VIX_CEILING

    def scan(self, state: MarketState) -> SleeveScanResult:
        submode = _select_submode(state)
        legs = _legs_for_submode(submode)
        strategy = _strategy_for_submode(submode)

        # Always SPX - the sleeve is hard-coded to the index per §2.5.5
        # (sample period 2022-2025, SPX only). We do NOT consult
        # ``state.universe`` because that is a global universe used by
        # equity sleeves; 0DTE never trades single-name underlyings.
        candidate = build_stub_candidate(
            sleeve_id=self.id,
            underlying=UNDERLYING,
            rank=1,
            strategy_type=strategy,
            target_dte=TARGET_DTE,
            legs=legs,
            features=state.features.get(UNDERLYING),
            seed=f"{self.id}|{UNDERLYING}|{submode}",
            n_live_trades=N_LIVE_TRADES,
        )
        return SleeveScanResult(candidates=(candidate,))


SCANNER: SleeveScanner = SleeveZeroDTE()


__all__ = [
    "ENSEMBLE_LOOKBACKS_MIN",
    "N_LIVE_TRADES",
    "PC_VIX_CEILING",
    "SCANNER",
    "TARGET_DTE",
    "UNDERLYING",
    "SleeveZeroDTE",
    "SubMode",
]
