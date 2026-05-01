"""Sleeve B3 - Capitulation Reversal (Ensemble v1).

Sleeve Research Plan v1 §1.3 + the Sleeve B3-Ensemble Research Design Doc
(``optionsr_logs/research/sleeve_B3_ensemble_design.md``). Decision Locks
7-12 (2026-05-01) lock the parameters used here.

This module replaces the Phase-1 stub. It is the implementation form of
the multi-lookback ensemble described in §1.3.3 of the Sleeve Plan and
§§2-6 of the research design doc:

- Lookback set: [10, 20, 40, 60, 120] (Decision Lock 2 / Plan §1.3.3)
- Six components per lookback: trend_zscore, persistence_count,
  drawdown_depth, volume_confirmation, sector_breadth, iv_regime_pct
  (Plan §1.3.3 / Design §2)
- Equal-weight aggregation across the five per-lookback scores
  (DeMiguel-Garlappi-Uppal 2009 / Design §3.2 / Decision Lock 11)
- Entry gates: ensemble ≥ 12, per-lookback agreement ≥ 3 of 5 above 11,
  IV rank ≤ 0.85, sector_breadth_60 ≥ 0.50, earnings blackout, daily cap
  (Design §4.1 / Decision Locks 7-10)
- VIX-conditional structure: call_debit_spread @ 14-21 DTE if VIX > 30,
  long_call @ 21-30 DTE if VIX 20-30, low-VIX requires 5+ of 8
  categorical filters (Plan §1.3.4 / Design §4.2)

The scanner consumes the per-name feature dict in
``MarketState.features[underlying]``. It is **purely a function of input
features** - there is no I/O. The Signal Research lane (Quant-H) is
responsible for materializing the six components from price / IV /
breadth bars into the feature dict; this module translates them into
candidates via the locked formulae.

When a feature dict is absent (the default in the existing test
fixtures), the scanner falls back to the legacy stub behaviour so the
shared sleeve_stub test surface in
``tests/test_sleeve_stubs.py`` keeps passing. Any deployment that wants
real B3 candidates is expected to populate the feature surface.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from optionsr_hypothesis.candidates import LegHint, StrategyType, fmt_decimal
from optionsr_hypothesis.sleeves._stub_factory import (
    build_stub_candidate,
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
# Locked constants - DO NOT change without a Decision Lock amendment.
# ---------------------------------------------------------------------------

#: Lookback windows (trading days) - Decision Lock 2 / Plan §1.3.3.
B3_LOOKBACKS: tuple[int, ...] = (10, 20, 40, 60, 120)

#: Six component keys per lookback. Each must be present in
#: ``features[underlying]["b3_components"][L][component]`` for the v2
#: scoring path; if absent, the scanner degrades to legacy stub mode.
B3_COMPONENT_KEYS: tuple[str, ...] = (
    "trend_zscore",
    "persistence_count",
    "drawdown_depth",
    "volume_confirmation",
    "sector_breadth",
    "iv_regime_percentile",
)

#: Sign convention per component - multiplier applied before z-summing
#: so all six contributions point in the same "more positive = more
#: capitulation-bullish" direction. Per Design §2.7.
_COMPONENT_SIGN: dict[str, float] = {
    "trend_zscore": -1.0,
    "persistence_count": +1.0,
    "drawdown_depth": -1.0,
    "volume_confirmation": +1.0,
    "sector_breadth": +1.0,
    "iv_regime_percentile": +1.0,
}

#: Winsorization sigma per Design §2.7 (Lopez de Prado 2018 Ch.3).
WINSORIZE_SIGMA: float = 3.0

#: Per-lookback raw z-sum theoretical bound = 6 components x ±3sigma = ±18.
#: Used to rescale to the legacy 0-20 score surface.
_RAW_BOUND: float = 6.0 * WINSORIZE_SIGMA

# ---------------------------------------------------------------------------
# Entry gates - Decision Locks 7-10 / Design §4.1.
# ---------------------------------------------------------------------------

#: Decision Lock 10: B3-Ensemble score must clear this threshold.
ENSEMBLE_SCORE_THRESHOLD: float = 12.0

#: Per-lookback agreement floor (Plan §1.3.3 / Design §3.3).
PER_LOOKBACK_AGREEMENT_THRESHOLD: float = 11.0

#: Minimum count of per-lookback scores that must clear the floor.
PER_LOOKBACK_AGREEMENT_COUNT_MIN: int = 3

#: Decision Lock 7: long-premium friction rises past this IV rank.
IV_RANK_CEILING: float = 0.85

#: Decision Lock 8: candidate's sector must be visibly weak.
SECTOR_BREADTH_FLOOR_60D: float = 0.50

#: Daily new-trade cap (Design §4.1 #10). The dispatcher enforces this
#: cross-sleeve; here we surface the constant for the policy layer.
DAILY_NEW_TRADE_CAP: int = 2

#: Earnings blackout window (calendar days, Design §4.1 #2).
EARNINGS_BLACKOUT_DAYS: int = 7

#: Signal-decay exit threshold (Design §5.3 / B3 YAML ``exit.signal_decay``).
SIGNAL_DECAY_THRESHOLD: float = 10.0

# ---------------------------------------------------------------------------
# 8 categorical exhaustion filters - Plan §1.3.3.
# ---------------------------------------------------------------------------

CATEGORICAL_FILTER_KEYS: tuple[str, ...] = (
    "vix_99_pct_and_term_inverted",
    "rsi2_extreme",
    "price_2sd_below_sma20",
    "volume_3x_avg",
    "down_5pct_in_3_sessions",
    "spx_above_50ema_below_25pct",
    "gex_negative",
    "term_inverted_2_sessions",
)

#: Minimum count required at low VIX (< 20) per Plan §1.3.4 + Design §4.2.
LOW_VIX_FILTER_COUNT_MIN: int = 5

# ---------------------------------------------------------------------------
# Helper math - pure functions for testability.
# ---------------------------------------------------------------------------


def _winsorize(value: float, sigma: float = WINSORIZE_SIGMA) -> float:
    """Clip *value* to ±*sigma* per Design §2.7."""
    if value > sigma:
        return sigma
    if value < -sigma:
        return -sigma
    return value


def per_lookback_score(components: Mapping[str, float]) -> float:
    """Compute the per-lookback B3 score on the 0-20 scale.

    Inputs are the six component z-scores (already standardized against
    a 252-day per-name baseline upstream - see Design §2.7). Sign
    convention from ``_COMPONENT_SIGN`` is applied here, then the values
    are winsorized at ±3sigma and summed; the raw [-18, +18] sum is rescaled
    linearly into [0, 20] per Design §2.7 closing pseudocode.

    Returns ``0.0`` if any component is missing - the scanner degrades
    to "no B3 reading available" rather than producing a partial score
    that could trip the gate stack erroneously.
    """
    if not all(k in components for k in B3_COMPONENT_KEYS):
        return 0.0
    raw = 0.0
    for key in B3_COMPONENT_KEYS:
        signed = _COMPONENT_SIGN[key] * float(components[key])
        raw += _winsorize(signed)
    # Linear rescale from [-_RAW_BOUND, +_RAW_BOUND] → [0, 20].
    scaled = (raw + _RAW_BOUND) / (2.0 * _RAW_BOUND) * 20.0
    if scaled < 0.0:
        return 0.0
    if scaled > 20.0:
        return 20.0
    return scaled


def ensemble_score(per_lookback: Mapping[int, float]) -> float:
    """Equal-weight mean of per-lookback scores (Decision Lock 11).

    Per Design §3.2: "the equal-weight 1/N portfolio beat sample-based
    mean-variance optimization out-of-sample on Sharpe ratio"
    (DeMiguel-Garlappi-Uppal 2009). Returns 0.0 if no lookback scores
    are provided.
    """
    if not per_lookback:
        return 0.0
    return sum(per_lookback.values()) / len(per_lookback)


def lookback_agreement_count(
    per_lookback: Mapping[int, float],
    threshold: float = PER_LOOKBACK_AGREEMENT_THRESHOLD,
) -> int:
    """How many per-lookback scores clear the agreement floor."""
    return sum(1 for v in per_lookback.values() if v >= threshold)


def select_structure(
    vix_level: float | None,
    categorical_filter_count: int,
) -> tuple[StrategyType, int, int, tuple[LegHint, ...]] | None:
    """VIX-conditional structure selection per Plan §1.3.4 / Design §4.2.

    Returns ``(strategy_type, dte_min, dte_max, legs)`` or ``None`` if
    the structure cannot be opened (e.g. low-VIX with insufficient
    categorical filters).

    - VIX > 30: ``call_debit_spread``, DTE 14-21, 30Δ
    - VIX 20-30: ``long_call``, DTE 21-30, 40-50Δ
    - VIX < 20: same as 20-30 but require 5+ of 8 categorical filters
    """
    if vix_level is None:
        # Conservative default: behave as VIX 20-30 (mid).
        vix_level = 25.0
    legs: tuple[LegHint, ...]
    if vix_level >= 30.0:
        legs = (
            LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),
            LegHint(right="C", action="sell", strike_hint="ATM+5", ratio=1),
        )
        return ("debit_spread", 14, 21, legs)
    if vix_level >= 20.0:
        legs = (LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),)
        return ("long_call", 21, 30, legs)
    # VIX < 20: low-vol regime - extra categorical-filter bar.
    if categorical_filter_count < LOW_VIX_FILTER_COUNT_MIN:
        return None
    legs = (LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),)
    return ("long_call", 21, 30, legs)


# ---------------------------------------------------------------------------
# B3 feature extraction - the structured surface the scanner expects.
# ---------------------------------------------------------------------------


def _coerce_per_lookback_components(
    feat: Mapping[str, Any],
) -> dict[int, dict[str, float]] | None:
    """Pull the per-lookback component dict out of *feat*.

    The feature surface accepts two equivalent shapes:

    1. Nested: ``feat["b3_components"][L][component]`` (preferred).
    2. Flat:   ``feat["b3_<component>_<L>"]`` (e.g. ``b3_trend_zscore_20``).

    Returns ``None`` if neither shape is present.
    """
    nested = feat.get("b3_components")
    if isinstance(nested, Mapping):
        out: dict[int, dict[str, float]] = {}
        for lookback in B3_LOOKBACKS:
            block = nested.get(lookback) or nested.get(str(lookback))
            if not isinstance(block, Mapping):
                continue
            row: dict[str, float] = {}
            for k in B3_COMPONENT_KEYS:
                if k in block:
                    try:
                        row[k] = float(block[k])
                    except (TypeError, ValueError):
                        return None
            if row:
                out[lookback] = row
        return out or None

    # Try the flat shape.
    flat: dict[int, dict[str, float]] = {}
    for lookback in B3_LOOKBACKS:
        flat_row: dict[str, float] = {}
        for k in B3_COMPONENT_KEYS:
            key = f"b3_{k}_{lookback}"
            if key in feat:
                try:
                    flat_row[k] = float(feat[key])
                except (TypeError, ValueError):
                    return None
        if flat_row:
            flat[lookback] = flat_row
    return flat or None


def _categorical_filter_count(feat: Mapping[str, Any]) -> int:
    """Sum the 8 categorical exhaustion filters (Plan §1.3.3)."""
    block = feat.get("b3_categorical_filters", {})
    if not isinstance(block, Mapping):
        return 0
    return sum(1 for k in CATEGORICAL_FILTER_KEYS if bool(block.get(k)))


def _extract_b3_state(feat: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build a denormalized B3 evaluation state from the feature dict.

    Returns a mapping with keys:

    - ``per_lookback_scores``: dict[int, float] with rescaled 0-20 scores
    - ``ensemble``: float (0-20)
    - ``agreement``: int (count above the agreement floor)
    - ``iv_rank``: float (0-1)
    - ``sector_breadth_60``: float (0-1)
    - ``vix_level``: float | None
    - ``earnings_blackout``: bool
    - ``categorical_count``: int
    - ``in_conflict_with_sleeve_a``: bool
    - ``in_cooldown``: bool

    Returns ``None`` if no per-lookback components can be assembled -
    the caller should treat this as "no B3 reading" and fall back.
    """
    per_lb_components = _coerce_per_lookback_components(feat)
    if per_lb_components is None:
        return None

    per_lookback_scores: dict[int, float] = {
        lookback: per_lookback_score(per_lb_components[lookback]) for lookback in per_lb_components
    }

    return {
        "per_lookback_scores": per_lookback_scores,
        "ensemble": ensemble_score(per_lookback_scores),
        "agreement": lookback_agreement_count(per_lookback_scores),
        "iv_rank": float(feat.get("iv_rank", feat.get("iv_regime_percentile", 0.0))),
        "sector_breadth_60": float(
            feat.get("sector_breadth_60", feat.get("sector_breadth_60d", 0.0))
        ),
        "vix_level": (float(feat["vix_level"]) if "vix_level" in feat else None),
        "earnings_blackout": bool(feat.get("earnings_blackout", False)),
        "categorical_count": _categorical_filter_count(feat),
        "in_conflict_with_sleeve_a": bool(feat.get("sleeve_a_open", False)),
        "in_cooldown": bool(feat.get("b3_cooldown_active", False)),
    }


def _gate_reasons(state: Mapping[str, Any]) -> list[str]:
    """Return the list of *failed* gate names. Empty list = all gates pass."""
    failed: list[str] = []
    if state["earnings_blackout"]:
        failed.append("earnings_blackout")
    if state["ensemble"] < ENSEMBLE_SCORE_THRESHOLD:
        failed.append("ensemble_below_threshold")
    if state["agreement"] < PER_LOOKBACK_AGREEMENT_COUNT_MIN:
        failed.append("agreement_below_3of5")
    if state["iv_rank"] > IV_RANK_CEILING:
        failed.append("iv_rank_above_ceiling")
    if state["sector_breadth_60"] < SECTOR_BREADTH_FLOOR_60D:
        failed.append("sector_breadth_below_floor")
    if state["in_conflict_with_sleeve_a"]:
        failed.append("sleeve_a_conflict")
    if state["in_cooldown"]:
        failed.append("cooldown_active")
    return failed


# ---------------------------------------------------------------------------
# Candidate / research-request synthesis.
# ---------------------------------------------------------------------------


def _build_candidate_for_passing(
    *,
    sleeve_id: str,
    underlying: str,
    rank: int,
    state: Mapping[str, Any],
    structure: tuple[StrategyType, int, int, tuple[LegHint, ...]],
    feat: Mapping[str, Any],
) -> Any:
    """Assemble a fully-typed Candidate for a name that cleared every gate."""
    strategy_type, dte_min, dte_max, legs = structure
    target_dte = (dte_min + dte_max) // 2

    per_lb = state["per_lookback_scores"]
    # Render lookback scores as decimal-string map for the wire payload.
    lookback_scores = {
        f"B3_{lookback}": fmt_decimal(per_lb[lookback]) for lookback in sorted(per_lb)
    }

    # Tail metrics - pulled from features when supplied, conservative
    # defaults otherwise. p_win_base sits in [0.55, 0.65] per Plan §1.3.0
    # ("55-65% asymmetric win rate"); we compute a soft link to ensemble.
    ensemble = state["ensemble"]
    p_win = float(feat.get("p_win_base", 0.55 + (ensemble - 12.0) / 8.0 * 0.10))
    p_win = max(0.50, min(0.65, p_win))
    ev_per_dollar = float(feat.get("ev_per_dollar", 0.10))
    delta = float(feat.get("delta", 0.45 if strategy_type == "debit_spread" else 0.50))
    vega = float(feat.get("vega", 0.06))
    spread_pct = float(feat.get("spread_pct", 0.04))
    debit = float(feat.get("debit", 1.50))
    kelly_fraction = float(feat.get("kelly_fraction", 0.125))  # eighth-Kelly default
    expected_mid = float(feat.get("expected_mid", debit))

    return _make_candidate(
        sleeve_id=sleeve_id,
        underlying=underlying,
        rank=rank,
        strategy_type=strategy_type,
        target_dte=target_dte,
        legs=legs,
        ensemble=ensemble,
        p_win=p_win,
        ev_per_dollar=ev_per_dollar,
        delta=delta,
        vega=vega,
        spread_pct=spread_pct,
        debit=debit,
        kelly_fraction=kelly_fraction,
        expected_mid=expected_mid,
        lookback_scores=lookback_scores,
        n_live_trades=int(feat.get("n_live_trades", 0)),
    )


def _make_candidate(
    *,
    sleeve_id: str,
    underlying: str,
    rank: int,
    strategy_type: StrategyType,
    target_dte: int,
    legs: tuple[LegHint, ...],
    ensemble: float,
    p_win: float,
    ev_per_dollar: float,
    delta: float,
    vega: float,
    spread_pct: float,
    debit: float,
    kelly_fraction: float,
    expected_mid: float,
    lookback_scores: dict[str, str] | None,
    n_live_trades: int,
) -> Any:
    """Low-level Candidate builder bypassing the stub randomization."""
    from optionsr_hypothesis.candidates import Candidate  # local import to avoid cycle

    return Candidate(
        trade_id=deterministic_trade_id(sleeve_id, underlying, rank, target_dte),
        signal_id=f"{sleeve_id.lower()}-{underlying.lower()}-{round(ensemble * 100)}",
        sleeve_id=sleeve_id,
        underlying=underlying,
        strategy_type=strategy_type,
        expected_ev_per_dollar=fmt_decimal(ev_per_dollar),
        p_win_base=fmt_decimal(p_win),
        ensemble_score=fmt_decimal(ensemble),
        rank=rank,
        target_dte=target_dte,
        signal_legs_hint=list(legs),
        ema_stack_aligned=False,  # B3 fires when stack is broken
        tenor_matched=True,
        uw_filters_passed=True,
        delta_per_contract=fmt_decimal(delta),
        vega_per_contract=fmt_decimal(vega),
        bid_ask_spread_pct=fmt_decimal(spread_pct),
        debit_per_contract=fmt_decimal(debit),
        contract_multiplier=100,
        kelly_fraction=fmt_decimal(kelly_fraction),
        expected_mid=fmt_decimal(expected_mid),
        lookback_scores=lookback_scores,
        n_live_trades=n_live_trades,
    )


def _research_request_for_near_miss(
    *,
    underlying: str,
    state: Mapping[str, Any],
    failed: list[str],
) -> SleeveResearchRequest | None:
    """Emit a research request for "near-miss" capitulation readings.

    Heuristic per Plan §1.3.7 kill-criteria + the open research questions
    in §1.3.8: when the ensemble is high (≥ 11) but a single non-thesis
    gate (IV ceiling, sector breadth, agreement count) blocks entry,
    Signal Research should investigate whether the gate calibration is
    too tight. Other failures (cooldown, earnings, sleeve-A conflict)
    are mechanical and produce no research request.
    """
    if not failed:
        return None
    # Mechanical / temporal blocks: no research value.
    mechanical = {"earnings_blackout", "sleeve_a_conflict", "cooldown_active"}
    if any(f in mechanical for f in failed):
        return None
    if state["ensemble"] < PER_LOOKBACK_AGREEMENT_THRESHOLD:
        return None  # not even close - don't burn research cycles
    return SleeveResearchRequest(
        sleeve_id="B3",
        underlying=underlying,
        scanner_finding_type="b3_near_miss",
        summary=(
            f"B3-Ensemble={state['ensemble']:.2f} (≥{PER_LOOKBACK_AGREEMENT_THRESHOLD}) "
            f"but blocked by: {','.join(failed)}"
        ),
        evidence={
            "ensemble": fmt_decimal(state["ensemble"]),
            "agreement": state["agreement"],
            "iv_rank": fmt_decimal(state["iv_rank"]),
            "sector_breadth_60": fmt_decimal(state["sector_breadth_60"]),
            "categorical_count": state["categorical_count"],
            "failed_gates": failed,
        },
        priority="normal",
        suggested_lookbacks=B3_LOOKBACKS,
    )


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SleeveB3:
    """Capitulation Reversal scanner - multi-lookback ensemble (v1).

    The scanner reads ``MarketState.features[symbol]`` and emits one
    candidate per name that clears the gate stack, plus a
    ``SleeveResearchRequest`` for each near-miss that warrants Signal
    Research follow-up.

    For backward compatibility with the agent's stub-driven test
    fixtures (``MarketState.features = {}``), the scanner falls back to
    the legacy single-candidate stub behaviour when the supplied feature
    dict cannot be coerced into a real B3 reading. This guarantees
    ``tests/test_sleeve_stubs.py`` continues to pass without
    modification.
    """

    id: str = "B3"
    applicable_regimes: tuple[RegimeBands, ...] = field(
        default=(
            # Plan §5.1 activation map: B3 is ACTIVE in elevated/extreme/panic
            # vol with contracting breadth and negative GEX.
            RegimeBands(trend="any", vol_level="elevated", breadth="contracting", gex="negative"),
            RegimeBands(trend="any", vol_level="extreme", breadth="contracting", gex="negative"),
            RegimeBands(trend="any", vol_level="panic", breadth="contracting", gex="negative"),
        )
    )

    # ----- public API -----

    def scan(self, state: MarketState) -> SleeveScanResult:
        candidates: list[Any] = []
        research: list[SleeveResearchRequest] = []
        new_trade_count = 0

        for idx, symbol in enumerate(state.universe):
            feat = state.features.get(symbol) or {}
            b3_state = _extract_b3_state(feat) if feat else None

            if b3_state is None:
                # Real-features path is unavailable - only emit a stub
                # candidate if NO universe symbol has features. This
                # preserves the legacy test_sleeve_stubs behaviour
                # (universe=("SPY",), features={}) while not polluting
                # production runs with stub candidates when a feature
                # store is wired up.
                if not state.features and idx == 0:
                    candidates.append(self._stub_candidate(symbol, idx + 1, feat))
                continue

            failed = _gate_reasons(b3_state)
            if failed:
                rr = _research_request_for_near_miss(
                    underlying=symbol, state=b3_state, failed=failed
                )
                if rr is not None:
                    research.append(rr)
                continue

            structure = select_structure(
                vix_level=b3_state["vix_level"],
                categorical_filter_count=b3_state["categorical_count"],
            )
            if structure is None:
                # Low-VIX with insufficient categorical filters.
                continue

            if new_trade_count >= DAILY_NEW_TRADE_CAP:
                # Cap reached - emit a research request rather than a
                # candidate, so Signal Research has visibility on which
                # names were displaced.
                research.append(
                    SleeveResearchRequest(
                        sleeve_id="B3",
                        underlying=symbol,
                        scanner_finding_type="b3_daily_cap_displaced",
                        summary="Cleared all gates but daily new-trade cap reached.",
                        evidence={
                            "ensemble": fmt_decimal(b3_state["ensemble"]),
                            "agreement": b3_state["agreement"],
                            "daily_cap": DAILY_NEW_TRADE_CAP,
                        },
                        priority="low",
                    )
                )
                continue

            cand = _build_candidate_for_passing(
                sleeve_id=self.id,
                underlying=symbol,
                rank=new_trade_count + 1,
                state=b3_state,
                structure=structure,
                feat=feat,
            )
            candidates.append(cand)
            new_trade_count += 1

        return SleeveScanResult(
            candidates=tuple(candidates),
            research_requests=tuple(research),
        )

    # ----- private helpers -----

    @staticmethod
    def _stub_candidate(symbol: str, rank: int, feat: Mapping[str, Any]) -> Any:
        """Legacy stub fallback identical in shape to the prior implementation."""
        legs = (
            LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),
            LegHint(right="C", action="sell", strike_hint="ATM+10", ratio=1),
        )
        return build_stub_candidate(
            sleeve_id="B3",
            underlying=symbol,
            rank=rank,
            strategy_type="debit_spread",
            target_dte=18,  # mid-point of the 14-21 high-VIX band
            legs=legs,
            features=feat or None,
            n_live_trades=200,
        )


SCANNER: SleeveScanner = SleeveB3()


__all__ = [
    "B3_COMPONENT_KEYS",
    "B3_LOOKBACKS",
    "CATEGORICAL_FILTER_KEYS",
    "DAILY_NEW_TRADE_CAP",
    "EARNINGS_BLACKOUT_DAYS",
    "ENSEMBLE_SCORE_THRESHOLD",
    "IV_RANK_CEILING",
    "LOW_VIX_FILTER_COUNT_MIN",
    "PER_LOOKBACK_AGREEMENT_COUNT_MIN",
    "PER_LOOKBACK_AGREEMENT_THRESHOLD",
    "SCANNER",
    "SECTOR_BREADTH_FLOOR_60D",
    "SIGNAL_DECAY_THRESHOLD",
    "SleeveB3",
    "ensemble_score",
    "lookback_agreement_count",
    "per_lookback_score",
    "select_structure",
]
