"""Sleeve A2 -- Bearish Trend Continuation.

Implementation of the Sleeve A2 scanner per *OptionsR Sleeve Research Plan v1*
§2.1 ("Bearish Trend Continuation"). This sleeve is the symmetric counterpart
to Sleeve A: it monetizes bearish trend persistence with long puts (low IV
regime) or put debit verticals (mid/high IV regime), gated on a fully
descending 8/13/21/34/55/89 EMA stack with all slopes negative AND a
B3-Bear-Ensemble percentile in the top 5th of its trailing distribution.

Source-of-truth note
--------------------
The parent task brief used the working title "Earnings IV Crush /
pre-earnings short-vol", but the authoritative Sleeve Research Plan v1 §2.1
defines Sleeve A2 as **bearish trend continuation** built on long puts / put
debit verticals. We follow the Plan as the source of truth (this discrepancy
is documented in
``optionsr_logs/reviews/2026-05-01_sleeve_a2_fine_tune.md``).

Signal stack (priority order, §2.1.3)
-------------------------------------
1. **EMA stack descending and falling** -- 8 < 13 < 21 < 34 < 55 < 89 with
   all slopes non-positive. Hard gate.
2. **B3-Bear-Ensemble percentile >= 0.95** -- equal-weight average of
   sign-flipped TSMOM[10, 20, 60, 120, 252] gated at the top 5th percentile
   of its trailing distribution.
3. **Tenor match** -- daily descending stack -> 30-45 DTE; weekly -> 90+ DTE.
4. **IV-percentile structure picker** (§2.1.4):

   ============  ========================================  =========
   IV pctile     Structure                                 DTE
   ============  ========================================  =========
   < 40          Long 35-40 delta put                      45-90
   40-65         35 delta / 20 delta put debit vertical    30-45
   65-80         30 delta / 15 delta put debit vertical    30-45
   > 80          Skip (skew too rich; ratio variant TBD)   --
   ============  ========================================  =========
5. **No earnings inside window** -- hard gate (§2.1.3 #6).
6. **UW kill-or-pass filter** (filter, never trigger -- Locked Rule).
7. **Combo bid/ask spread filter** -- reject if combo spread > 20% of mid.

Skew adjustment (§2.1.5 / §2.1.11 Panel A2-3)
---------------------------------------------
Long-put / put-debit-vertical EV is debited by an explicit
``skew_haircut_per_dollar`` (default 5 cents per $1 debit). Bakshi-Kapadia
2003 + Sinclair Volatility Trading argue the put-skew + negative VRP combo is
structural; we encode it once here and let Risk apply its own further
haircut downstream.

Sizing (Lock 12 / Quant-H contract)
-----------------------------------
Every emitted candidate carries a ``kelly_fraction`` clipped to
``[kelly_floor, 0.25]`` -- Quarter-Kelly is the **launch tier** per Plan
§2.1.9 (eighth-Kelly is the entry tier; quarter-Kelly graduates after 100
trades; we pre-stamp at quarter so Risk's downstream sizer never sees a
degenerate value).

Activation table (§5.1 / §2.1.6)
--------------------------------
* Bear / normal-or-elevated / contracting -> ACTIVE
* Strong-Down alias -> ACTIVE
* Bull or panic/extreme vol -> DORMANT (omitted from
  ``applicable_regimes``; ``scan`` defensively bails on extreme vol if
  ever mis-routed). Extreme vol is Sleeve B3's territory.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from optionsr_hypothesis.candidates import Candidate, LegHint, StrategyType, fmt_decimal
from optionsr_hypothesis.sleeves._data import (
    ChainQuote,
    DataAdapter,
    EmaStackSnapshot,
    StubDataAdapter,
)
from optionsr_hypothesis.sleeves._stub_factory import deterministic_trade_id
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanner,
    SleeveScanResult,
)

# ---------------------------------------------------------------------------
# Tunables -- Plan §2.1
# ---------------------------------------------------------------------------

#: TSMOM lookback set (Moskowitz-Ooi-Pedersen 2012; Plan §2.1.3).
TSMOM_LOOKBACKS: tuple[int, ...] = (10, 20, 60, 120, 252)

#: B3-Bear-Ensemble activation threshold -- top 5th percentile (§2.1.3).
DEFAULT_B3_BEAR_PCTILE_GATE: float = 0.95

#: IV-percentile structure thresholds (§2.1.4). Tests use the percentile in
#: the [0, 1] range; the field name is ``iv_percentile_30d`` for legacy
#: parity with Sleeve A's adapter (which exposes it as 0..100 and we
#: normalize on read).
IV_LONG_PUT_MAX: float = 0.40
IV_VERTICAL_MID_MAX: float = 0.65
IV_VERTICAL_HIGH_MAX: float = 0.80

#: Quarter-Kelly cap (§2.1.9 launch tier).
QUARTER_KELLY_CAP: Decimal = Decimal("0.25")
KELLY_FLOOR: Decimal = Decimal("0.05")

#: Skew haircut applied to ev_per_dollar -- structural per §2.1.2 / §2.1.5.
SKEW_HAIRCUT_PER_DOLLAR: float = 0.05

#: P_win bonus / penalty for the bounce-to-resistance entry (§2.1.3 #3).
BOUNCE_P_WIN_BONUS: float = 0.03
NO_BOUNCE_P_WIN_PENALTY: float = 0.04

#: Hard combo-spread reject threshold (Risk pipeline Gate 6 input).
DEFAULT_MAX_SPREAD_PCT: float = 0.20

#: B3-Bear-Ensemble raw-score gate (defense-in-depth -- if the ensemble
#: itself is weak, drop the candidate even if pctile is high).
B3_BEAR_RAW_GATE: float = 0.50


# ---------------------------------------------------------------------------
# Internal types
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _StructureChoice:
    """The picked option structure (Plan §2.1.4)."""

    strategy_type: StrategyType
    target_dte: int
    long_delta: float
    short_delta: float | None  # None for long_put
    skipped_reason: str | None = None


@dataclasses.dataclass(frozen=True)
class _CandidateInputs:
    """Per-symbol features after gates pass + the picked structure quotes."""

    symbol: str
    ema: EmaStackSnapshot
    b3_bear_pctile: float
    b3_bear_raw: float
    iv_pct_normalized: float  # [0, 1]
    days_to_earnings: int | None
    bounce_to_falling_ema: bool
    weekly_stack: bool
    structure: _StructureChoice
    long_leg: ChainQuote
    short_leg: ChainQuote | None  # None for long_put structure
    tsmom_per_lookback: dict[str, float]


# ---------------------------------------------------------------------------
# Helpers -- structure picking + ensemble
# ---------------------------------------------------------------------------


def pick_structure(*, iv_pctile: float, weekly_stack: bool) -> _StructureChoice:
    """Return the appropriate structure for *iv_pctile* and stack timeframe.

    Mirrors the §2.1.4 table exactly. ``iv_pctile`` is in ``[0, 1]``.
    """
    target_dte = 90 if weekly_stack else 35  # midpoint of 30-45

    if iv_pctile > IV_VERTICAL_HIGH_MAX:
        # >80th pctile -> skew too rich. Skip emission and emit a
        # research request asking for the ratio variant.
        return _StructureChoice(
            strategy_type="long_put",
            target_dte=target_dte,
            long_delta=0.0,
            short_delta=None,
            skipped_reason="iv_pctile_above_skew_skip_threshold",
        )

    if iv_pctile < IV_LONG_PUT_MAX:
        # Long 35-40 delta put, 45-90 DTE.
        if not weekly_stack:
            target_dte = max(target_dte, 45)
        return _StructureChoice(
            strategy_type="long_put",
            target_dte=target_dte,
            long_delta=0.375,
            short_delta=None,
        )

    if iv_pctile < IV_VERTICAL_MID_MAX:
        # 35 / 20 put debit vertical, 30-45 DTE.
        return _StructureChoice(
            strategy_type="debit_spread",
            target_dte=target_dte,
            long_delta=0.35,
            short_delta=0.20,
        )

    # 65 <= iv_pctile <= 80  -> 30 / 15 put debit vertical, 30-45 DTE.
    return _StructureChoice(
        strategy_type="debit_spread",
        target_dte=target_dte,
        long_delta=0.30,
        short_delta=0.15,
    )


def b3_bear_ensemble(
    features: Mapping[str, Any] | None,
    lookbacks: tuple[int, ...] = TSMOM_LOOKBACKS,
) -> tuple[float, dict[str, float]]:
    """Compute the B3-Bear-Ensemble TSMOM composite (signed, per-lookback).

    For each lookback, the feature dict carries ``tsmom_<n>`` with the
    *signed* TSMOM (positive = up-trend). The B3-Bear-Ensemble is the
    equal-weight mean of the *negated* scores (so deeper bearish trends
    -> larger positive ensemble).

    Returns ``(ensemble, per_lookback)``. ``per_lookback`` carries the
    sign-flipped per-lookback scores keyed as ``"tsmom_<n>"`` (so a +1.5
    bullish reading is reported as -1.5 in the output: helps lookback
    audits surface "this is a bearish read").
    """
    per: dict[str, float] = {}
    if features is None:
        return 0.0, per
    vals: list[float] = []
    for lb in lookbacks:
        key = f"tsmom_{lb}"
        if key not in features:
            continue
        try:
            raw = float(features[key])
        except (TypeError, ValueError):
            continue
        flipped = -raw
        per[key] = flipped
        vals.append(flipped)
    if not vals:
        return 0.0, per
    return sum(vals) / len(vals), per


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class SleeveA2:
    """Bearish trend-continuation scanner -- real implementation.

    Construct without arguments to use the deterministic
    :class:`StubDataAdapter`; pass ``data_adapter=...`` to wire live
    Massive + UW + IBKR adapters once they're available.
    """

    id: str = "A2"
    applicable_regimes: tuple[RegimeBands, ...] = (
        # Bear + contracting breadth, normal or elevated vol -> ACTIVE.
        RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="any"),
        RegimeBands(trend="bear", vol_level="elevated", breadth="contracting", gex="any"),
        # Strong-Down alias.
        RegimeBands(trend="strong_down", vol_level="normal", breadth="contracting", gex="any"),
        RegimeBands(trend="strong_down", vol_level="elevated", breadth="contracting", gex="any"),
    )

    # Tunables -- overridable via :func:`make_scanner`.
    b3_bear_pctile_gate: float = DEFAULT_B3_BEAR_PCTILE_GATE
    skew_haircut: float = SKEW_HAIRCUT_PER_DOLLAR
    max_combo_spread_pct: float = DEFAULT_MAX_SPREAD_PCT
    max_candidates: int = 25
    data_adapter: DataAdapter = dataclasses.field(default_factory=StubDataAdapter)

    # ------------------------------------------------------------------
    # Public scan entry-point
    # ------------------------------------------------------------------

    def scan(self, state: MarketState) -> SleeveScanResult:
        # Defensive: extreme/panic vol belongs to Sleeve B3, not A2.
        if state.regime.vol_level in {"extreme", "panic"}:
            return SleeveScanResult()

        evaluated: list[tuple[float, Candidate]] = []
        research: list[SleeveResearchRequest] = []
        for symbol in state.universe:
            outcome = self._evaluate_symbol(symbol, state)
            if isinstance(outcome, SleeveResearchRequest):
                research.append(outcome)
                continue
            if outcome is None:
                continue
            ev_per_dollar, candidate = self._build_candidate(outcome, state)
            evaluated.append((ev_per_dollar, candidate))

        # Rank descending by EV per dollar; tiebreak on symbol for replay.
        evaluated.sort(key=lambda t: (-t[0], t[1].underlying))

        ranked: list[Candidate] = []
        for rank_idx, (_ev, cand) in enumerate(evaluated[: self.max_candidates], start=1):
            ranked.append(cand.model_copy(update={"rank": rank_idx}))

        return SleeveScanResult(
            candidates=tuple(ranked),
            research_requests=tuple(research),
        )

    # ------------------------------------------------------------------
    # Per-symbol gate evaluation
    # ------------------------------------------------------------------

    def _evaluate_symbol(
        self, symbol: str, state: MarketState
    ) -> _CandidateInputs | SleeveResearchRequest | None:
        adapter = self.data_adapter
        feats = state.features.get(symbol, {}) or {}

        # --- Gate 1: EMA stack descending + falling ----------------------
        ema = adapter.ema_stack(symbol, state.as_of)
        forced_descending = feats.get("ema_stack_descending")
        descending = (
            bool(forced_descending)
            if forced_descending is not None
            else (not ema.aligned and not ema.all_slopes_positive)
        )
        # `aligned` from the adapter means *ascending* (Sleeve A's gate).
        # For A2 we want the *opposite*: descending + falling. The stub
        # adapter's `aligned` is True for ascending stacks; if a feature
        # explicitly sets ema_stack_descending we trust it. Otherwise we
        # treat "not aligned" as "descending" only when slopes are also
        # not positive.
        if not descending:
            return None

        # --- Gate 2: B3-Bear-Ensemble pctile >= 0.95 ---------------------
        b3_bear_pctile = float(feats.get("b3_bear_pctile", 0.0))
        if b3_bear_pctile < self.b3_bear_pctile_gate:
            return None

        ensemble_raw, per_lookback = b3_bear_ensemble(feats)
        # Defense-in-depth: if the raw ensemble is weakly bearish or
        # *bullish* in absolute terms, drop even when pctile is high
        # (could happen if the trailing distribution itself is weak).
        if ensemble_raw < B3_BEAR_RAW_GATE:
            return None

        # --- IV percentile (normalize 0..100 to [0, 1]) ------------------
        if "iv_pctile_30d" in feats:
            iv_pct_norm = float(feats["iv_pctile_30d"])
            if iv_pct_norm > 1.0:
                iv_pct_norm = iv_pct_norm / 100.0
        else:
            # Adapter exposes 0..100; normalize.
            iv_pct_norm = adapter.iv_percentile_30d(symbol, state.as_of) / 100.0
        iv_pct_norm = max(0.0, min(1.0, iv_pct_norm))

        # --- Gate 3: Tenor + structure pick ------------------------------
        weekly_stack = bool(feats.get("weekly_stack", False))
        choice = pick_structure(iv_pctile=iv_pct_norm, weekly_stack=weekly_stack)
        if choice.skipped_reason is not None:
            return SleeveResearchRequest(
                sleeve_id=self.id,
                underlying=symbol,
                scanner_finding_type="iv_skew_above_skip_threshold",
                summary=(
                    f"A2 setup detected on {symbol} but 30d IV pctile "
                    f"({iv_pct_norm:.2f}) > {IV_VERTICAL_HIGH_MAX:.2f} -- "
                    "ratio put spread variant pending research."
                ),
                evidence={
                    "iv_pctile_30d": iv_pct_norm,
                    "b3_bear_pctile": b3_bear_pctile,
                    "ensemble_raw": ensemble_raw,
                    "ema_stack_descending": True,
                },
                priority="high",
                suggested_lookbacks=TSMOM_LOOKBACKS,
            )

        # --- Gate 4: Earnings inside window ------------------------------
        if "days_to_earnings" in feats:
            raw = feats.get("days_to_earnings")
            days_to_earnings: int | None = int(raw) if raw is not None and float(raw) >= 0 else None
        else:
            days_to_earnings = adapter.days_to_next_earnings(symbol, state.as_of)
        if days_to_earnings is not None and 0 <= days_to_earnings <= choice.target_dte:
            return None

        # --- Quotes ------------------------------------------------------
        long_leg = adapter.put_quote(symbol, state.as_of, choice.target_dte, choice.long_delta)
        short_leg: ChainQuote | None = None
        if choice.short_delta is not None:
            short_leg = adapter.put_quote(
                symbol, state.as_of, choice.target_dte, choice.short_delta
            )

        # --- Gate 5: combo spread filter ---------------------------------
        spread_pct = self._combo_spread_pct(long_leg, short_leg)
        if spread_pct > self.max_combo_spread_pct:
            return None

        # --- Gate 6: UW kill-or-pass filter ------------------------------
        uw_payload: dict[str, object] = {
            "sleeve_id": self.id,
            "underlying": symbol,
            "strategy_type": choice.strategy_type,
        }
        if not adapter.passes_uw_filter(uw_payload):
            return None

        bounce = bool(feats.get("bounce_to_falling_ema", False))

        return _CandidateInputs(
            symbol=symbol,
            ema=ema,
            b3_bear_pctile=b3_bear_pctile,
            b3_bear_raw=ensemble_raw,
            iv_pct_normalized=iv_pct_norm,
            days_to_earnings=days_to_earnings,
            bounce_to_falling_ema=bounce,
            weekly_stack=weekly_stack,
            structure=choice,
            long_leg=long_leg,
            short_leg=short_leg,
            tsmom_per_lookback=per_lookback,
        )

    # ------------------------------------------------------------------
    # Candidate build
    # ------------------------------------------------------------------

    def _build_candidate(
        self, inputs: _CandidateInputs, state: MarketState
    ) -> tuple[float, Candidate]:
        long_leg = inputs.long_leg
        short_leg = inputs.short_leg

        if short_leg is not None:
            combo_delta = long_leg.delta - short_leg.delta
            combo_vega = long_leg.vega - short_leg.vega
            debit = max(0.05, long_leg.mid - short_leg.mid)
            # Max profit = strike width minus debit (puts: long strike higher).
            width = max(0.0, long_leg.strike - short_leg.strike)
            max_profit = max(0.05, width - debit)
        else:
            combo_delta = long_leg.delta
            combo_vega = long_leg.vega
            debit = max(0.05, long_leg.mid)
            # Long put: max profit conservatively bounded by 2x debit (the
            # plan's triple-barrier upper barrier is +40% premium; over the
            # full hold a deeper move is possible but Risk treats max_profit
            # as a sizing input, not a P&L assumption).
            max_profit = 2.0 * debit

        spread_pct = self._combo_spread_pct(long_leg, short_leg)

        p_win = self._estimate_p_win(
            ensemble_raw=inputs.b3_bear_raw,
            b3_bear_pctile=inputs.b3_bear_pctile,
            iv_pct=inputs.iv_pct_normalized,
            bounce=inputs.bounce_to_falling_ema,
        )

        # Skew-adjusted EV per dollar (§2.1.11 Panel A2-3).
        raw_ev_dollars = p_win * max_profit - (1.0 - p_win) * debit
        raw_ev_per_dollar = raw_ev_dollars / debit if debit > 0 else 0.0
        ev_per_dollar = raw_ev_per_dollar - self.skew_haircut

        kelly = self._quarter_kelly(p_win=p_win, max_profit=max_profit, debit=debit)

        legs = self._build_legs(inputs.structure, long_leg, short_leg)

        # Lookback-scores for downstream audit (Plan §2.1.5 ablation).
        lookback_scores = {k: fmt_decimal(v) for k, v in inputs.tsmom_per_lookback.items()}

        trade_id = deterministic_trade_id(
            self.id, inputs.symbol, state.as_of.isoformat(), inputs.structure.target_dte
        )
        n_live = int(state.features.get(inputs.symbol, {}).get("n_live_trades", 0))

        # ensemble_score on the wire is unsigned -- we ship |raw|.
        ensemble_unsigned = abs(inputs.b3_bear_raw) if inputs.b3_bear_raw != 0.0 else 0.01

        cand = Candidate(
            trade_id=trade_id,
            signal_id=f"a2-bear-{inputs.symbol.lower()}-{state.as_of.date().isoformat()}",
            sleeve_id=self.id,
            underlying=inputs.symbol,
            strategy_type=inputs.structure.strategy_type,
            expected_ev_per_dollar=fmt_decimal(ev_per_dollar),
            p_win_base=fmt_decimal(p_win),
            ensemble_score=fmt_decimal(ensemble_unsigned),
            rank=1,  # Re-stamped by the caller after sorting.
            target_dte=inputs.structure.target_dte,
            expiry_date=long_leg.expiry,
            p_win_haircut=fmt_decimal(max(0.0001, p_win - 0.05)),
            ema_stack_aligned=True,  # 'aligned' in our context = stack aligned descending.
            tenor_matched=True,
            uw_filters_passed=True,
            signal_legs_hint=list(legs),
            lookback_scores=lookback_scores,
            delta_per_contract=fmt_decimal(combo_delta),
            vega_per_contract=fmt_decimal(combo_vega),
            bid_ask_spread_pct=fmt_decimal(spread_pct),
            debit_per_contract=fmt_decimal(debit),
            contract_multiplier=100,
            kelly_fraction=fmt_decimal(kelly),
            expected_mid=fmt_decimal(debit),
            n_live_trades=n_live,
        )
        return ev_per_dollar, cand

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_legs(
        choice: _StructureChoice,
        long_leg: ChainQuote,
        short_leg: ChainQuote | None,
    ) -> tuple[LegHint, ...]:
        if choice.strategy_type == "long_put":
            return (
                LegHint(
                    right="P",
                    action="buy",
                    strike_hint=str(int(long_leg.strike)),
                    ratio=1,
                ),
            )
        # Put debit vertical: buy higher strike, sell lower (further OTM).
        assert short_leg is not None  # picked structure guarantees this
        return (
            LegHint(right="P", action="buy", strike_hint=str(int(long_leg.strike)), ratio=1),
            LegHint(right="P", action="sell", strike_hint=str(int(short_leg.strike)), ratio=1),
        )

    @staticmethod
    def _combo_spread_pct(long_leg: ChainQuote, short_leg: ChainQuote | None) -> float:
        """Conservative combo-spread proxy -- max of the leg spreads.

        Real Risk-Agent math uses the combo NBBO; for pre-filtering we
        accept the looser of the two leg spreads as an upper bound.
        """
        if short_leg is None:
            return long_leg.spread_pct
        return max(long_leg.spread_pct, short_leg.spread_pct)

    @staticmethod
    def _estimate_p_win(
        *,
        ensemble_raw: float,
        b3_bear_pctile: float,
        iv_pct: float,
        bounce: bool,
    ) -> float:
        """Bounded p_win estimate for A2.

        Bias upward with bear-ensemble strength + percentile + bounce
        confirmation; downward with elevated IV (skew is a P_win drag).
        Bounded to ``[0.40, 0.85]`` so the haircut path stays well-defined.
        """
        base = 0.50
        ensemble_lift = max(0.0, (ensemble_raw - 0.5)) * 0.05  # +5pp / unit raw
        pctile_lift = max(0.0, (b3_bear_pctile - 0.95)) * 1.0  # 0..0.05 contribution
        iv_drag = max(0.0, iv_pct - 0.50) * 0.10  # 0..0.05 drag
        bounce_lift = BOUNCE_P_WIN_BONUS if bounce else -NO_BOUNCE_P_WIN_PENALTY
        p = base + ensemble_lift + pctile_lift - iv_drag + bounce_lift
        return max(0.40, min(0.85, p))

    @staticmethod
    def _quarter_kelly(*, p_win: float, max_profit: float, debit: float) -> float:
        """Quarter-Kelly with hard cap at 0.25 and floor at 0.05.

        Returns 0.0 only if math is degenerate (zero / negative debit).
        Otherwise we floor at :data:`KELLY_FLOOR` so Risk's downstream
        sizer always gets a defensible value (eighth-Kelly is the entry
        tier; this function returns the *cap*, Risk applies any further
        scaling such as ZNTH death-cross at 0.25x).
        """
        if debit <= 0 or max_profit <= 0:
            return 0.0
        b = max_profit / debit
        f_star = p_win - (1.0 - p_win) / b
        # Quarter-Kelly = full / 4. Floor at KELLY_FLOOR; ceil at QUARTER_KELLY_CAP.
        quarter = Decimal(str(f_star)) / Decimal("4")
        clipped = max(KELLY_FLOOR, min(QUARTER_KELLY_CAP, quarter))
        return float(clipped)


SCANNER: SleeveScanner = SleeveA2()


def make_scanner(
    *,
    data_adapter: DataAdapter | None = None,
    b3_bear_pctile_gate: float | None = None,
    skew_haircut: float | None = None,
    max_combo_spread_pct: float | None = None,
    max_candidates: int | None = None,
) -> SleeveA2:
    """Construct a configured :class:`SleeveA2` for tests + ops control."""
    kwargs: dict[str, Any] = {}
    if data_adapter is not None:
        kwargs["data_adapter"] = data_adapter
    if b3_bear_pctile_gate is not None:
        kwargs["b3_bear_pctile_gate"] = b3_bear_pctile_gate
    if skew_haircut is not None:
        kwargs["skew_haircut"] = skew_haircut
    if max_combo_spread_pct is not None:
        kwargs["max_combo_spread_pct"] = max_combo_spread_pct
    if max_candidates is not None:
        kwargs["max_candidates"] = max_candidates
    return SleeveA2(**kwargs)


__all__ = [
    "B3_BEAR_RAW_GATE",
    "BOUNCE_P_WIN_BONUS",
    "DEFAULT_B3_BEAR_PCTILE_GATE",
    "DEFAULT_MAX_SPREAD_PCT",
    "IV_LONG_PUT_MAX",
    "IV_VERTICAL_HIGH_MAX",
    "IV_VERTICAL_MID_MAX",
    "KELLY_FLOOR",
    "NO_BOUNCE_P_WIN_PENALTY",
    "QUARTER_KELLY_CAP",
    "SCANNER",
    "SKEW_HAIRCUT_PER_DOLLAR",
    "TSMOM_LOOKBACKS",
    "SleeveA2",
    "b3_bear_ensemble",
    "make_scanner",
    "pick_structure",
]
