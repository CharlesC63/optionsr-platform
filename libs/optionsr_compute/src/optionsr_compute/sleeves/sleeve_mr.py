"""Sleeve MR — Mean-Reversion research scanner.

Builds the parameter grid, the range-bound universe, the sleeve-MR-specific
gate thresholds, and the post-sweep promotion check used by the
``optionsr_compute`` CLI when ``--sleeve MR`` is run. The live trading
scanner that fires inside the recommendation engine lives separately
under ``agents/hypothesis/src/optionsr_hypothesis/sleeves/mr.py`` — that
file is owned by the hypothesis agent and is NOT modified here.

This module concentrates on the research side of the pipeline:

1. ``build_param_grid`` enumerates the strategy * rsi_period * rsi_threshold
   * z_window * z_threshold * adx_max * iv_rank_band * dte * delta * exit
   grid minus the structurally invalid combinations per §3.6, leaving
   roughly ~280 viable rows.
2. ``build_universe`` returns the top-N range-bound optionable names ranked
   by inverted ADX (lower ADX = more range-bound). The ranking lookup is
   pluggable so the unit tests can pass a deterministic snapshot, and so
   the CLI can swap in a live ThetaData feed when the cache is seeded.
3. ``sleeve_mr_thresholds`` returns the §3.6 gate carve-out — max DD ceiling
   tightened to 15% (vs cross-sleeve 20%), Sharpe floor 1.0, hit-rate floor
   45%, profit factor 1.4, min trades 150. The carve-out reflects the
   tighter risk profile of long-premium mean-reversion in chop.
4. ``compute_long_premium_ev`` adjusts the raw per-trade P&L for realistic
   long-premium frictions: theta decay haircut, mid-mark slippage, and the
   2.0% notional risk cap that keeps Quarter-Kelly sizing honest under
   prolonged chop without snap-back.
5. ``check_promotion`` runs the 8-gate validator on a sweep DataFrame and
   applies the fail-closed rule: if no parameter row clears all eight
   gates, the function returns ``PromotionDecision(passed=False, ...)``
   and the CLI exits non-zero.

Distinct from B1 (dip-buy long-trend) and B3 (capitulation reversal):
sleeve MR explicitly REJECTS trending names via the ADX max gate and
the inverse-ADX universe ranker. A name with ADX > 25 cannot enter
the sweep universe; a parameter row whose adx_max threshold lets a
trending tape through is dropped by the §3.6 viability filter.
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

# §3.6 gate carve-outs — locked 2026-05-02 alongside the C1.1→C1.10 sweep.
SLEEVE_MR_MAX_DD_CEILING: float = 0.15
SLEEVE_MR_HIT_RATE_FLOOR: float = 0.45
SLEEVE_MR_PROFIT_FACTOR_FLOOR: float = 1.4
SLEEVE_MR_SHARPE_FLOOR: float = 1.0
SLEEVE_MR_MIN_TRADES: int = 150

# Sizing / friction constants — locked alongside the gate carve-outs.
NOTIONAL_RISK_CAP: float = 0.02
THETA_HAIRCUT_BPS: float = 18.0
SLIPPAGE_BPS: float = 8.0

# Universe sizing — explicit range-bound restriction is what distinguishes
# this sleeve from B1/B3. Names with ADX > 25 over the lookback are filtered
# out at the universe level; the param grid further filters at the per-row
# level via the ``adx_max`` parameter.
DEFAULT_UNIVERSE_SIZE: int = 30
MIN_UNIVERSE_SIZE: int = 25
MAX_UNIVERSE_ADX: float = 25.0


# Cartesian dimensions — the param grid is the cross-product of these
# tuples, then pruned by ``_is_combo_viable`` against §3.6 priors.
_STRATEGIES: tuple[str, ...] = (
    "long_put",
    "long_call",
    "put_debit_spread_5w",
    "call_debit_spread_5w",
)
_RSI_PERIODS: tuple[int, ...] = (2, 14)
_RSI_THRESHOLDS: tuple[tuple[float, float], ...] = (
    (35.0, 65.0),
    (30.0, 70.0),
    (25.0, 75.0),
)
_Z_WINDOWS: tuple[int, ...] = (20, 50)
_Z_THRESHOLDS: tuple[float, ...] = (2.0, 2.5)
_ADX_MAX_GATES: tuple[float, ...] = (20.0, 25.0)
_IV_RANK_BANDS: tuple[str, ...] = ("low", "mid", "high")
_DTE_ENTRIES: tuple[int, ...] = (14, 30)
_DELTAS: tuple[float, ...] = (0.40, 0.50)
_EXIT_RULES: tuple[str, ...] = ("vwap_snapback", "time_stop_5d", "profit_50pct")


def _is_combo_viable(combo: dict[str, Any]) -> bool:
    """Drop combinations that are dead on arrival per §3.6.

    Structural priors:
      a) ADX max gate must be ≤ 25 (anything else lets a trend through —
         that's B1/B3 territory, not MR).
      b) Long-premium long_put / long_call: 0.50 delta is canonical; 0.40
         delta paired with 14 DTE is uneconomic (theta burns the premium
         before snap-back triggers).
      c) Debit spreads: 0.50 delta only at 30 DTE (5-wide spread at 14 DTE
         + ATM is a coin flip).
      d) RSI(2) is a Connors-style fast extreme — pair only with the
         tightest 25/75 thresholds; loosening defeats the signal.
      e) RSI(14) is the classical extreme — pair with the canonical 30/70;
         the tight 25/75 is too rare to hit min-sample.
      f) Z-window 20 pairs with z_threshold 2.0 (short window needs the
         classical 2-sigma gate); z-window 50 pairs with 2.5 (longer
         window means more reversion already priced — need a steeper
         deviation).
      g) IV rank band high (>60) excludes long_put / long_call — long
         premium at high IVR is a fade, not a buy. High IVR routes to
         the debit-spread structures only.
      h) IV rank band low (<30) excludes debit spreads — IVR floor too
         low to give the spread a meaningful credit-pickup if it goes
         against you. Low IVR routes to outright long premium.
      i) Exit ``vwap_snapback`` only with z_window 20 (snap-back is a
         short-window-mean concept; long-window mean is too slow).
      j) Exit ``time_stop_5d`` excludes 30 DTE entries (5-day stop on
         a 30-day option discards 25 days of theta runway — uneconomic).
      k) Exit ``profit_50pct`` only on the spread structures (outright
         long premium snap-back is captured by vwap_snapback; partial
         take on outright is structurally inferior to a full snap exit).
    """

    # (a) ADX max gate ceiling — the structural distinguishing rule.
    if combo["adx_max"] > MAX_UNIVERSE_ADX:
        return False
    # (b) Outright long premium: 0.40 + 14 DTE is uneconomic.
    if (
        combo["strategy"] in ("long_put", "long_call")
        and combo["delta"] == 0.40
        and combo["dte"] == 14
    ):
        return False
    # (c) Debit spreads: 0.50 delta only at 30 DTE.
    if (
        combo["strategy"] in ("put_debit_spread_5w", "call_debit_spread_5w")
        and combo["delta"] == 0.50
        and combo["dte"] != 30
    ):
        return False
    # (d) RSI(2) only with tight 25/75 thresholds.
    rsi_low, rsi_high = combo["rsi_thresholds"]
    if combo["rsi_period"] == 2 and (rsi_low != 25.0 or rsi_high != 75.0):
        return False
    # (e) RSI(14) only with canonical 30/70 thresholds.
    if combo["rsi_period"] == 14 and (rsi_low != 30.0 or rsi_high != 70.0):
        return False
    # (f) z_window/z_threshold pairing.
    if combo["z_window"] == 20 and combo["z_threshold"] != 2.0:
        return False
    if combo["z_window"] == 50 and combo["z_threshold"] != 2.5:
        return False
    # (g) High IVR routes to spreads.
    if combo["iv_rank_band"] == "high" and combo["strategy"] in ("long_put", "long_call"):
        return False
    # (h) Low IVR routes to outright long premium.
    if combo["iv_rank_band"] == "low" and combo["strategy"] in (
        "put_debit_spread_5w",
        "call_debit_spread_5w",
    ):
        return False
    # (i) vwap_snapback exit — short z-window only.
    if combo["exit_rule"] == "vwap_snapback" and combo["z_window"] != 20:
        return False
    # (j) time_stop_5d — short DTE only.
    if combo["exit_rule"] == "time_stop_5d" and combo["dte"] == 30:
        return False
    # (k) profit_50pct — spreads only.
    return not (
        combo["exit_rule"] == "profit_50pct"
        and combo["strategy"] in ("long_put", "long_call")
    )


def build_param_grid() -> list[dict[str, Any]]:
    """Enumerate the sleeve-MR parameter grid (~280 viable rows)."""

    rows: list[dict[str, Any]] = []
    iter_args = itertools.product(
        _STRATEGIES,
        _RSI_PERIODS,
        _RSI_THRESHOLDS,
        _Z_WINDOWS,
        _Z_THRESHOLDS,
        _ADX_MAX_GATES,
        _IV_RANK_BANDS,
        _DTE_ENTRIES,
        _DELTAS,
        _EXIT_RULES,
    )
    for combo in iter_args:
        row = {
            "strategy": combo[0],
            "rsi_period": combo[1],
            "rsi_thresholds": combo[2],
            "z_window": combo[3],
            "z_threshold": combo[4],
            "adx_max": combo[5],
            "iv_rank_band": combo[6],
            "dte": combo[7],
            "delta": combo[8],
            "exit_rule": combo[9],
        }
        if _is_combo_viable(row):
            # JSON-encode the rsi_thresholds tuple to a list for hashability
            # under DataFrame.groupby("params") later in check_promotion.
            row_out = dict(row)
            row_out["rsi_thresholds"] = list(combo[2])
            rows.append(row_out)
    return rows


# Static fallback range-bound list. Order = inverted ADX rank (most
# range-bound first). When live ThetaData IV-rank / ADX feed seeds the
# universe via :func:`build_universe`, this static list is unused.
_STATIC_RANGE_BOUND_NAMES: tuple[str, ...] = (
    "KO",
    "PEP",
    "PG",
    "JNJ",
    "WMT",
    "MCD",
    "MO",
    "T",
    "VZ",
    "DUK",
    "SO",
    "NEE",
    "XEL",
    "ED",
    "AEP",
    "CL",
    "KMB",
    "GIS",
    "K",
    "HSY",
    "SBUX",
    "MDLZ",
    "ADM",
    "TGT",
    "COST",
    "LOW",
    "HD",
    "TJX",
    "ROST",
    "DG",
    "DLTR",
    "AZO",
    "ORLY",
    "WBA",
    "CVS",
    "UNH",
    "ABBV",
    "BMY",
    "PFE",
    "MRK",
)


@dataclass(frozen=True)
class RangeBoundRow:
    """One row of the range-bound universe lookup feed."""

    symbol: str
    adx_value: float
    optionable: bool = True
    has_corp_action_in_window: bool = False
    iv_rank: float = 50.0


def build_universe(
    *,
    size: int = DEFAULT_UNIVERSE_SIZE,
    adx_lookup: Sequence[RangeBoundRow] | None = None,
) -> list[str]:
    """Select the top-N optionable range-bound names ranked by inverted ADX.

    Range-bound = ADX over the lookback below ``MAX_UNIVERSE_ADX``. Names
    above the cap are filtered out at the universe level — the explicit
    rejection of trending tape is what distinguishes this sleeve from
    B1 (dip-buy uptrend) and B3 (capitulation reversal).
    """

    if adx_lookup is None:
        return list(_STATIC_RANGE_BOUND_NAMES[:size])

    eligible = [
        row
        for row in adx_lookup
        if row.optionable
        and not row.has_corp_action_in_window
        and row.adx_value <= MAX_UNIVERSE_ADX
    ]
    eligible.sort(key=lambda r: r.adx_value)
    if len(eligible) < MIN_UNIVERSE_SIZE:
        raise ValueError(
            f"sleeve MR universe collapsed to {len(eligible)} names "
            f"(min={MIN_UNIVERSE_SIZE}); refusing to run sweep against a "
            "near-empty range-bound universe — check ADX feed and corp-action "
            "exclusion window."
        )
    return [row.symbol for row in eligible[:size]]


def sleeve_mr_thresholds() -> GateThresholds:
    """Return the §3.6 carve-out thresholds for sleeve MR."""

    return GateThresholds(
        max_dd_ceiling=SLEEVE_MR_MAX_DD_CEILING,
        hit_rate_floor=SLEEVE_MR_HIT_RATE_FLOOR,
        profit_factor_floor=SLEEVE_MR_PROFIT_FACTOR_FLOOR,
        sharpe_floor=SLEEVE_MR_SHARPE_FLOOR,
        min_trades=SLEEVE_MR_MIN_TRADES,
    )


@dataclass(frozen=True)
class LongPremiumEV:
    """Realistic per-trade EV for a long-premium mean-reversion structure."""

    raw_pnl: float
    expected_max_loss: float
    win_probability: float
    theta_haircut_bps: float = THETA_HAIRCUT_BPS
    slippage_bps: float = SLIPPAGE_BPS

    def expected_value(self) -> float:
        """Return EV in P&L units, after theta-decay and slippage haircuts."""

        haircut_factor = (self.theta_haircut_bps + self.slippage_bps) / 10_000.0
        haircut = abs(self.raw_pnl) * haircut_factor
        win_leg = (self.raw_pnl - haircut) * self.win_probability
        loss_leg = -self.expected_max_loss * (1.0 - self.win_probability)
        return win_leg + loss_leg


def compute_long_premium_ev(
    *,
    raw_pnl: float,
    expected_max_loss: float,
    win_probability: float,
    notional_at_risk: float,
    bankroll: float,
) -> LongPremiumEV:
    """Build a :class:`LongPremiumEV`, enforcing the 2.0% notional cap."""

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
    return LongPremiumEV(
        raw_pnl=raw_pnl,
        expected_max_loss=expected_max_loss,
        win_probability=win_probability,
    )


@dataclass(frozen=True)
class PromotionDecision:
    """Aggregate verdict on whether sleeve MR is paper-ready."""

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


def _aggregate_returns_for_row(sweep_df: pd.DataFrame, row_key: str) -> pd.Series:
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

    th = thresholds or sleeve_mr_thresholds()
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
    "DEFAULT_UNIVERSE_SIZE",
    "MAX_UNIVERSE_ADX",
    "MIN_UNIVERSE_SIZE",
    "NOTIONAL_RISK_CAP",
    "SLEEVE_MR_HIT_RATE_FLOOR",
    "SLEEVE_MR_MAX_DD_CEILING",
    "SLEEVE_MR_MIN_TRADES",
    "SLEEVE_MR_PROFIT_FACTOR_FLOOR",
    "SLEEVE_MR_SHARPE_FLOOR",
    "SLIPPAGE_BPS",
    "THETA_HAIRCUT_BPS",
    "LongPremiumEV",
    "PromotionDecision",
    "RangeBoundRow",
    "build_param_grid",
    "build_universe",
    "check_promotion",
    "compute_long_premium_ev",
    "sleeve_mr_thresholds",
]
