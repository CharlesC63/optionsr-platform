"""Sleeve MR — Mean Reversion (fine-tuned).

Sleeve Research Plan v1 §MR — pure mean-reversion sleeve on liquid index
ETFs (SPY / QQQ / IWM by default).

The scanner watches three classical extreme/compression signals on the
underlying:

* **RSI(14)** — oversold (≤30) flags a *put-credit-spread* candidate;
  overbought (≥70) flags a *call-credit-spread* candidate. Deeper extremes
  (≤20 or ≥80) raise the rank.
* **Bollinger Band (20, 2 sd)** — close at/through the lower band reinforces
  oversold; close at/through the upper band reinforces overbought.
  ``bb_width_pct`` (band width / mid) below 4% flags a compression regime
  that pairs with an *iron-condor* (two-sided premium sale).
* **VWAP deviation z-score** — |z| ≥ 2 paired with same-direction RSI
  raises confidence. A pure VWAP-only divergence (|z| ≥ 2 with RSI in
  [40, 60]) emits a Signal-Research request rather than a candidate, per
  the Sleeve Plan's "research-not-trade" rule for orthogonal evidence.

Regime activation (Sleeve Research Plan §5.1 + Master Plan Lock 12):

* *Two-sided* premium sale (iron condor): trend ``neutral``, vol_level
  ``low`` or ``normal``, breadth ``neutral``, gex ``positive`` — i.e. the
  classic "compressed" tape where mean-reversion edges are richest.
* *One-sided* credit spread: trend ``neutral`` with vol_level ``elevated``
  + breadth ``neutral`` — IV-rich but not a panic. We *deliberately*
  exclude ``vol_level=extreme`` and ``gex=negative`` because that's
  Sleeve B3 territory.
* Per **Lock 12** ``risk_on_low_vol`` adds a +15% allocation boost to
  this sleeve via ``RegimeSettings.risk_on_low_vol_boost_set``; the
  boost is applied by the Regime Agent / Risk Agent, not here. The
  scanner only ensures it stays activatable in those conditions
  (``trend=neutral, vol_level=low, breadth=neutral, gex=positive`` is the
  intersection).

Strategy targeting:

* Iron condor: 14 DTE, ATM ± 5/10 wing structure (legacy stub geometry,
  retained for v2-pipeline compatibility).
* Credit spreads: 21 DTE, 1-wide (e.g. ATM-5/ATM-10 puts). Risk re-strikes.

Determinism: no state, no clocks. Given identical ``MarketState`` the
scanner always emits identical ``trade_id``s through ``build_stub_candidate``.

The real feature pipeline (RSI/BB/VWAP) lives in the signal library
(``libs/optionsr_core/src/optionsr_core/indicators/``). This scanner reads
``state.features[underlying]`` for the precomputed values; if a key is
missing it falls back to deterministic neutral defaults so the v2
pipeline can still validate end-to-end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from optionsr_hypothesis.candidates import Candidate, LegHint, StrategyType
from optionsr_hypothesis.sleeves._stub_factory import build_stub_candidate
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanner,
    SleeveScanResult,
)

# ---------------------------------------------------------------------------
# Feature thresholds — Sleeve Research Plan §MR (locked 2026-05-01).
# Centralised here so back-tests and live can pin to the same constants.
# ---------------------------------------------------------------------------

#: RSI level at/below which we flag oversold (1-sided long-side credit spread).
RSI_OVERSOLD: float = 30.0

#: RSI level at/above which we flag overbought (1-sided short-side credit spread).
RSI_OVERBOUGHT: float = 70.0

#: Deep-extreme RSI thresholds — bump rank to 1 (ahead of moderate extremes).
RSI_DEEP_OVERSOLD: float = 20.0
RSI_DEEP_OVERBOUGHT: float = 80.0

#: Below this, RSI is in "no-mean-reversion-edge" neutral zone.
RSI_NEUTRAL_LOW: float = 40.0
RSI_NEUTRAL_HIGH: float = 60.0

#: Bollinger %B (close-position-on-band) cutoffs.
#: %B ≤ 0.0 → close at/through lower band; %B ≥ 1.0 → close at/through upper.
BB_LOWER_TOUCH: float = 0.05
BB_UPPER_TOUCH: float = 0.95

#: Compressed-band width (band/mid) — below this we prefer iron condor.
BB_WIDTH_COMPRESSION: float = 0.04

#: |VWAP z-score| ≥ this confirms RSI extreme; on its own (with RSI mid)
#: it triggers a research request rather than a trade.
VWAP_Z_EXTREME: float = 2.0

#: Default liquid-index ETF universe per Sleeve Research Plan §MR.
DEFAULT_UNIVERSE: tuple[str, ...] = ("SPY", "QQQ", "IWM")

# Strategy / leg geometry helpers --------------------------------------------


def _put_credit_spread_legs() -> tuple[LegHint, ...]:
    """Sell ATM-5 put, buy ATM-10 put — 5-wide bull put spread."""
    return (
        LegHint(right="P", action="sell", strike_hint="ATM-5", ratio=1),
        LegHint(right="P", action="buy", strike_hint="ATM-10", ratio=1),
    )


def _call_credit_spread_legs() -> tuple[LegHint, ...]:
    """Sell ATM+5 call, buy ATM+10 call — 5-wide bear call spread."""
    return (
        LegHint(right="C", action="sell", strike_hint="ATM+5", ratio=1),
        LegHint(right="C", action="buy", strike_hint="ATM+10", ratio=1),
    )


def _iron_condor_legs() -> tuple[LegHint, ...]:
    """ATM-5/-10 puts + ATM+5/+10 calls — symmetric 5-wide iron condor."""
    return (
        LegHint(right="P", action="sell", strike_hint="ATM-5", ratio=1),
        LegHint(right="P", action="buy", strike_hint="ATM-10", ratio=1),
        LegHint(right="C", action="sell", strike_hint="ATM+5", ratio=1),
        LegHint(right="C", action="buy", strike_hint="ATM+10", ratio=1),
    )


# ---------------------------------------------------------------------------
# Finding classification — pure function over a feature dict
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MRFinding:
    """Per-underlying mean-reversion finding (pure data)."""

    kind: Literal[
        "oversold",  # RSI low → put credit spread
        "overbought",  # RSI high → call credit spread
        "compressed",  # BB width tight + neutral RSI → iron condor
        "vwap_divergence",  # |z| ≥ 2 but RSI neutral → research-only
        "none",
    ]
    #: 1 = best (deepest extreme); higher = weaker. Used as scanner-local rank.
    rank_seed: int
    #: Convenience flag: True if BB %B confirms the RSI signal direction.
    bb_confirms: bool = False
    #: Convenience flag: True if |VWAP z| ≥ ``VWAP_Z_EXTREME``.
    vwap_confirms: bool = False


def classify(features: dict[str, float]) -> MRFinding:
    """Map a feature dict to an :class:`MRFinding`.

    Deterministic, side-effect-free. ``features`` should at minimum carry
    ``rsi_14``, ``bb_pct_b``, ``bb_width_pct``, ``vwap_z``. Missing keys
    are treated as neutral.
    """
    rsi = float(features.get("rsi_14", 50.0))
    pct_b = float(features.get("bb_pct_b", 0.5))
    width = float(features.get("bb_width_pct", 0.06))
    vwap_z = float(features.get("vwap_z", 0.0))

    bb_low = pct_b <= BB_LOWER_TOUCH
    bb_high = pct_b >= BB_UPPER_TOUCH
    abs_z = abs(vwap_z)
    z_ok = abs_z >= VWAP_Z_EXTREME

    # Deep-extreme oversold → top-priority put credit spread
    if rsi <= RSI_DEEP_OVERSOLD:
        return MRFinding(
            kind="oversold",
            rank_seed=1,
            bb_confirms=bb_low,
            vwap_confirms=z_ok and vwap_z < 0,
        )
    # Deep-extreme overbought → top-priority call credit spread
    if rsi >= RSI_DEEP_OVERBOUGHT:
        return MRFinding(
            kind="overbought",
            rank_seed=1,
            bb_confirms=bb_high,
            vwap_confirms=z_ok and vwap_z > 0,
        )
    # Moderate oversold
    if rsi <= RSI_OVERSOLD:
        return MRFinding(
            kind="oversold",
            rank_seed=2,
            bb_confirms=bb_low,
            vwap_confirms=z_ok and vwap_z < 0,
        )
    # Moderate overbought
    if rsi >= RSI_OVERBOUGHT:
        return MRFinding(
            kind="overbought",
            rank_seed=2,
            bb_confirms=bb_high,
            vwap_confirms=z_ok and vwap_z > 0,
        )
    # Neutral RSI: compressed BB → 2-sided iron condor
    if RSI_NEUTRAL_LOW <= rsi <= RSI_NEUTRAL_HIGH and width <= BB_WIDTH_COMPRESSION:
        return MRFinding(kind="compressed", rank_seed=3, vwap_confirms=z_ok)
    # Neutral RSI but VWAP-only divergence → research request, no trade
    if RSI_NEUTRAL_LOW <= rsi <= RSI_NEUTRAL_HIGH and z_ok:
        return MRFinding(kind="vwap_divergence", rank_seed=99, vwap_confirms=True)
    return MRFinding(kind="none", rank_seed=99)


# ---------------------------------------------------------------------------
# Strategy selection
# ---------------------------------------------------------------------------


def _strategy_for_finding(
    finding: MRFinding,
) -> tuple[StrategyType, tuple[LegHint, ...], int]:
    """Return ``(strategy_type, legs, target_dte)`` for a tradable finding.

    Raises ``ValueError`` for non-tradable findings (caller must filter).
    """
    if finding.kind == "oversold":
        return "credit_spread", _put_credit_spread_legs(), 21
    if finding.kind == "overbought":
        return "credit_spread", _call_credit_spread_legs(), 21
    if finding.kind == "compressed":
        return "iron_condor", _iron_condor_legs(), 14
    raise ValueError(f"finding {finding.kind!r} is not tradable")


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SleeveMR(SleeveScanner):
    """Mean-reversion scanner.

    Implements :class:`SleeveScanner`. Liquid-index-ETF only. Emits 0-N
    candidates (one per qualifying underlying) and 0-N research requests
    for VWAP-only divergences.
    """

    id: str = "MR"
    #: Liquid-index-ETF whitelist. Symbols outside this set are skipped
    #: even if present in ``MarketState.universe``.
    universe_whitelist: frozenset[str] = field(default_factory=lambda: frozenset(DEFAULT_UNIVERSE))
    applicable_regimes: tuple[RegimeBands, ...] = (
        # Compressed two-sided iron condor — Lock 12 risk_on_low_vol boost set
        RegimeBands(trend="neutral", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="positive"),
        # IV-rich one-sided credit spreads (NOT extreme — that's B3's domain)
        RegimeBands(trend="neutral", vol_level="elevated", breadth="neutral", gex="positive"),
        RegimeBands(trend="neutral", vol_level="elevated", breadth="neutral", gex="neutral"),
    )

    # Scanner-local cap (defence-in-depth on top of dispatcher's per-sleeve cap).
    max_candidates_per_scan: int = 5

    def scan(self, state: MarketState) -> SleeveScanResult:
        candidates: list[Candidate] = []
        requests: list[SleeveResearchRequest] = []

        # Filter universe to the whitelist while preserving order.
        symbols = tuple(s for s in state.universe if s in self.universe_whitelist)
        if not symbols:
            return SleeveScanResult()

        # Score every symbol up front so we can rank globally by
        # extreme-strength. Track whether ANY symbol provided real
        # features so we can fall back to a stub iron-condor when the
        # caller is the v2-pipeline smoke path (no feature store yet).
        scored: list[tuple[str, MRFinding, dict[str, float]]] = []
        any_features_provided = False
        for symbol in symbols:
            feats = dict(state.features.get(symbol) or {})
            if feats:
                any_features_provided = True
            finding = classify(feats)
            if finding.kind == "none":
                continue
            scored.append((symbol, finding, feats))

        # Stub-back-compat: when the caller did NOT supply any per-symbol
        # feature dict (the v2-pipeline smoke path) and we're in the
        # compressed-tape activating band, emit a single iron condor on
        # the first whitelisted symbol so Risk gets a deterministic shape
        # to validate. Real signal-library wiring (Wave-5) replaces this
        # branch by always providing rsi/bb/vwap features.
        if (
            not any_features_provided
            and not scored
            and state.regime.trend == "neutral"
            and state.regime.gex in {"positive", "neutral"}
            and state.regime.vol_level in {"low", "normal", "elevated"}
        ):
            scored.append((symbols[0], MRFinding(kind="compressed", rank_seed=3), {}))

        # Lower rank_seed = stronger signal. Stable secondary by symbol order.
        scored.sort(key=lambda x: (x[1].rank_seed, symbols.index(x[0]) if x[0] in symbols else 0))

        # Allocate sequential 1-based ranks from rank-seed-sorted list.
        next_rank = 1
        for symbol, finding, feats in scored:
            if finding.kind == "vwap_divergence":
                # Research-only: don't generate a candidate.
                requests.append(
                    SleeveResearchRequest(
                        sleeve_id=self.id,
                        underlying=symbol,
                        scanner_finding_type="vwap_divergence",
                        summary=(
                            f"{symbol}: |VWAP z|={abs(feats.get('vwap_z', 0.0)):.2f} "
                            f"with RSI in neutral band "
                            f"({RSI_NEUTRAL_LOW:.0f}-{RSI_NEUTRAL_HIGH:.0f}); "
                            "study reversal lookbacks before flagging tradable."
                        ),
                        evidence={
                            "rsi_14": feats.get("rsi_14"),
                            "vwap_z": feats.get("vwap_z"),
                            "bb_pct_b": feats.get("bb_pct_b"),
                            "bb_width_pct": feats.get("bb_width_pct"),
                        },
                        priority="normal",
                        suggested_lookbacks=(5, 10, 20, 60),
                    )
                )
                continue

            if len(candidates) >= self.max_candidates_per_scan:
                continue

            try:
                strategy_type, legs, target_dte = _strategy_for_finding(finding)
            except ValueError:
                continue

            # NB: we pass ``features=None`` so the stub factory uses its
            # own deterministic ev/p_win/score fill keyed by (sleeve, sym,
            # rank). The MR feature dict (rsi/bb/vwap) is for *classification*
            # only; it does not carry the candidate-shape keys the factory
            # needs (ev_per_dollar, p_win_base, …). Real signal-library
            # integration replaces both layers in one go (Wave-5).
            candidates.append(
                build_stub_candidate(
                    sleeve_id=self.id,
                    underlying=symbol,
                    rank=next_rank,
                    strategy_type=strategy_type,
                    target_dte=target_dte,
                    legs=legs,
                    features=None,
                    n_live_trades=110,
                )
            )
            next_rank += 1

        return SleeveScanResult(
            candidates=tuple(candidates),
            research_requests=tuple(requests),
        )


SCANNER: SleeveScanner = SleeveMR()


__all__ = [
    "BB_LOWER_TOUCH",
    "BB_UPPER_TOUCH",
    "BB_WIDTH_COMPRESSION",
    "DEFAULT_UNIVERSE",
    "RSI_DEEP_OVERBOUGHT",
    "RSI_DEEP_OVERSOLD",
    "RSI_NEUTRAL_HIGH",
    "RSI_NEUTRAL_LOW",
    "RSI_OVERBOUGHT",
    "RSI_OVERSOLD",
    "SCANNER",
    "VWAP_Z_EXTREME",
    "MRFinding",
    "SleeveMR",
    "classify",
]
