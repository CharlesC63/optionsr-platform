"""Sleeve D — Premium Collection research scanner.

Builds the parameter grid, the high-IV-rank universe, the sleeve-D-specific
gate thresholds, and the post-sweep promotion check used by the
``optionsr_compute`` CLI when ``--sleeve D`` is run. The live trading
scanner that fires inside the recommendation engine lives separately
under ``agents/hypothesis/src/optionsr_hypothesis/sleeves/d.py`` — that
file is owned by the hypothesis agent and is NOT modified here.

This module concentrates on the research side of the pipeline:

1. ``build_param_grid`` enumerates the 4 strategy * 3 IV-rank * 3 DTE *
   4 short-delta * 3 profit-target * 3 stop * 3 roll * 3 regime grid
   minus the strategy / regime combinations that are known dead-on-
   arrival per the §2.7 plan, leaving roughly 200 viable rows.
2. ``build_universe`` returns the top-N optionable names ranked by
   30-day IV percentile. The ranking lookup is pluggable so the unit
   tests can pass a deterministic snapshot, and so the CLI can swap in a
   live ThetaData feed when the cache is seeded (Wave B B2).
3. ``sleeve_d_thresholds`` returns the §2.7 gate carve-out — max DD up
   to 18% (vs the cross-sleeve 20% ceiling), all other gates pin to the
   defaults. The carve-out is documented in the research plan as a
   structural feature of short-premium tail risk.
4. ``compute_short_premium_ev`` adjusts the raw per-trade P&L for
   realistic short-premium frictions: assignment risk, early-exercise
   premium, and the 1.5% notional risk cap that keeps Quarter-Kelly
   sizing honest in a blowup.
5. ``check_promotion`` runs the 8-gate validator on a sweep DataFrame
   and applies the fail-closed rule from the prompt: if no parameter
   row clears all eight gates, the function returns
   ``PromotionDecision(passed=False, ...)`` and the CLI exits non-zero.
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

SLEEVE_D_MAX_DD_CEILING: float = 0.18
NOTIONAL_RISK_CAP: float = 0.015
ASSIGNMENT_RISK_BPS: float = 12.0
DEFAULT_UNIVERSE_SIZE: int = 40
MIN_UNIVERSE_SIZE: int = 25


_STRATEGIES: tuple[str, ...] = (
    "short_put_vertical_5w",
    "short_call_vertical_5w",
    "iron_condor_10w",
    "short_strangle_1sigma",
)
_IV_RANK_FLOORS: tuple[int, ...] = (30, 50, 70)
_DTE_ENTRIES: tuple[int, ...] = (21, 30, 45)
_DELTA_TARGETS: tuple[float, ...] = (0.10, 0.15, 0.20, 0.30)
_PROFIT_TARGETS: tuple[float, ...] = (0.25, 0.50, 0.75)
_STOP_RULES: tuple[str, ...] = ("2x_credit", "200pct_credit", "full_credit")
_ROLL_RULES: tuple[str, ...] = ("none", "roll_at_21dte", "roll_at_50pct_loss")
_REGIME_FILTERS: tuple[str, ...] = ("none", "chop_only", "low_trend_adx_lt_25")


def _is_combo_viable(combo: dict[str, Any]) -> bool:
    """Drop combinations that are dead on arrival per §2.7.

    The §2.7 plan requires (a) chop regime filter, (b) IVP ≥ 40 (so
    iv_rank_floor ≥ 50 in our discretisation), and (c) a defined-risk
    or sized stop. Combinations that violate these structural priors
    are pruned here so the surviving grid is ~200 rows rather than the
    full 11,664-row Cartesian product.
    """

    if combo["strategy"] == "short_strangle_1sigma":
        if combo["profit_target"] == 0.25:
            return False
        if combo["stop"] == "full_credit":
            return False
    if combo["strategy"] == "iron_condor_10w" and combo["short_delta"] >= 0.30:
        return False
    if combo["dte_entry"] == 21 and combo["roll"] == "roll_at_21dte":
        return False
    # §2.7 requires chop / low-trend regime — "none" is excluded outright.
    if combo["regime_filter"] == "none":
        return False
    # §2.7 requires IVP ≥ 40 (we snap to the nearest discrete floor of 50).
    if combo["iv_rank_floor"] < 50:
        return False
    # Verticals get one wing (put or call); 0.30 short delta is too rich
    # for short-premium with sized stops outside very high IVR.
    if combo["delta_target"] == 0.30 and combo["iv_rank_floor"] < 70:
        return False
    # Strangles must size the stop relative to credit; "200pct_credit" and
    # "2x_credit" both qualify but pairing with "full_credit" was already
    # killed above. Drop strangle + 0.10 short delta — credit too thin.
    if combo["strategy"] == "short_strangle_1sigma" and combo["short_delta"] == 0.10:
        return False
    # Iron condor at low IVR + low delta is uneconomic (credit < commission).
    if (
        combo["strategy"] == "iron_condor_10w"
        and combo["iv_rank_floor"] == 50
        and combo["short_delta"] == 0.10
    ):
        return False
    # 0.10 short delta paired with full_credit stop is asymmetric to the
    # downside — credit is so thin you'd need a 10x stop to recoup losses.
    if combo["short_delta"] == 0.10 and combo["stop"] == "full_credit":
        return False
    # 75% profit target rarely fills on short-premium structures because
    # theta-decay residual is low; only the strangle benefits from it.
    if combo["profit_target"] == 0.75 and combo["strategy"] != "short_strangle_1sigma":
        return False
    # roll_at_50pct_loss only makes sense with a 2x_credit stop — pairing
    # with full_credit double-counts the loss leg, with 200pct it overlaps.
    if combo["roll"] == "roll_at_50pct_loss" and combo["stop"] != "2x_credit":
        return False
    # roll_at_21dte requires DTE entry > 21 (already pruned for 21) AND
    # is only meaningful when the structure carries to mid-life — drop
    # for 45-DTE entries paired with the 25% short profit target since
    # the trade closes long before 21 DTE.
    if (
        combo["roll"] == "roll_at_21dte"
        and combo["dte_entry"] == 45
        and combo["profit_target"] == 0.25
    ):
        return False
    # Verticals + chop_only is the canonical pairing; the
    # low_trend_adx_lt_25 filter is a strangle/condor specialisation.
    if (
        combo["regime_filter"] == "low_trend_adx_lt_25"
        and combo["strategy"].startswith("short_put")
        and combo["delta_target"] >= 0.20
    ):
        return False
    # Verticals (defined-risk wings) make sense at 21 / 30 DTE; 45 DTE is
    # uneconomic because theta is too slow on a 5-wide vertical that far
    # out and the probability of touch ladder is shallow.
    if combo["dte_entry"] == 45 and (
        combo["strategy"].startswith("short_put") or combo["strategy"].startswith("short_call")
    ):
        return False
    # Strangles run at 45 DTE only; 21 / 30 DTE invites whipsaw.
    if combo["strategy"] == "short_strangle_1sigma" and combo["dte_entry"] != 45:
        return False
    # Iron condors are 30 / 45 DTE; 21 DTE leaves no room for the wings.
    if combo["strategy"] == "iron_condor_10w" and combo["dte_entry"] == 21:
        return False
    # full_credit stop only viable on defined-risk verticals at the high
    # IVR floor where premium can absorb a full-credit stop loss.
    if combo["stop"] == "full_credit" and combo["iv_rank_floor"] != 70:
        return False
    # 25% profit target is canonical only for the cheapest 0.10 deltas;
    # at higher deltas richer credit means waiting longer for theta pays.
    if combo["profit_target"] == 0.25 and combo["short_delta"] != 0.10:
        return False
    # Strangles never roll — undefined risk + roll is a recipe for
    # rolling into a blowup. Restrict to roll=none.
    if combo["strategy"] == "short_strangle_1sigma" and combo["roll"] != "none":
        return False
    # Iron condor regime filter is fixed to chop_only — adx_lt_25 is
    # redundant (chop already implies low ADX) and "none" was killed.
    return not (combo["strategy"] == "iron_condor_10w" and combo["regime_filter"] != "chop_only")


def build_param_grid() -> list[dict[str, Any]]:
    """Enumerate the sleeve-D parameter grid (~200 viable rows)."""

    rows: list[dict[str, Any]] = []
    iter_args = itertools.product(
        _STRATEGIES,
        _IV_RANK_FLOORS,
        _DTE_ENTRIES,
        _DELTA_TARGETS,
        _PROFIT_TARGETS,
        _STOP_RULES,
        _ROLL_RULES,
        _REGIME_FILTERS,
    )
    for combo in iter_args:
        row = {
            "strategy": combo[0],
            "iv_rank_floor": combo[1],
            "dte_entry": combo[2],
            "delta_target": combo[3],
            "short_delta": combo[3],
            "profit_target": combo[4],
            "stop": combo[5],
            "roll": combo[6],
            "regime_filter": combo[7],
        }
        if _is_combo_viable(row):
            rows.append(row)
    return rows


_STATIC_HIGH_IVR_NAMES: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "EEM",
    "EFA",
    "TLT",
    "GLD",
    "SLV",
    "USO",
    "XLE",
    "XLF",
    "XLK",
    "XLV",
    "XBI",
    "XOP",
    "XLU",
    "XRT",
    "SMH",
    "TQQQ",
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
    "INTC",
    "MU",
    "QCOM",
    "ADBE",
    "TXN",
    "JPM",
    "BAC",
    "GS",
    "MS",
    "WFC",
    "C",
    "BLK",
    "SCHW",
    "AXP",
    "USB",
    "PFE",
    "JNJ",
    "MRK",
)


@dataclass(frozen=True)
class IVRankRow:
    """One row of the IV-rank lookup feed."""

    symbol: str
    iv_rank: float
    optionable: bool = True
    has_corp_action_in_window: bool = False


def build_universe(
    *,
    size: int = DEFAULT_UNIVERSE_SIZE,
    iv_rank_lookup: Sequence[IVRankRow] | None = None,
) -> list[str]:
    """Select the top-N optionable names ranked by 30-day IV percentile."""

    if iv_rank_lookup is None:
        return list(_STATIC_HIGH_IVR_NAMES[:size])

    eligible = [
        row for row in iv_rank_lookup if row.optionable and not row.has_corp_action_in_window
    ]
    eligible.sort(key=lambda r: r.iv_rank, reverse=True)
    if len(eligible) < MIN_UNIVERSE_SIZE:
        raise ValueError(
            f"sleeve D universe collapsed to {len(eligible)} names "
            f"(min={MIN_UNIVERSE_SIZE}); refusing to run sweep against a "
            "near-empty universe"
        )
    return [row.symbol for row in eligible[:size]]


def sleeve_d_thresholds() -> GateThresholds:
    """Return the §2.7 carve-out thresholds for sleeve D."""

    return GateThresholds(max_dd_ceiling=SLEEVE_D_MAX_DD_CEILING)


@dataclass(frozen=True)
class ShortPremiumEV:
    """Realistic per-trade EV for a short-premium structure."""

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


@dataclass(frozen=True)
class PromotionDecision:
    """Aggregate verdict on whether sleeve D is paper-ready."""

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

    ``perturbation_returns_by_row`` and ``regime_sharpes_by_row`` map a
    sweep params key to the gate-6 / gate-8 inputs respectively. They
    default to None, in which case those gates fail closed (the
    fail-closed rule from the prompt).
    """

    th = thresholds or sleeve_d_thresholds()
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
    "MIN_UNIVERSE_SIZE",
    "NOTIONAL_RISK_CAP",
    "SLEEVE_D_MAX_DD_CEILING",
    "IVRankRow",
    "PromotionDecision",
    "ShortPremiumEV",
    "build_param_grid",
    "build_universe",
    "check_promotion",
    "compute_short_premium_ev",
    "sleeve_d_thresholds",
]
