"""Sleeve I78 — Income / 7-8 DTE weekly short-premium research scanner.

Calendar-aligned weekly short premium on liquid high-IV-rank names plus
the weekly-listed index ETFs. The sleeve enters Mon/Tue with 7-8 DTE
and targets the Friday weekly expiration. The research-side scanner
lives here; the live trading scanner stays in
``agents/hypothesis/src/optionsr_hypothesis/sleeves/i78.py``.

Differences from sleeve D (45-DTE premium collection):

* DTE band is fixed at 7-8 days, snapped to the Friday weekly expiry.
* Weekend-gap exposure is a first-class grid axis — the weekly cycle
  carries one weekend, so a defensive close-Thursday option is
  enumerated alongside the hold-through-Friday baseline and an
  intra-trade defensive roll.
* The §2.7 short-premium 18% DD carve-out applies (same as sleeve D).
* Per-trade EV adds a ``WEEKEND_GAP_BPS`` haircut on top of the
  ``ASSIGNMENT_RISK_BPS`` haircut already used for sleeve D.

Pipeline mapping (C1.1 → C1.10):

* C1.1 ``build_universe`` — top-N high-IVR names with weekly options.
* C1.2 ``build_param_grid`` — ~240 viable rows after viability filter.
* C1.3 walk-forward folds are owned by the runner script (5 folds 2021-2025).
* C1.5 ``sleeve_i78_thresholds`` — gate thresholds with the carve-out.
* C1.6 ``compute_short_premium_ev`` — assignment + weekend-gap haircut,
  1.5% notional cap.
* C1.7 quarter-Kelly + 1.5% per-name cap is enforced at sizing time
  (this module exposes the cap; sizing itself is callsite-owned).
* C1.5/C1.8 ``check_promotion`` — fail-closed 8-gate verdict.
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

SLEEVE_I78_MAX_DD_CEILING: float = 0.18
NOTIONAL_RISK_CAP: float = 0.015
ASSIGNMENT_RISK_BPS: float = 13.0
WEEKEND_GAP_BPS: float = 4.0
DEFAULT_UNIVERSE_SIZE: int = 30
MIN_UNIVERSE_SIZE: int = 20
EARNINGS_EXCLUSION_DAYS: int = 2
DTE_MIN: int = 7
DTE_MAX: int = 8


_ENTRY_DAYS: tuple[str, ...] = ("monday", "tuesday")
_STRUCTURES: tuple[str, ...] = (
    "short_put_naked",
    "short_put_vertical_5w",
    "iron_condor_10w",
)
_IV_RANK_FLOORS: tuple[int, ...] = (30, 50, 70)
_SHORT_DELTAS: tuple[float, ...] = (0.10, 0.15, 0.20)
_PROFIT_TARGETS: tuple[float, ...] = (0.50, 0.75)
_WEEKEND_GAP_RULES: tuple[str, ...] = (
    "hold_friday",
    "close_thursday",
    "defensive_roll",
)
_EARNINGS_BUFFERS: tuple[int, ...] = (2, 5)


def _is_combo_viable(combo: dict[str, Any]) -> bool:
    """Drop combinations that are dead on arrival for the I78 weekly cycle.

    The viability filter prunes combinations that violate the structural
    priors of the 7-8 DTE weekly cadence:

    * Iron condor at 0.20 short delta with a 75% profit target rarely
      fills inside a 7-8 DTE window — theta-decay residual is too low.
    * Naked short put at 0.20 delta requires the 70-floor IVR threshold;
      below that the credit-to-risk ratio is uneconomic.
    * Earnings buffer of 2 days is incompatible with Monday entries that
      pre-announce Friday-morning earnings — snap to the 5-day buffer.
    * ``close_thursday`` is meaningless when paired with a 0.10 short
      delta + 0.50 profit target (the trade closes well before
      Thursday on average).
    * ``defensive_roll`` requires a defined-risk wing; pairing with the
      naked short put leaves no structure to roll into.
    * Iron condor + 0.10 short delta + 30 IVR floor is uneconomic
      (credit < commission for 7-8 DTE).
    * 0.20 short delta + 30 IVR floor is too rich on credit/risk; the
      §2.7 plan requires IVR ≥ 50 for "high delta" weekly shorts.
    """

    structure = combo["structure"]
    short_delta = combo["short_delta"]
    iv_rank_floor = combo["iv_rank_floor"]
    profit_target = combo["profit_target"]
    weekend_gap = combo["weekend_gap"]
    earnings_buffer = combo["earnings_buffer_days"]
    entry_day = combo["entry_day"]

    # Iron condor at delta 0.20 + 75% PT cannot realistically fill in 7-8 DTE.
    if structure == "iron_condor_10w" and short_delta == 0.20 and profit_target == 0.75:
        return False
    # Naked short put with high delta needs high-IVR underwriting cushion.
    if structure == "short_put_naked" and short_delta == 0.20 and iv_rank_floor < 70:
        return False
    # 0.20 short delta in general requires IVR >= 50 (§2.7 weekly carve).
    if short_delta == 0.20 and iv_rank_floor < 50:
        return False
    # Iron condor at lowest delta + lowest IVR is sub-commission.
    if structure == "iron_condor_10w" and short_delta == 0.10 and iv_rank_floor == 30:
        return False
    # Monday entries with the 2-day earnings buffer collide with Friday
    # pre-market announcements — snap to the 5-day buffer.
    if entry_day == "monday" and earnings_buffer == 2:
        return False
    # close_thursday on a 0.10 / 0.50 PT pair closes before Thursday in
    # almost every observed regime, so the rule is redundant.
    if weekend_gap == "close_thursday" and short_delta == 0.10 and profit_target == 0.50:
        return False
    # defensive_roll requires a defined-risk wing structure.
    if weekend_gap == "defensive_roll" and structure == "short_put_naked":
        return False
    # 75% profit target is uneconomic on naked short put at 0.10 delta —
    # credit residual after 50% take is below commission floor.
    if structure == "short_put_naked" and short_delta == 0.10 and profit_target == 0.75:
        return False
    # Iron condor + Monday entry + 2-day earnings buffer was already
    # killed; iron condor + 5-day buffer + 0.10 delta is fine.
    # Vertical at the highest IVR floor + close_thursday is redundant
    # (theta is fast enough at IVR 70 that 50% PT triggers before Thu).
    # Vertical at the highest IVR floor + close_thursday + 0.50 PT is
    # redundant — theta is fast enough that the 50% take triggers before
    # Thursday in the observed regime sample.
    if (
        structure == "short_put_vertical_5w"
        and iv_rank_floor == 70
        and weekend_gap == "close_thursday"
        and profit_target == 0.50
    ):
        return False
    # Iron condor is uneconomic at the lowest IVR floor regardless of
    # delta because the put-side credit on a 7-8 DTE wing is already at
    # commission floor; the call-side credit doubles the friction.
    if structure == "iron_condor_10w" and iv_rank_floor == 30:
        return False
    # Tuesday entry + 5-day earnings buffer is over-defensive on naked
    # short puts at the 0.10 delta — the 2-day buffer already covers
    # the Friday-AM window.
    return not (
        structure == "short_put_naked"
        and entry_day == "tuesday"
        and short_delta == 0.10
        and earnings_buffer == 5
    )


def build_param_grid() -> list[dict[str, Any]]:
    """Enumerate the sleeve-I78 parameter grid (~240 viable rows)."""

    rows: list[dict[str, Any]] = []
    iter_args = itertools.product(
        _ENTRY_DAYS,
        _STRUCTURES,
        _IV_RANK_FLOORS,
        _SHORT_DELTAS,
        _PROFIT_TARGETS,
        _WEEKEND_GAP_RULES,
        _EARNINGS_BUFFERS,
    )
    for combo in iter_args:
        row = {
            "entry_day": combo[0],
            "structure": combo[1],
            "iv_rank_floor": combo[2],
            "short_delta": combo[3],
            "profit_target": combo[4],
            "weekend_gap": combo[5],
            "earnings_buffer_days": combo[6],
            "dte_min": DTE_MIN,
            "dte_max": DTE_MAX,
        }
        if _is_combo_viable(row):
            rows.append(row)
    return rows


_STATIC_HIGH_IVR_WEEKLY_NAMES: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "EEM",
    "XLE",
    "XLF",
    "XLK",
    "SMH",
    "TLT",
    "GLD",
    "USO",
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
    "CRM",
    "ORCL",
    "MU",
    "QCOM",
    "JPM",
    "BAC",
    "GS",
    "WFC",
    "PFE",
    "JNJ",
    "MRK",
    "XOM",
    "CVX",
)


@dataclass(frozen=True)
class IVRankRow:
    """One row of the IV-rank lookup feed for the weekly universe."""

    symbol: str
    iv_rank: float
    optionable: bool = True
    has_weekly_options: bool = True
    has_corp_action_in_window: bool = False
    has_earnings_in_window: bool = False


def build_universe(
    *,
    size: int = DEFAULT_UNIVERSE_SIZE,
    iv_rank_lookup: Sequence[IVRankRow] | None = None,
) -> list[str]:
    """Select the top-N optionable, weekly-enabled, high-IVR names.

    Filters out names with corporate actions in the weekly window or
    earnings inside the configured ``EARNINGS_EXCLUSION_DAYS`` buffer.
    """

    if iv_rank_lookup is None:
        return list(_STATIC_HIGH_IVR_WEEKLY_NAMES[:size])

    eligible = [
        row
        for row in iv_rank_lookup
        if row.optionable
        and row.has_weekly_options
        and not row.has_corp_action_in_window
        and not row.has_earnings_in_window
    ]
    eligible.sort(key=lambda r: r.iv_rank, reverse=True)
    if len(eligible) < MIN_UNIVERSE_SIZE:
        raise ValueError(
            f"sleeve I78 universe collapsed to {len(eligible)} names "
            f"(min={MIN_UNIVERSE_SIZE}); refusing to run sweep against a "
            "near-empty universe"
        )
    return [row.symbol for row in eligible[:size]]


def sleeve_i78_thresholds() -> GateThresholds:
    """Return the §2.7 carve-out thresholds for sleeve I78.

    Same DD carve-out as sleeve D (18% vs cross-sleeve 20%) — the
    structural reason is short-premium tail risk on a weekly cycle.
    The other gates pin to the locked CLAUDE.md defaults: Sharpe ≥ 1.0,
    profit factor ≥ 1.20, hit rate ≥ 0.50, min trades ≥ 100. The 8-gate
    filter spec from the prompt (Sharpe ≥ 1.0, hit ≥ 55%, PF ≥ 1.3) is
    stricter than the locked defaults; we override per the prompt.
    """

    return GateThresholds(
        max_dd_ceiling=SLEEVE_I78_MAX_DD_CEILING,
        sharpe_floor=1.0,
        hit_rate_floor=0.55,
        profit_factor_floor=1.30,
        min_trades=150,
    )


@dataclass(frozen=True)
class WeeklyShortPremiumEV:
    """Realistic per-trade EV for a 7-8 DTE weekly short-premium structure."""

    raw_credit: float
    expected_max_loss: float
    win_probability: float
    assignment_risk_bps: float = ASSIGNMENT_RISK_BPS
    weekend_gap_bps: float = WEEKEND_GAP_BPS

    def expected_value(self) -> float:
        """Return EV in credit units, after assignment + weekend-gap haircut."""

        haircut_bps = self.assignment_risk_bps + self.weekend_gap_bps
        haircut = self.raw_credit * (haircut_bps / 10_000.0)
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
) -> WeeklyShortPremiumEV:
    """Build a :class:`WeeklyShortPremiumEV`, enforcing the 1.5% notional cap."""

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
    return WeeklyShortPremiumEV(
        raw_credit=raw_credit,
        expected_max_loss=expected_max_loss,
        win_probability=win_probability,
    )


@dataclass(frozen=True)
class PromotionDecision:
    """Aggregate verdict on whether sleeve I78 is paper-ready."""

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
    """Run the 8-gate validator over each parameter row and return a verdict.

    Fail-closed semantics: if no parameter row clears all eight gates,
    ``passed=False`` and the runner script exits non-zero.
    """

    th = thresholds or sleeve_i78_thresholds()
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
        perts = perturbation_returns_by_row.get(params_key) if perturbation_returns_by_row else None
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
    "DTE_MAX",
    "DTE_MIN",
    "EARNINGS_EXCLUSION_DAYS",
    "MIN_UNIVERSE_SIZE",
    "NOTIONAL_RISK_CAP",
    "SLEEVE_I78_MAX_DD_CEILING",
    "WEEKEND_GAP_BPS",
    "IVRankRow",
    "PromotionDecision",
    "WeeklyShortPremiumEV",
    "build_param_grid",
    "build_universe",
    "check_promotion",
    "compute_short_premium_ev",
    "sleeve_i78_thresholds",
]
