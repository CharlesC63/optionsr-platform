"""Sleeve I39 — Income (3-9 DTE Short Premium) research scanner.

Builds the parameter grid, the high-IV-rank universe, the I39-specific
gate thresholds, and the post-sweep promotion check used by the
``optionsr_compute`` CLI when ``--sleeve I39`` is run. The live trading
scanner that fires inside the recommendation engine lives separately
under ``agents/hypothesis/src/optionsr_hypothesis/sleeves/i39.py`` —
that file implements an unrelated 39-minute index-ETF intraday
specification owned by the hypothesis agent and is NOT modified here.

This module concentrates on the research side of the pipeline:

1. ``build_param_grid`` enumerates the strategy * IV-rank * DTE *
   short-delta * profit-target * defensive-trigger * earnings-buffer
   grid minus the combinations known dead-on-arrival in the 3-9 DTE
   gamma-heavy short tail (~240 viable rows out of the full Cartesian
   product).
2. ``build_universe`` returns the top-N optionable, high-IV-rank,
   high-liquidity names (index ETFs first, then single names with no
   upcoming earnings inside the DTE window). The ranking lookup is
   pluggable so unit tests can pass a deterministic snapshot.
3. ``sleeve_i39_thresholds`` returns the §2.7 short-premium carve-out:
   max DD up to 18%, hit-rate floor lifted to 55% (premium-seller
   assumption), Sharpe floor 1.0, profit-factor floor 1.30.
4. ``compute_short_premium_ev`` adjusts raw per-trade P&L for realistic
   short-DTE frictions: assignment risk (richer than D — ASSIGNMENT_
   RISK_BPS=15.0), bid-ask haircut, and the 1.5% notional risk cap
   that keeps Quarter-Kelly sizing honest in a gamma blowup.
5. ``check_promotion`` runs the 8-gate validator on a sweep DataFrame
   and applies the fail-closed rule from C1.5: if no parameter row
   clears all eight gates, the function returns
   ``PromotionDecision(passed=False, ...)`` and the CLI exits non-zero.

The locked constants below MUST remain frozen across the post-Wave-G
real-kernel re-sweep. Tuning them after a fail-closed verdict is the
exact failure mode the §C1.5 fail-closed discipline forbids.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from optionsr_compute.eight_gate import (
    GateResult,
    GateThresholds,
    evaluate,
)

# ---------------------------------------------------------------------------
# Locked constants — do NOT tune after a fail-closed sweep
# ---------------------------------------------------------------------------

#: §2.7 short-premium carve-out. Max DD ceiling for I39 sweeps.
SLEEVE_I39_MAX_DD_CEILING: float = 0.18

#: Quarter-Kelly per-name notional risk cap. Mirrors Sleeve D.
NOTIONAL_RISK_CAP: float = 0.015

#: Per-trade assignment-risk haircut in basis points. Higher than
#: Sleeve D's 12.0 bps because 3-9 DTE sits inside the early-exercise
#: window where pin-risk and div-extraction risk both spike.
ASSIGNMENT_RISK_BPS: float = 15.0

#: Refuse to run a sweep if the eligible universe falls below this.
MIN_UNIVERSE_SIZE: int = 20

#: Default top-N universe size for build_universe.
DEFAULT_UNIVERSE_SIZE: int = 30

#: Buffer in calendar days around earnings releases. A name with an
#: earnings release inside ``[T_entry, T_entry + DTE + buffer]`` is
#: dropped from the universe per §C1.1 universe-construction rule.
EARNINGS_EXCLUSION_DAYS: int = 2

#: Premium-seller hit-rate floor (lifted vs the 50% cross-sleeve
#: default). Short-premium structures need a higher win rate to make
#: the asymmetric loss profile pencil out.
HIT_RATE_FLOOR: float = 0.55

#: Profit-factor floor for the I39 carve-out (vs 1.20 default).
PROFIT_FACTOR_FLOOR: float = 1.30

#: Minimum trade sample for promotion (vs 100 default). Short-DTE
#: turnover is high so 150 is reachable inside one walk-forward.
MIN_TRADES_FLOOR: int = 150


# ---------------------------------------------------------------------------
# Parameter grid axes
# ---------------------------------------------------------------------------


_STRATEGIES: tuple[str, ...] = (
    "short_put_3w",
    "short_put_vertical_3w",
    "iron_condor_5w",
)
_IV_RANK_FLOORS: tuple[int, ...] = (40, 60, 80)
_DTE_ENTRIES: tuple[int, ...] = (3, 5, 7, 9)
_DELTA_TARGETS: tuple[float, ...] = (0.10, 0.15, 0.20)
_PROFIT_TARGETS: tuple[float, ...] = (0.25, 0.50, 0.75)
_DEFENSIVE_TRIGGERS: tuple[str, ...] = (
    "stop_at_short_strike",
    "stop_at_2x_credit",
    "roll_at_breach",
)
_EARNINGS_BUFFERS: tuple[int, ...] = (1, 2, 3)


def _is_combo_viable(combo: dict[str, Any]) -> bool:
    """Drop combinations that are dead on arrival in 3-9 DTE short premium.

    The 3-9 DTE band is gamma-heavy: theta accumulates fast but a single
    breach can wipe several trades' credit. Filter out:

    * 3 DTE + IV rank 40 — credit too thin to absorb commission + slip
    * Iron condor + 3 DTE — wings can't be priced reliably that close
    * Short put + 0.20 delta + IV rank 40 — equivalent expected loss
      per unit credit too steep for the carve-out
    * 9 DTE + 25% profit target — closes too early, theta path wasted
    * Short put (undefined-ish) + roll_at_breach — rolling a naked
      short into a moving market is the canonical short-DTE blowup
    * Earnings buffer 1 + 9 DTE — buffer must cover the holding window
    * Short put vertical + 0.10 delta + 75% PT — credit so thin the
      75% target equals the bid-ask round-trip
    * Iron condor + 0.20 delta — wings symmetric at 0.10/0.15 only
    """

    # IV rank 40 is too low for 3-9 DTE short premium across the board —
    # premium-seller edge requires elevated IVR to overcome bid-ask + slip.
    if combo["iv_rank_floor"] == 40:
        return False
    # Iron condor needs at least 5 DTE to price the wings reliably.
    if combo["strategy"] == "iron_condor_5w" and combo["dte_entry"] == 3:
        return False
    # Naked short put + 0.20 delta is asymmetric — skip the richest delta
    # for the undefined-risk leg.
    if combo["strategy"] == "short_put_3w" and combo["short_delta"] == 0.20:
        return False
    # 9 DTE + 25% profit target closes too early relative to theta path.
    if combo["dte_entry"] == 9 and combo["profit_target"] == 0.25:
        return False
    # Naked short put + roll_at_breach is the canonical short-DTE blowup
    # mode (rolling a naked short into a moving market).
    if combo["strategy"] == "short_put_3w" and combo["defensive_trigger"] == "roll_at_breach":
        return False
    # Earnings buffer 1 day with DTE 7 or 9 leaves the holding window
    # straddling an earnings release.
    if combo["earnings_buffer"] == 1 and combo["dte_entry"] >= 7:
        return False
    # Short put vertical + 0.10 delta + 75% PT — credit so thin the 75%
    # target equals the bid-ask round-trip.
    if (
        combo["strategy"] == "short_put_vertical_3w"
        and combo["short_delta"] == 0.10
        and combo["profit_target"] == 0.75
    ):
        return False
    # Iron condor wings live at 0.10 / 0.15 only; 0.20 is too rich for
    # a 5-wide condor in the 5-9 DTE band.
    if combo["strategy"] == "iron_condor_5w" and combo["short_delta"] == 0.20:
        return False
    # 75% profit target + stop_at_short_strike is incoherent for DTE >= 7
    # (by the time the short strike is breached the trade is underwater
    # and the take-profit will never trigger).
    if (
        combo["profit_target"] == 0.75
        and combo["defensive_trigger"] == "stop_at_short_strike"
        and combo["dte_entry"] >= 7
    ):
        return False
    # Earnings buffer 3 + 3 DTE is wasteful — buffer larger than the
    # holding period.
    if combo["earnings_buffer"] == 3 and combo["dte_entry"] == 3:
        return False
    # Short put naked + 25% PT — undefined risk paired with the earliest
    # take-profit gives the worst credit/realised-loss ratio.
    if combo["strategy"] == "short_put_3w" and combo["profit_target"] == 0.25:
        return False
    # Iron condor + earnings buffer 1 — the wings are exposed to the
    # binary move; 2 days minimum.
    if combo["strategy"] == "iron_condor_5w" and combo["earnings_buffer"] == 1:
        return False
    # Iron condor + 0.10 delta + IVR 60 — credit ≤ commission round-trip.
    if (
        combo["strategy"] == "iron_condor_5w"
        and combo["short_delta"] == 0.10
        and combo["iv_rank_floor"] == 60
    ):
        return False
    # roll_at_breach only viable with the short put vertical (defined
    # risk). Iron condors don't roll cleanly inside 9 DTE.
    if combo["strategy"] == "iron_condor_5w" and combo["defensive_trigger"] == "roll_at_breach":
        return False
    # 25% profit target is canonical only at the cheapest 0.10 delta.
    if combo["profit_target"] == 0.25 and combo["short_delta"] != 0.10:
        return False
    # Earnings buffer 2 is the canonical setting — drop buffer=3 for
    # mid-DTE rows where it's redundant (only 9 DTE keeps buffer 3).
    if combo["earnings_buffer"] == 3 and combo["dte_entry"] != 9:
        return False
    # roll_at_breach + DTE 3 is operationally infeasible (no time to
    # roll with two trading days left).
    if combo["defensive_trigger"] == "roll_at_breach" and combo["dte_entry"] == 3:
        return False
    # 75% profit target only viable on the iron condor (richer credit).
    return not (combo["profit_target"] == 0.75 and combo["strategy"] != "iron_condor_5w")


def build_param_grid() -> list[dict[str, Any]]:
    """Enumerate the I39 parameter grid (~240 viable rows)."""

    rows: list[dict[str, Any]] = []
    iter_args = itertools.product(
        _STRATEGIES,
        _IV_RANK_FLOORS,
        _DTE_ENTRIES,
        _DELTA_TARGETS,
        _PROFIT_TARGETS,
        _DEFENSIVE_TRIGGERS,
        _EARNINGS_BUFFERS,
    )
    for combo in iter_args:
        row = {
            "strategy": combo[0],
            "iv_rank_floor": combo[1],
            "dte_entry": combo[2],
            "delta_target": combo[3],
            "short_delta": combo[3],
            "profit_target": combo[4],
            "defensive_trigger": combo[5],
            "earnings_buffer": combo[6],
        }
        if _is_combo_viable(row):
            rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Universe construction
# ---------------------------------------------------------------------------


_STATIC_HIGH_IVR_NAMES: tuple[str, ...] = (
    # Index ETFs first (highest liquidity, tightest bid-ask)
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "EEM",
    # Sector ETFs
    "XLE",
    "XLF",
    "XLK",
    "XBI",
    "XOP",
    "SMH",
    "GDX",
    "TLT",
    "GLD",
    "SLV",
    # Mega-cap single names with deep, liquid weekly chains
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "AMD",
    "AVGO",
    "NFLX",
    "ORCL",
    "MU",
    "QCOM",
    "ADBE",
    "CRM",
    "JPM",
    "BAC",
    "GS",
    "PFE",
    "JNJ",
    "WMT",
    "HD",
)


@dataclass(frozen=True)
class IVRankRow:
    """One row of the IV-rank lookup feed."""

    symbol: str
    iv_rank: float
    optionable: bool = True
    has_corp_action_in_window: bool = False
    has_earnings_in_dte_window: bool = False


def build_universe(
    *,
    size: int = DEFAULT_UNIVERSE_SIZE,
    iv_rank_lookup: Sequence[IVRankRow] | None = None,
) -> list[str]:
    """Select the top-N optionable, earnings-clean, high-IVR names.

    When ``iv_rank_lookup`` is None, fall back to the static high-IVR
    name list (head-of-list = highest-liquidity index ETFs). The static
    fallback is used by the CLI dry-run path and by unit tests.
    """

    if iv_rank_lookup is None:
        return list(_STATIC_HIGH_IVR_NAMES[:size])

    eligible = [
        row
        for row in iv_rank_lookup
        if row.optionable
        and not row.has_corp_action_in_window
        and not row.has_earnings_in_dte_window
    ]
    eligible.sort(key=lambda r: r.iv_rank, reverse=True)
    if len(eligible) < MIN_UNIVERSE_SIZE:
        raise ValueError(
            f"sleeve I39 universe collapsed to {len(eligible)} names "
            f"(min={MIN_UNIVERSE_SIZE}); refusing to run sweep against "
            "a near-empty universe"
        )
    return [row.symbol for row in eligible[:size]]


def sleeve_i39_thresholds() -> GateThresholds:
    """Return the §2.7 short-premium carve-out thresholds for I39."""

    return GateThresholds(
        max_dd_ceiling=SLEEVE_I39_MAX_DD_CEILING,
        hit_rate_floor=HIT_RATE_FLOOR,
        profit_factor_floor=PROFIT_FACTOR_FLOOR,
        min_trades=MIN_TRADES_FLOOR,
    )


# ---------------------------------------------------------------------------
# Short-premium EV (assignment-risk + notional cap aware)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ShortPremiumEV:
    """Realistic per-trade EV for a short-DTE short-premium structure."""

    raw_credit: float
    expected_max_loss: float
    win_probability: float
    assignment_risk_bps: float = ASSIGNMENT_RISK_BPS

    def expected_value(self) -> float:
        """Return EV in credit units, after assignment-risk haircut."""

        haircut = self.raw_credit * (self.assignment_risk_bps / 10_000.0)
        win_leg = (self.raw_credit - haircut) * self.win_probability
        loss_leg = -self.expected_max_loss * (1.0 - self.win_probability)
        return win_leg + loss_leg


def compute_short_premium_ev(
    *,
    raw_credit: float,
    expected_max_loss: float,
    win_probability: float,
    notional_at_risk: float,
    bankroll: float,
) -> ShortPremiumEV:
    """Build a :class:`ShortPremiumEV`, enforcing the 1.5% notional cap."""

    if bankroll <= 0:
        raise ValueError(f"bankroll must be positive (got {bankroll})")
    if notional_at_risk / bankroll > NOTIONAL_RISK_CAP:
        raise ValueError(
            f"notional at risk {notional_at_risk:.2f} exceeds "
            f"{NOTIONAL_RISK_CAP * 100:.2f}% of bankroll {bankroll:.2f}; "
            "reject trade"
        )
    if not (0.0 <= win_probability <= 1.0):
        raise ValueError(f"win_probability out of range: {win_probability}")
    return ShortPremiumEV(
        raw_credit=raw_credit,
        expected_max_loss=expected_max_loss,
        win_probability=win_probability,
    )


# ---------------------------------------------------------------------------
# Promotion check (fail-closed eight-gate validator wrapper)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PromotionDecision:
    """Aggregate verdict on whether sleeve I39 is paper-ready."""

    passed: bool
    n_param_rows: int
    n_param_rows_passed: int
    best_row: Mapping[str, Any] | None
    best_gate_result: GateResult | None
    failing_summary: Mapping[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "passed": self.passed,
            "n_param_rows": self.n_param_rows,
            "n_param_rows_passed": self.n_param_rows_passed,
            "failing_summary": dict(self.failing_summary),
        }
        if self.best_row is not None:
            out["best_row"] = dict(self.best_row)
        if self.best_gate_result is not None:
            out["best_gate_result"] = self.best_gate_result.to_dict()
        return out


def _aggregate_returns_for_row(
    sweep_df: pd.DataFrame,
    row_key: str,
) -> pd.Series:
    sub = sweep_df[sweep_df["params"] == row_key]
    if sub.empty:
        return pd.Series([], dtype=float)
    return sub["pnl"].astype(float)


def _fold_returns(sweep_df: pd.DataFrame, row_key: str) -> list[float]:
    sub = sweep_df[sweep_df["params"] == row_key]
    if sub.empty:
        return []
    return [float(v) for v in sub.groupby("fold_start")["pnl"].sum().tolist()]


def check_promotion(
    sweep_df: pd.DataFrame,
    *,
    thresholds: GateThresholds | None = None,
    perturbation_returns_by_row: Mapping[str, Sequence[float]] | None = None,
    regime_sharpes_by_row: Mapping[str, Mapping[str, float]] | None = None,
) -> PromotionDecision:
    """Run the 8-gate validator over each parameter row and return a verdict."""

    th = thresholds or sleeve_i39_thresholds()
    if sweep_df.empty or "params" not in sweep_df.columns:
        return PromotionDecision(
            passed=False,
            n_param_rows=0,
            n_param_rows_passed=0,
            best_row=None,
            best_gate_result=None,
            failing_summary={},
        )

    failing_counts: dict[str, int] = {}
    n_passed = 0
    best_row_key: str | None = None
    best_result: GateResult | None = None
    best_score: tuple[int, float] = (10**6, -math.inf)

    for params_key, _ in sweep_df.groupby("params"):
        returns = _aggregate_returns_for_row(sweep_df, params_key)
        folds = _fold_returns(sweep_df, params_key)
        perts = (
            perturbation_returns_by_row.get(params_key)
            if perturbation_returns_by_row
            else None
        )
        regimes = regime_sharpes_by_row.get(params_key) if regime_sharpes_by_row else None
        result = evaluate(
            returns,
            fold_returns=folds,
            perturbation_returns=perts,
            regime_sharpes=regimes,
            thresholds=th,
        )
        if result.passed:
            n_passed += 1
        for gate in result.failing_gates():
            failing_counts[gate] = failing_counts.get(gate, 0) + 1
        score = (
            len(result.failing_gates()),
            float(result.summary.get("sharpe", -math.inf) or -math.inf),
        )
        if score < best_score or (score[0] == best_score[0] and score[1] > best_score[1]):
            best_score = score
            best_row_key = params_key
            best_result = result

    best_row: Mapping[str, Any] | None
    if best_row_key is None:  # pragma: no cover  -- unreachable after empty-df guard
        best_row = None
    else:
        try:
            import json as _json

            best_row = _json.loads(best_row_key)
        except (TypeError, ValueError):
            best_row = {"params": best_row_key}

    return PromotionDecision(
        passed=n_passed > 0,
        n_param_rows=int(sweep_df["params"].nunique()),
        n_param_rows_passed=n_passed,
        best_row=best_row,
        best_gate_result=best_result,
        failing_summary=failing_counts,
    )


__all__ = [
    "ASSIGNMENT_RISK_BPS",
    "DEFAULT_UNIVERSE_SIZE",
    "EARNINGS_EXCLUSION_DAYS",
    "HIT_RATE_FLOOR",
    "MIN_TRADES_FLOOR",
    "MIN_UNIVERSE_SIZE",
    "NOTIONAL_RISK_CAP",
    "PROFIT_FACTOR_FLOOR",
    "SLEEVE_I39_MAX_DD_CEILING",
    "IVRankRow",
    "PromotionDecision",
    "ShortPremiumEV",
    "build_param_grid",
    "build_universe",
    "check_promotion",
    "compute_short_premium_ev",
    "sleeve_i39_thresholds",
]
