"""Sleeve A -- Trend Continuation (Long).

Implements the real scanner logic per Sleeve Research Plan v1 §1.1
("Sleeve A -- Trend Continuation (Long)"). This sleeve monetizes
multi-horizon momentum on names whose 8/13/21/34/55/89 EMA stack is in
strict ascending order with all slopes positive.

Signal stack (priority order, §1.1.3):

1. **EMA stack aligned and rising** -- hard gate.
2. **B3-Ensemble composite ≥ 10** -- equal-weight mean of B3-{10, 20,
   40, 60, 120}.
3. **Tenor match** -- 30-45 DTE (daily stack) for the directional
   debit-call vertical built here. The 90+ DTE long-call variant is a
   future structure; this scanner emits the vertical because it is
   safer in the 30-60 IV percentile band.
4. **IV percentile filter** -- entry when 30d IV percentile < 60. If
   IV is in the 60-80 band, the structure stays a debit-vertical (per
   §1.1.4); above 80 we skip (calendar/diagonal handled elsewhere).
5. **No earnings inside window** -- drop candidates whose next earnings
   date falls inside ``target_dte`` (per §1.1.3.6).
6. **UW filter (filter, never trigger)** -- pass through the
   ``TradeFilterSource`` Protocol from ``libs/optionsr_data``.

Spread filter: combo bid/ask spread > ``max_combo_spread_pct`` is
rejected (Gate 6 in the Risk pipeline; we pre-filter to keep the batch
clean).

Sizing (Lock 12 / Quant-H contract): every emitted candidate carries a
``kelly_fraction`` clipped to ``[0, 0.25]`` (Quarter-Kelly tier -- the
maximum tier this sleeve is eligible for per §1.1.9 sizing-tier).

Activation table (§5.1):

* Strong Up / compressed-or-normal vol / expanding breadth → ACTIVE
* Bull / low-or-normal / expanding → ACTIVE (alias used by the
  RegimeBands trend axis)
* Strong Down or vol_level=extreme/elevated → DORMANT (encoded by
  *omitting* those bands from ``applicable_regimes`` so the dispatcher
  skips this scanner; the ``scan`` method also defensively bails on
  extreme/panic vol if ever mis-routed).
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from typing import Any

from optionsr_hypothesis.candidates import Candidate, LegHint, fmt_decimal
from optionsr_hypothesis.sleeves._data import (
    ChainQuote,
    DataAdapter,
    EmaStackSnapshot,
    EnsembleScore,
    StubDataAdapter,
)
from optionsr_hypothesis.sleeves._stub_factory import deterministic_trade_id
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)

# Quarter-Kelly cap per Lock 12 (Master Plan v2 §2.3 + Sleeve Plan §1.1.9).
_KELLY_CAP = Decimal("0.25")
# Hard combo-spread reject threshold (Risk pipeline Gate 6 input).
_DEFAULT_MAX_SPREAD_PCT = 0.20
# B3-Ensemble activation gate (§1.1.3.2).
_B3_ENSEMBLE_GATE = 10.0
# IV-percentile hard ceiling -- above this Sleeve A defers to the
# diagonal/calendar variant (a different scanner).
_IV_PCT_CEILING = 80.0


@dataclasses.dataclass(frozen=True)
class _CandidateInputs:
    """Internal bundle of per-symbol features after gate evaluation."""

    symbol: str
    ema: EmaStackSnapshot
    ensemble: EnsembleScore
    iv_pct: float
    gex: str
    days_to_earnings: int | None
    long_leg: ChainQuote
    short_leg: ChainQuote


@dataclasses.dataclass(frozen=True)
class SleeveA:
    """Trend-continuation long scanner -- real implementation.

    Construct without arguments to use the deterministic
    :class:`StubDataAdapter`; pass ``data_adapter=...`` to wire live
    Massive + UW + IBKR adapters once they're available.
    """

    id: str = "A"
    applicable_regimes: tuple[RegimeBands, ...] = (
        # Bull + expanding breadth, low or normal vol -- ACTIVE.
        RegimeBands(trend="bull", vol_level="low", breadth="expanding", gex="any"),
        RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="any"),
        # Strong-Up alias.
        RegimeBands(trend="strong_up", vol_level="low", breadth="expanding", gex="any"),
        RegimeBands(trend="strong_up", vol_level="normal", breadth="expanding", gex="any"),
    )

    target_dte: int = 35  # mid-band of the §1.1.4 30-45 DTE recipe.
    short_leg_width: float = 5.0  # ATM+5 short call (debit vertical).
    max_combo_spread_pct: float = _DEFAULT_MAX_SPREAD_PCT
    max_candidates: int = 25
    data_adapter: DataAdapter = dataclasses.field(default_factory=StubDataAdapter)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def scan(self, state: MarketState) -> SleeveScanResult:
        # Defensive: if a panic/extreme regime ever reaches us (the
        # dispatcher should already gate it via ``is_active``), bail.
        if state.regime.vol_level in {"extreme", "panic"}:
            return SleeveScanResult()

        evaluated: list[tuple[float, Candidate]] = []
        for symbol in state.universe:
            inputs = self._evaluate_symbol(symbol, state)
            if inputs is None:
                continue
            ev_per_dollar, candidate = self._build_candidate(inputs, state)
            evaluated.append((ev_per_dollar, candidate))

        # Rank descending by EV per dollar (deterministic -- break ties on
        # symbol so replay is bit-identical).
        evaluated.sort(key=lambda t: (-t[0], t[1].underlying))

        ranked: list[Candidate] = []
        for rank_idx, (_ev, cand) in enumerate(evaluated[: self.max_candidates], start=1):
            ranked.append(cand.model_copy(update={"rank": rank_idx}))

        return SleeveScanResult(candidates=tuple(ranked))

    # ------------------------------------------------------------------
    # Gates
    # ------------------------------------------------------------------

    def _evaluate_symbol(self, symbol: str, state: MarketState) -> _CandidateInputs | None:
        adapter = self.data_adapter
        feats = state.features.get(symbol, {})

        # --- Gate 1: EMA stack aligned and rising ---------------------
        ema = adapter.ema_stack(symbol, state.as_of)
        forced_align = feats.get("ema_stack_aligned")
        aligned = bool(forced_align) if forced_align is not None else ema.aligned
        if not aligned or not ema.all_slopes_positive:
            return None

        # --- Gate 2: B3-Ensemble ≥ 10 --------------------------------
        ensemble = adapter.b3_ensemble(symbol, state.as_of)
        score = float(feats.get("ensemble_score", ensemble.ensemble))
        if score < _B3_ENSEMBLE_GATE:
            return None

        # --- Gate 3: IV ceiling --------------------------------------
        iv_pct = float(
            feats.get("iv_percentile_30d", adapter.iv_percentile_30d(symbol, state.as_of))
        )
        if iv_pct >= _IV_PCT_CEILING:
            return None

        # --- Gate 4: No earnings inside window -----------------------
        if "days_to_earnings" in feats:
            raw = feats.get("days_to_earnings")
            days_to_earnings: int | None = int(raw) if raw is not None and float(raw) >= 0 else None
        else:
            days_to_earnings = adapter.days_to_next_earnings(symbol, state.as_of)
        if days_to_earnings is not None and 0 <= days_to_earnings <= self.target_dte:
            return None

        # --- Quotes ---------------------------------------------------
        long_leg = adapter.atm_call_quote(symbol, state.as_of, self.target_dte)
        short_leg = adapter.otm_call_quote(
            symbol, state.as_of, self.target_dte, self.short_leg_width
        )

        # --- Gate 5: combo spread filter ------------------------------
        if self._combo_spread_pct(long_leg, short_leg) > self.max_combo_spread_pct:
            return None

        # --- Gate 6: UW kill-or-pass filter ---------------------------
        uw_payload: dict[str, object] = {
            "sleeve_id": self.id,
            "underlying": symbol,
            "strategy_type": "debit_spread",
        }
        if not adapter.passes_uw_filter(uw_payload):
            return None

        return _CandidateInputs(
            symbol=symbol,
            ema=ema,
            ensemble=ensemble,
            iv_pct=iv_pct,
            gex=adapter.gex_environment(symbol, state.as_of),
            days_to_earnings=days_to_earnings,
            long_leg=long_leg,
            short_leg=short_leg,
        )

    # ------------------------------------------------------------------
    # Candidate build
    # ------------------------------------------------------------------

    def _build_candidate(
        self, inputs: _CandidateInputs, state: MarketState
    ) -> tuple[float, Candidate]:
        long_leg = inputs.long_leg
        short_leg = inputs.short_leg

        combo_delta = long_leg.delta - short_leg.delta
        combo_vega = long_leg.vega - short_leg.vega
        debit = max(0.01, long_leg.mid - short_leg.mid)
        spread_pct = self._combo_spread_pct(long_leg, short_leg)

        p_win = self._estimate_p_win(inputs.ensemble.ensemble, combo_delta, inputs.iv_pct)
        max_profit = self.short_leg_width - debit
        ev_dollars = p_win * max_profit - (1.0 - p_win) * debit
        ev_per_dollar = ev_dollars / debit if debit > 0 else 0.0

        kelly = self._kelly_fraction(p_win, max_profit, debit)

        legs = (
            LegHint(right="C", action="buy", strike_hint=str(int(long_leg.strike)), ratio=1),
            LegHint(right="C", action="sell", strike_hint=str(int(short_leg.strike)), ratio=1),
        )
        lookback_scores = {f"{k}d": fmt_decimal(v) for k, v in inputs.ensemble.per_lookback.items()}

        trade_id = deterministic_trade_id(
            self.id, inputs.symbol, state.as_of.isoformat(), self.target_dte
        )

        n_live = int(state.features.get(inputs.symbol, {}).get("n_live_trades", 0))

        cand = Candidate(
            trade_id=trade_id,
            signal_id=f"a-trend-{inputs.symbol.lower()}-{state.as_of.date().isoformat()}",
            sleeve_id=self.id,
            underlying=inputs.symbol,
            strategy_type="debit_spread",
            expected_ev_per_dollar=fmt_decimal(ev_per_dollar),
            p_win_base=fmt_decimal(p_win),
            ensemble_score=fmt_decimal(max(0.0, inputs.ensemble.ensemble)),
            rank=1,  # Re-stamped by the caller after sorting.
            target_dte=self.target_dte,
            expiry_date=long_leg.expiry,
            p_win_haircut=fmt_decimal(max(0.0001, p_win - 0.05)),
            ema_stack_aligned=True,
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
    def _combo_spread_pct(long_leg: ChainQuote, short_leg: ChainQuote) -> float:
        """Conservative combo-spread proxy -- max of the two leg spreads.

        Real Risk-Agent math uses the combo NBBO; for pre-filtering we
        accept the looser of the two leg spreads as an upper bound.
        """
        return max(long_leg.spread_pct, short_leg.spread_pct)

    @staticmethod
    def _estimate_p_win(ensemble_score: float, combo_delta: float, iv_pct: float) -> float:
        """Bounded p_win estimate.

        Bias upward with ensemble strength + delta; downward with
        elevated IV. The estimator is intentionally simple and bounded
        -- Risk-Agent applies its own meta-label haircut.
        """
        base = 0.50
        ensemble_lift = max(0.0, (ensemble_score - 10.0)) * 0.01  # +1pp / score-pt
        delta_lift = max(0.0, combo_delta - 0.10) * 0.30
        iv_drag = max(0.0, iv_pct - 50.0) * 0.0010
        p = base + ensemble_lift + delta_lift - iv_drag
        return max(0.30, min(0.85, p))

    @staticmethod
    def _kelly_fraction(p_win: float, max_profit: float, debit: float) -> float:
        """Quarter-Kelly with hard cap at 0.25 (Lock 12)."""
        if debit <= 0 or max_profit <= 0:
            return 0.0
        b = max_profit / debit
        f_star = p_win - (1.0 - p_win) / b
        quarter = Decimal(str(f_star)) / Decimal("4")
        clipped = max(Decimal("0.0"), min(_KELLY_CAP, quarter))
        return float(clipped)


SCANNER: SleeveScanner = SleeveA()


def make_scanner(
    *,
    data_adapter: DataAdapter | None = None,
    target_dte: int | None = None,
    short_leg_width: float | None = None,
    max_combo_spread_pct: float | None = None,
    max_candidates: int | None = None,
) -> SleeveA:
    """Construct a configured :class:`SleeveA` for tests + ops control."""
    kwargs: dict[str, Any] = {}
    if data_adapter is not None:
        kwargs["data_adapter"] = data_adapter
    if target_dte is not None:
        kwargs["target_dte"] = target_dte
    if short_leg_width is not None:
        kwargs["short_leg_width"] = short_leg_width
    if max_combo_spread_pct is not None:
        kwargs["max_combo_spread_pct"] = max_combo_spread_pct
    if max_candidates is not None:
        kwargs["max_candidates"] = max_candidates
    return SleeveA(**kwargs)


__all__ = ["SCANNER", "SleeveA", "make_scanner"]
