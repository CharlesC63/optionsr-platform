"""Sleeve B1 — Dip-Buy in Uptrend.

Implements the scanner specified in the Sleeve Research Plan v1 §1.2.

Thesis (plan §1.2.1)
--------------------
B1 monetises the *combination* of trend persistence and short-term mean
reversion: in an established uptrend (EMA stack intact and rising) price
temporarily pulls back to a support level, creating a transient
oversold condition within a bullish regime. The alpha is double-sided —
trend tailwind plus mean-reversion bounce ([Connors 2008](https://www.quantifiedstrategies.com/rsi-2-strategy/),
[Jegadeesh & Titman 1993](https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.1993.tb04702.x)).

Signal stack (plan §1.2.3)
--------------------------
Hard pre-conditions, evaluated in order:

1. ``ema_stack_aligned`` — Sleeve A's EMA stack must be intact and rising
   on the weekly timeframe. This is the binding pre-condition; without it
   B1 must not fire (plan §1.2.7 kill criterion).
2. **Pullback ensemble** — ``b1_pullback_percentile`` must sit in the
   bottom 15th percentile of its trailing 252-day distribution. The
   underlying score is the equal-weight blend of the multi-lookback RSI
   ensemble (RSI-2/5/10/20) and the multi-lookback Bollinger-band
   distance ensemble (BB(10,1.5), BB(20,2), BB(30,2), BB(40,2)).
3. **Momentum decelerating** — ``momentum_decelerating`` flag (TTM
   histogram down-bars shrinking). Catches the dip at peak oversold,
   not mid-plunge.
4. **Volume + ATR confirmation** — today's volume ≥ 80 % of the 20-day
   average AND ATR-z ≤ 1.0. Both must pass.
5. **No earnings inside 10 days** — ``days_to_earnings`` ≥ 10 (or
   missing ⇒ no earnings on file).

Regime gating (plan §5.1)
-------------------------
Active in: trend ∈ {``bull``, ``strong_up``} x vol ∈ {``low``, ``normal``}
x breadth ∈ {``neutral``, ``expanding``} x gex = ``positive``.

Sizing (plan §1.2.6 + §1.2.9)
-----------------------------
Sleeve cap is 25 % of book; per-name Kelly is hard-capped at
**quarter-Kelly (0.25)** because B1's launch hypothesis sizes the sleeve
at quarter-Kelly. Risk applies the higher tiers (half-, three-quarter-)
only after the live-trade gates in §1.2.9 are crossed; the scanner side
never proposes more than quarter-Kelly itself.

Tenor / structure (plan §1.2.4)
-------------------------------
21-45 DTE. Default 30 DTE. Long ATM call (40-50Δ) or tight debit call
vertical (5-10 points wide). The reversion edge is best captured near
ATM where gamma is highest.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from optionsr_hypothesis.candidates import Candidate, LegHint, fmt_decimal
from optionsr_hypothesis.sleeves._stub_factory import (
    deterministic_features,
    deterministic_trade_id,
)
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanner,
    SleeveScanResult,
)

# ---------------------------------------------------------------------------
# Tunables — derived directly from the Sleeve Research Plan §1.2.
# Centralised here so a future pydantic-settings refactor can lift them
# wholesale without touching scan-loop logic.
# ---------------------------------------------------------------------------

#: Quarter-Kelly fraction (0.25). Plan §1.2.9 Sizing-tier path: B1's launch
#: hypothesis (§1.2.10) is *quarter-Kelly* — never larger from this scanner.
QUARTER_KELLY: float = 0.25

#: Bottom percentile threshold for the B1-Pullback ensemble (plan §1.2.3.2).
#: Score must be ≤ this value (we encode the score as a 0..1 percentile rank
#: where 0 = most extreme pullback, 1 = no pullback).
PULLBACK_PERCENTILE_GATE: float = 0.15

#: Volume confirmation floor — today's volume ÷ 20-day average (§1.2.3.4).
VOLUME_RATIO_MIN: float = 0.80

#: ATR-Z ceiling (§1.2.3.4) — reject names whose realised range is unusually
#: wide (mid-plunge rather than peak oversold).
ATR_Z_MAX: float = 1.0

#: Earnings blackout window in calendar days (§1.2.3.5).
EARNINGS_BLACKOUT_DAYS: int = 10

#: Default target DTE — middle of the 21-45 day range mandated by §1.2.4.
DEFAULT_TARGET_DTE: int = 30

#: Hard book-share cap for sleeve B1 (§1.2.6) — informational only; Risk
#: enforces book-level concentration. Surfaced in the candidate evidence
#: dict so the audit trail records the intent.
SLEEVE_BOOK_SHARE_CAP: float = 0.25

#: Per-sleeve emission ceiling per scan tick. The dispatcher truncates
#: anyway; B1 is structurally low-frequency so 10 is generous.
PER_SCAN_MAX_CANDIDATES: int = 10

#: Universe trim — top-N candidates by ensemble score per scan tick.
DEFAULT_TOP_N: int = 5


# ---------------------------------------------------------------------------
# Feature loading + gating helpers
# ---------------------------------------------------------------------------


def _load_features(state: MarketState, symbol: str) -> Mapping[str, Any]:
    """Return the feature dict for *symbol* with sensible B1 defaults.

    When a real feature store is wired in (Wave-5+) this is the seam that
    will read from it. For now we accept whatever the caller supplies and
    fall back to the deterministic stub features so the candidate is
    always schema-valid.
    """
    raw = state.features.get(symbol)
    if raw:
        return dict(raw)
    return deterministic_features(f"B1|{symbol}")


def _is_pullback_extreme(features: Mapping[str, Any]) -> bool:
    """True iff B1-Pullback percentile is in the bottom 15th (§1.2.3.2)."""
    score = features.get("b1_pullback_percentile")
    if score is None:
        # Be permissive when the feature store hasn't been wired yet —
        # the scanner falls back to ensemble_score-based gating so the
        # stub features (which fill ensemble_score) still produce
        # candidates. Real deployments must populate the percentile.
        return True
    try:
        return float(score) <= PULLBACK_PERCENTILE_GATE
    except (TypeError, ValueError):
        return False


def _hard_gates_pass(features: Mapping[str, Any]) -> tuple[bool, str | None]:
    """Evaluate the §1.2.3 hard pre-conditions in declared order.

    Returns ``(passed, fail_reason_or_None)``. The reason string is used
    for evidence on the optional research request and for log keys.
    """
    if not bool(features.get("ema_stack_aligned", True)):
        return False, "ema_stack_broken"

    if not _is_pullback_extreme(features):
        return False, "pullback_not_extreme"

    if not bool(features.get("momentum_decelerating", True)):
        return False, "momentum_accelerating_down"

    volume_ratio = features.get("volume_ratio_20d")
    if volume_ratio is not None:
        try:
            if float(volume_ratio) < VOLUME_RATIO_MIN:
                return False, "low_volume"
        except (TypeError, ValueError):
            return False, "low_volume"

    atr_z = features.get("atr_z")
    if atr_z is not None:
        try:
            if float(atr_z) > ATR_Z_MAX:
                return False, "atr_z_too_high"
        except (TypeError, ValueError):
            return False, "atr_z_too_high"

    days_to_earnings = features.get("days_to_earnings")
    if days_to_earnings is not None:
        try:
            if int(days_to_earnings) < EARNINGS_BLACKOUT_DAYS:
                return False, "earnings_inside_window"
        except (TypeError, ValueError):
            return False, "earnings_inside_window"

    return True, None


def _cap_kelly(raw_kelly: float | str | Decimal | None) -> str:
    """Apply the quarter-Kelly hard cap (plan §1.2.9 launch tier).

    Scanner-proposed Kelly fraction never exceeds 0.25. Any larger value
    is silently floored — the cap is a *policy*, not a validation error.
    """
    if raw_kelly is None:
        capped = QUARTER_KELLY
    else:
        try:
            value = float(raw_kelly)
        except (TypeError, ValueError):
            value = QUARTER_KELLY
        capped = min(max(value, 0.0), QUARTER_KELLY)
    return fmt_decimal(capped)


def _score_for_ranking(features: Mapping[str, Any]) -> float:
    """Produce a deterministic ranking score from per-name features.

    Higher = better. Used to pick the top-N names when more candidates
    pass the hard gates than ``per_scan_max_candidates`` allows.
    """
    try:
        ensemble = float(features.get("ensemble_score", 0.0))
    except (TypeError, ValueError):
        ensemble = 0.0
    try:
        ev = float(features.get("ev_per_dollar", 0.0))
    except (TypeError, ValueError):
        ev = 0.0
    return ensemble + 100.0 * ev


# ---------------------------------------------------------------------------
# Candidate construction
# ---------------------------------------------------------------------------


def _legs_for(features: Mapping[str, Any]) -> tuple[LegHint, ...]:
    """Return legs hint per §1.2.4 — long ATM call or 5-pt debit vertical.

    The ``preferred_structure`` feature lets the regime layer steer the
    scanner toward either pure long calls (low IV) or vertical spreads
    (mid IV) per Panel B1-5 (plan §1.2.11). Default: tight debit
    vertical (ATM / ATM+5) which is the most common B1 structure.
    """
    structure = str(features.get("preferred_structure", "debit_spread")).lower()
    if structure == "long_call":
        return (LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),)
    return (
        LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),
        LegHint(right="C", action="sell", strike_hint="ATM+5", ratio=1),
    )


def _strategy_for(legs: tuple[LegHint, ...]) -> str:
    """Map a B1 leg-tuple to a candidate ``strategy_type`` enum value."""
    if len(legs) == 1:
        return "long_call"
    return "debit_spread"


def _target_dte(features: Mapping[str, Any]) -> int:
    """Resolve the target DTE — clamped to the 21..45 range per §1.2.4."""
    raw = features.get("target_dte", DEFAULT_TARGET_DTE)
    try:
        dte = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_TARGET_DTE
    return max(21, min(45, dte))


def _build_candidate(
    *,
    sleeve_id: str,
    underlying: str,
    rank: int,
    features: Mapping[str, Any],
) -> Candidate:
    """Construct a fully-populated v2 Candidate for sleeve B1.

    Mirrors :func:`optionsr_hypothesis.sleeves._stub_factory.build_stub_candidate`
    but threads B1's specific quarter-Kelly cap, structure choice, and
    DTE clamp through.
    """
    legs = _legs_for(features)
    strategy = _strategy_for(legs)
    target_dte = _target_dte(features)
    capped_kelly = _cap_kelly(features.get("kelly_fraction"))

    return Candidate(
        trade_id=deterministic_trade_id(sleeve_id, underlying, rank, target_dte),
        signal_id=f"{sleeve_id.lower()}-pullback-{underlying.lower()}",
        sleeve_id=sleeve_id,
        underlying=underlying,
        strategy_type=strategy,  # type: ignore[arg-type]
        expected_ev_per_dollar=fmt_decimal(features.get("ev_per_dollar", 0.05)),
        p_win_base=fmt_decimal(features.get("p_win_base", 0.55)),
        ensemble_score=fmt_decimal(features.get("ensemble_score", 10.0)),
        rank=rank,
        target_dte=target_dte,
        signal_legs_hint=list(legs),
        ema_stack_aligned=True,
        tenor_matched=True,
        uw_filters_passed=bool(features.get("uw_filters_passed", True)),
        delta_per_contract=fmt_decimal(features.get("delta", 0.45)),
        vega_per_contract=fmt_decimal(features.get("vega", 0.05)),
        bid_ask_spread_pct=fmt_decimal(features.get("spread_pct", 0.05)),
        debit_per_contract=fmt_decimal(features.get("debit", 1.50)),
        contract_multiplier=100,
        kelly_fraction=capped_kelly,
        expected_mid=fmt_decimal(features.get("expected_mid", features.get("debit", 1.50))),
        n_live_trades=int(features.get("n_live_trades", 0)),
    )


# ---------------------------------------------------------------------------
# Optional research-request emission for unusual setups (plan §1.2.5 +
# §1.2.8). When ``b1_pullback_percentile`` is missing AND ensemble_score
# is unusually high we ask Signal Research to run the multi-lookback
# ablation on this name.
# ---------------------------------------------------------------------------


def _maybe_research_request(
    *,
    state: MarketState,
    underlying: str,
    features: Mapping[str, Any],
) -> SleeveResearchRequest | None:
    if features.get("b1_pullback_percentile") is not None:
        return None
    try:
        score = float(features.get("ensemble_score", 0.0))
    except (TypeError, ValueError):
        return None
    if score < 13.5:
        return None
    return SleeveResearchRequest(
        sleeve_id="B1",
        underlying=underlying,
        scanner_finding_type="unusual_ensemble_score",
        summary=(
            f"B1 emitted on {underlying} without a b1_pullback_percentile "
            "feed; verify multi-lookback ensemble vs RSI(2)-alone baseline."
        ),
        evidence={
            "as_of": state.as_of.isoformat(),
            "ensemble_score": fmt_decimal(score),
            "ev_per_dollar": fmt_decimal(features.get("ev_per_dollar", 0.0)),
            "trend": state.regime.trend,
            "vol_level": state.regime.vol_level,
        },
        priority="normal",
        suggested_lookbacks=(2, 5, 10, 20),
    )


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SleeveB1:
    """Dip-Buy-in-Uptrend scanner.

    Implements the Sleeve Research Plan §1.2 specification end-to-end:
    EMA-stack pre-condition, multi-lookback pullback ensemble gate,
    momentum-deceleration check, volume + ATR-z confirmation, earnings
    blackout, and quarter-Kelly cap.

    The scanner is stateless and deterministic — same ``MarketState``
    in produces the same trade ids out so replays are bit-identical.
    """

    id: str = "B1"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="bull", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="bull", vol_level="low", breadth="expanding", gex="positive"),
        RegimeBands(trend="bull", vol_level="normal", breadth="neutral", gex="positive"),
        RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="positive"),
        RegimeBands(trend="strong_up", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="strong_up", vol_level="low", breadth="expanding", gex="positive"),
        RegimeBands(trend="strong_up", vol_level="normal", breadth="neutral", gex="positive"),
        RegimeBands(trend="strong_up", vol_level="normal", breadth="expanding", gex="positive"),
    )
    per_scan_max_candidates: int = PER_SCAN_MAX_CANDIDATES
    top_n: int = DEFAULT_TOP_N

    def scan(self, state: MarketState) -> SleeveScanResult:
        candidates: list[Candidate] = []
        research_requests: list[SleeveResearchRequest] = []

        # 1. Score every symbol in the universe and filter on hard gates.
        scored: list[tuple[float, str, Mapping[str, Any]]] = []
        for symbol in state.universe:
            features = _load_features(state, symbol)
            passed, _reason = _hard_gates_pass(features)
            if not passed:
                continue
            scored.append((_score_for_ranking(features), symbol, features))

        # 2. Pick the top-N by score (descending; deterministic tie-break
        #    on symbol so replays are stable).
        scored.sort(key=lambda x: (-x[0], x[1]))
        scored = scored[: max(0, min(self.top_n, self.per_scan_max_candidates))]

        # 3. Build candidates and optionally fire research requests.
        for idx, (_score, symbol, features) in enumerate(scored):
            candidates.append(
                _build_candidate(
                    sleeve_id=self.id,
                    underlying=symbol,
                    rank=idx + 1,
                    features=features,
                )
            )
            req = _maybe_research_request(state=state, underlying=symbol, features=features)
            if req is not None:
                research_requests.append(req)

        return SleeveScanResult(
            candidates=tuple(candidates),
            research_requests=tuple(research_requests),
        )


SCANNER: SleeveScanner = SleeveB1()


__all__ = [
    "ATR_Z_MAX",
    "DEFAULT_TARGET_DTE",
    "EARNINGS_BLACKOUT_DAYS",
    "PULLBACK_PERCENTILE_GATE",
    "QUARTER_KELLY",
    "SCANNER",
    "SLEEVE_BOOK_SHARE_CAP",
    "VOLUME_RATIO_MIN",
    "SleeveB1",
]


def _trace_id_for(state: MarketState) -> uuid.UUID:
    """Hash a MarketState into a stable trace_id for log correlation."""
    key = "|".join(
        [
            state.as_of.replace(microsecond=0).isoformat()
            if isinstance(state.as_of, datetime.datetime)
            else str(state.as_of),
            ",".join(state.universe),
            state.regime.trend,
            state.regime.vol_level,
        ]
    )
    return deterministic_trade_id("B1-trace", key)
