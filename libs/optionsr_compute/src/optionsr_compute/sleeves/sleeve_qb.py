"""Sleeve QB — Quality Breakout walk-forward research scanner.

Implements the research side of the Quality Breakout sleeve specified in
the OptionsR Master Roadmap v3 §2.7 / §3.6 / §C1.1-§C1.10. The sleeve
goes long calls or call debit spreads on confirmed breakouts from an
N-day consolidation in **fundamentally-filtered** large-cap optionable
equities, sized at quarter-Kelly per the locked sizing tier.

Differs from B4 (raw breakout-continuation long) by adding a
fundamental-quality screen on the universe and a quality-tier axis on
the parameter grid. The hypothesis under test is that the quality
filter compresses false-breakout incidence and improves
out-of-sample / in-sample Sharpe robustness relative to the B4
unfiltered universe.

Quality screen (per §3.6):

- Free-cash-flow margin above a tier-specific floor.
- Net debt / EBITDA below a tier-specific ceiling.
- Trailing return on invested capital above a tier-specific floor.
- YoY EPS-growth stability — standard deviation of trailing-eight
  quarter YoY EPS growth below a tier-specific ceiling.

The live trading scanner (when revived) lives separately under
``agents/hypothesis/src/optionsr_hypothesis/sleeves/qb.py``. That module
is the legacy Quick-Bearish mean-reversion scanner — the Master
Roadmap rebrand of QB to Quality-Breakout supersedes it for the
research pipeline. This module concentrates on the research pipeline:

1. ``build_param_grid`` enumerates the consolidation-lookback /
   breakout-threshold / volume-filter / IV-rank-band / option-structure /
   DTE / profit-target / stop / time-stop / quality-tier Cartesian
   product, prunes dominated combinations per the §2.7 viability
   filter, and strides the survivors to ~230 rows so the per-name
   fan-out stays under the locked 50K Modal job cap.
2. ``build_universe`` returns the ~30 most liquid optionable names
   that pass both technical breakout-history screen *and* the
   fundamental-quality screen. Default static list is large-cap
   equities with demonstrated quality + breakout history; pluggable
   via ``QualityScreenRow`` so the live ThetaData + fundamentals feed
   can swap in once the cache is seeded.
3. ``sleeve_qb_thresholds`` returns the §2.7 carve-out: hit-rate floor
   45 %, Sharpe floor 1.0, profit-factor floor 1.4, max-DD ceiling
   15 %, min trades 150, t-stat floor 2.0, OOS/IS ratio floor 0.7.
4. ``compute_breakout_ev`` adjusts raw per-trade P&L for realistic
   long-debit frictions and enforces the quarter-Kelly notional cap.
5. ``check_promotion`` runs the eight-gate validator on a sweep
   DataFrame and applies the fail-closed rule: if no parameter row
   clears all eight gates, ``PromotionDecision.passed`` is False.

Fail-closed discipline (§C1.5): the synthetic kernel cannot produce a
true verdict. Zero passing rows is the correct outcome on the
synthetic substrate. Constants are locked here for the post-Wave-G
real-kernel re-sweep — do not relax them to fabricate a pass.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import pandas as pd

from optionsr_compute.eight_gate import (
    GateResult,
    GateThresholds,
    evaluate,
)

# §2.7 carve-out thresholds — locked for post-Wave-G real-kernel re-sweep.
SLEEVE_QB_HIT_RATE_FLOOR: Final[float] = 0.45
SLEEVE_QB_PROFIT_FACTOR_FLOOR: Final[float] = 1.40
SLEEVE_QB_SHARPE_FLOOR: Final[float] = 1.00
SLEEVE_QB_MAX_DD_CEILING: Final[float] = 0.15
SLEEVE_QB_MIN_TRADES: Final[int] = 150
SLEEVE_QB_T_STAT_FLOOR: Final[float] = 2.00
SLEEVE_QB_OOS_IS_RATIO_FLOOR: Final[float] = 0.70

# Sizing locks — quarter-Kelly tier per the growth-aggressive ladder.
QUARTER_KELLY_NOTIONAL_CAP: Final[float] = 0.020
PER_NAME_HARD_CAP_USD: Final[float] = 300.0

# Friction model — long-debit structures.
DEFAULT_BID_ASK_HALF_SPREAD_BPS: Final[float] = 35.0
DEFAULT_COMMISSION_PER_CONTRACT_USD: Final[float] = 0.65

DEFAULT_UNIVERSE_SIZE: Final[int] = 30
MIN_UNIVERSE_SIZE: Final[int] = 25
TARGET_GRID_SIZE: Final[int] = 230

# Quality-tier thresholds — three discrete tiers that the param grid
# studies as a research axis. "strict" is the conservative anchor;
# "moderate" is the production prior; "lenient" is the comparison floor
# that approximates the B4 unfiltered universe.
QUALITY_TIERS: Final[tuple[str, ...]] = ("strict", "moderate", "lenient")

QUALITY_FCF_MARGIN_FLOORS: Final[Mapping[str, float]] = {
    "strict": 0.18,
    "moderate": 0.12,
    "lenient": 0.06,
}
QUALITY_NET_DEBT_TO_EBITDA_CEILINGS: Final[Mapping[str, float]] = {
    "strict": 1.0,
    "moderate": 2.0,
    "lenient": 3.5,
}
QUALITY_ROIC_FLOORS: Final[Mapping[str, float]] = {
    "strict": 0.18,
    "moderate": 0.12,
    "lenient": 0.08,
}
QUALITY_EPS_STABILITY_CEILINGS: Final[Mapping[str, float]] = {
    "strict": 0.20,
    "moderate": 0.35,
    "lenient": 0.60,
}

# Param-grid axes — locked. Mirrors B4 with the quality-tier axis added
# and the consolidation lookback / DTE menus tightened by one rung each
# so the Cartesian-product fan-out stays inside the 50K Modal cap.
_CONSOLIDATION_LOOKBACKS: Final[tuple[int, ...]] = (20, 40, 60)
_BREAKOUT_THRESHOLDS: Final[tuple[str, ...]] = (
    "close_above_n_high",
    "close_above_n_high_atr_0_5",
    "close_above_n_high_atr_1_0",
)
_VOLUME_FILTERS: Final[tuple[float, ...]] = (1.25, 1.50, 2.00)
_IV_RANK_BANDS: Final[tuple[tuple[int, int], ...]] = (
    (20, 60),
    (30, 70),
    (40, 80),
)
_OPTION_STRUCTURES: Final[tuple[str, ...]] = (
    "atm_long_call",
    "otm_long_call_5d",
    "atm_debit_5w",
    "otm_debit_5w",
)
_DTE_ENTRIES: Final[tuple[int, ...]] = (30, 45)
_PROFIT_TARGETS: Final[tuple[float, ...]] = (0.50, 0.75, 1.00)
_STOP_RULES: Final[tuple[str, ...]] = (
    "p50",
    "p75",
    "ema20_break",
    "trailing_atr_2",
)
_TIME_STOPS: Final[tuple[int, ...]] = (5, 10, 15)


@dataclass(frozen=True)
class QualityScreenRow:
    """One row of the combined breakout-history + fundamentals screen."""

    symbol: str
    avg_daily_volume: float
    atr_relative_breakout_count_252d: int
    fcf_margin: float
    net_debt_to_ebitda: float
    roic: float
    eps_stability: float
    optionable: bool = True
    has_corp_action_in_window: bool = False


# Static QB universe — large-cap optionable names that pass the
# moderate quality tier as of the 2026-05-02 research date. Pluggable
# via the ``screen`` argument once the live fundamentals feed lands.
_STATIC_QB_NAMES: Final[tuple[str, ...]] = (
    "AAPL",
    "MSFT",
    "GOOGL",
    "META",
    "NVDA",
    "AVGO",
    "ADBE",
    "CRM",
    "ORCL",
    "ACN",
    "INTU",
    "NOW",
    "AMAT",
    "LRCX",
    "KLAC",
    "TXN",
    "QCOM",
    "CSCO",
    "ANET",
    "PANW",
    "V",
    "MA",
    "JPM",
    "BLK",
    "GS",
    "COST",
    "WMT",
    "HD",
    "LIN",
    "UNH",
)


def quality_passes(
    *,
    fcf_margin: float,
    net_debt_to_ebitda: float,
    roic: float,
    eps_stability: float,
    tier: str,
) -> bool:
    """Return True when the four quality metrics clear the tier thresholds.

    ``eps_stability`` is the standard deviation of trailing-eight
    quarter YoY EPS growth — *lower* is better, so the tier ceiling is
    inclusive on the upper bound. The other three metrics must clear
    their respective floors.
    """

    if tier not in QUALITY_TIERS:
        raise ValueError(f"unknown quality tier: {tier!r}")
    return (
        fcf_margin >= QUALITY_FCF_MARGIN_FLOORS[tier]
        and net_debt_to_ebitda <= QUALITY_NET_DEBT_TO_EBITDA_CEILINGS[tier]
        and roic >= QUALITY_ROIC_FLOORS[tier]
        and eps_stability <= QUALITY_EPS_STABILITY_CEILINGS[tier]
    )


def _is_combo_viable(combo: dict[str, Any]) -> bool:
    """Drop dominated combinations per Roadmap v3 §2.7.

    Mirrors the B4 viability filter and adds quality-tier-aware
    pruning so the strict tier is paired only with the breakout
    thresholds that earn its narrow universe, and the lenient tier is
    paired only with structures whose edge benefits from a wider book.
    """

    if combo["time_stop"] >= combo["dte"]:
        return False
    if combo["breakout_threshold"] == "close_above_n_high" and combo["volume_filter"] < 1.50:
        return False
    if (
        combo["option_structure"] == "otm_long_call_5d"
        and combo["breakout_threshold"] == "close_above_n_high"
    ):
        return False
    if (
        combo["consolidation_lookback"] == 60
        and combo["breakout_threshold"] == "close_above_n_high"
    ):
        return False
    if combo["option_structure"] == "otm_long_call_5d" and combo["iv_rank_band"] == (40, 80):
        return False
    if (
        combo["breakout_threshold"] == "close_above_n_high_atr_1_0"
        and combo["profit_target"] == 0.50
    ):
        return False
    if combo["stop"] == "ema20_break" and combo["consolidation_lookback"] == 60:
        return False
    if combo["stop"] == "trailing_atr_2" and combo["time_stop"] == 5:
        return False
    # Strict-tier universe is too narrow to absorb the loosest
    # breakout-threshold + lowest-volume pairing without firing on
    # noise; require the ATR-confirmed breakout for strict.
    if combo["quality_tier"] == "strict" and combo["breakout_threshold"] == "close_above_n_high":
        return False
    # Lenient tier degenerates to the B4 unfiltered prior when paired
    # with the most demanding ATR-1.0 threshold — the comparison value
    # of running QB-lenient at that threshold is captured by the B4
    # sweep, so prune to keep the QB grid focused on incremental
    # quality-vs-breakout strictness.
    if (
        combo["quality_tier"] == "lenient"
        and combo["breakout_threshold"] == "close_above_n_high_atr_1_0"
    ):
        return False
    # 100% profit target only earns its keep on ATM long calls — verticals
    # cap at the wing width.
    return not (combo["profit_target"] >= 1.00 and combo["option_structure"].endswith("_5w"))


def build_param_grid() -> list[dict[str, Any]]:
    """Enumerate the sleeve-QB parameter grid trimmed to ~230 rows."""

    rows: list[dict[str, Any]] = []
    for combo in itertools.product(
        _CONSOLIDATION_LOOKBACKS,
        _BREAKOUT_THRESHOLDS,
        _VOLUME_FILTERS,
        _IV_RANK_BANDS,
        _OPTION_STRUCTURES,
        _DTE_ENTRIES,
        _PROFIT_TARGETS,
        _STOP_RULES,
        _TIME_STOPS,
        QUALITY_TIERS,
    ):
        row = {
            "consolidation_lookback": combo[0],
            "breakout_threshold": combo[1],
            "volume_filter": combo[2],
            "iv_rank_band": combo[3],
            "option_structure": combo[4],
            "dte": combo[5],
            "profit_target": combo[6],
            "stop": combo[7],
            "time_stop": combo[8],
            "quality_tier": combo[9],
        }
        if _is_combo_viable(row):
            rows.append(row)

    if len(rows) > TARGET_GRID_SIZE:  # pragma: no branch -- raw grid always > target
        stride = max(1, len(rows) // TARGET_GRID_SIZE)
        rows = rows[::stride][:TARGET_GRID_SIZE]
    return rows


def build_universe(
    *,
    size: int = DEFAULT_UNIVERSE_SIZE,
    quality_screen: Sequence[QualityScreenRow] | None = None,
    tier: str = "moderate",
) -> list[str]:
    """Select the top-N optionable names that pass the quality screen.

    When ``quality_screen`` is None, returns the static QB universe as
    a self-contained default. When supplied, eligible rows must clear
    both the technical breakout-history screen *and* the
    fundamental-quality screen at the requested tier.
    """

    if quality_screen is None:
        return list(_STATIC_QB_NAMES[:size])

    if tier not in QUALITY_TIERS:
        raise ValueError(f"unknown quality tier: {tier!r}")

    eligible = [
        row
        for row in quality_screen
        if row.optionable
        and not row.has_corp_action_in_window
        and quality_passes(
            fcf_margin=row.fcf_margin,
            net_debt_to_ebitda=row.net_debt_to_ebitda,
            roic=row.roic,
            eps_stability=row.eps_stability,
            tier=tier,
        )
    ]
    eligible.sort(
        key=lambda r: (r.atr_relative_breakout_count_252d, r.avg_daily_volume),
        reverse=True,
    )
    if len(eligible) < MIN_UNIVERSE_SIZE:
        raise ValueError(
            f"sleeve QB universe collapsed to {len(eligible)} names "
            f"(min={MIN_UNIVERSE_SIZE}); refusing to run sweep against a "
            "near-empty universe"
        )
    return [row.symbol for row in eligible[:size]]


def sleeve_qb_thresholds() -> GateThresholds:
    """Return the §2.7 carve-out thresholds for sleeve QB."""

    return GateThresholds(
        hit_rate_floor=SLEEVE_QB_HIT_RATE_FLOOR,
        profit_factor_floor=SLEEVE_QB_PROFIT_FACTOR_FLOOR,
        sharpe_floor=SLEEVE_QB_SHARPE_FLOOR,
        max_dd_ceiling=SLEEVE_QB_MAX_DD_CEILING,
        min_trades=SLEEVE_QB_MIN_TRADES,
    )


@dataclass(frozen=True)
class BreakoutEV:
    """Realistic per-trade EV for a long-debit breakout structure."""

    raw_pnl: float
    win_probability: float
    bid_ask_half_spread_bps: float = DEFAULT_BID_ASK_HALF_SPREAD_BPS
    commission_per_contract_usd: float = DEFAULT_COMMISSION_PER_CONTRACT_USD
    contracts: int = 1
    notional_per_contract: float = 100.0

    def expected_value(self) -> float:
        """Return EV in dollars, after spread + commission frictions."""

        gross_notional = float(self.contracts) * float(self.notional_per_contract)
        spread_cost = gross_notional * (self.bid_ask_half_spread_bps / 10_000.0) * 2.0
        commission_cost = float(self.contracts) * float(self.commission_per_contract_usd) * 2.0
        win_leg = (self.raw_pnl - spread_cost - commission_cost) * self.win_probability
        loss_leg = -(gross_notional + spread_cost + commission_cost) * (1.0 - self.win_probability)
        return win_leg + loss_leg


def compute_breakout_ev(
    *,
    raw_pnl: float,
    win_probability: float,
    notional_at_risk: float,
    bankroll: float,
    contracts: int = 1,
    notional_per_contract: float = 100.0,
    bid_ask_half_spread_bps: float = DEFAULT_BID_ASK_HALF_SPREAD_BPS,
    commission_per_contract_usd: float = DEFAULT_COMMISSION_PER_CONTRACT_USD,
) -> BreakoutEV:
    """Build a :class:`BreakoutEV`, enforcing the quarter-Kelly notional cap."""

    if bankroll <= 0:
        raise ValueError(f"bankroll must be positive (got {bankroll})")
    if notional_at_risk / bankroll > QUARTER_KELLY_NOTIONAL_CAP:
        raise ValueError(
            f"notional at risk {notional_at_risk:.2f} exceeds "
            f"{QUARTER_KELLY_NOTIONAL_CAP * 100:.2f}% of bankroll {bankroll:.2f}; "
            "reject trade"
        )
    if notional_at_risk > PER_NAME_HARD_CAP_USD:
        raise ValueError(
            f"notional at risk {notional_at_risk:.2f} exceeds per-name hard cap "
            f"{PER_NAME_HARD_CAP_USD:.2f}; reject trade"
        )
    if not (0.0 <= win_probability <= 1.0):
        raise ValueError(f"win_probability out of range: {win_probability}")
    return BreakoutEV(
        raw_pnl=raw_pnl,
        win_probability=win_probability,
        bid_ask_half_spread_bps=bid_ask_half_spread_bps,
        commission_per_contract_usd=commission_per_contract_usd,
        contracts=contracts,
        notional_per_contract=notional_per_contract,
    )


@dataclass(frozen=True)
class PromotionDecision:
    """Aggregate verdict on whether sleeve QB is paper-ready."""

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


def _safe_sharpe(returns: pd.Series) -> float:
    if returns.empty:
        return 0.0
    std = float(returns.std(ddof=1))
    if std == 0.0:
        return 0.0
    return float(returns.mean()) / std


def _regime_sharpes_for_row(sweep_df: pd.DataFrame, row_key: str) -> dict[str, float]:
    sub = sweep_df[sweep_df["params"] == row_key]
    if sub.empty:
        return {}
    return {
        f"fold_{i}": _safe_sharpe(group["pnl"].astype(float))
        for i, (_, group) in enumerate(sub.groupby("fold_start"))
    }


def check_promotion(
    sweep_df: pd.DataFrame,
    *,
    thresholds: GateThresholds | None = None,
    perturbation_returns_by_row: Mapping[str, Sequence[float]] | None = None,
    regime_sharpes_by_row: Mapping[str, Mapping[str, float]] | None = None,
) -> PromotionDecision:
    """Run the eight-gate validator over each parameter row.

    Fail-closed: when no row clears all eight gates the decision returns
    ``passed=False`` and the driver script exits non-zero.
    """

    th = thresholds or sleeve_qb_thresholds()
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
        regimes = (
            regime_sharpes_by_row.get(params_key)
            if regime_sharpes_by_row
            else _regime_sharpes_for_row(sweep_df, params_key)
        )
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
    if best_row_key is None:  # pragma: no cover -- unreachable: empty-df early return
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
    "DEFAULT_BID_ASK_HALF_SPREAD_BPS",
    "DEFAULT_COMMISSION_PER_CONTRACT_USD",
    "DEFAULT_UNIVERSE_SIZE",
    "MIN_UNIVERSE_SIZE",
    "PER_NAME_HARD_CAP_USD",
    "QUALITY_EPS_STABILITY_CEILINGS",
    "QUALITY_FCF_MARGIN_FLOORS",
    "QUALITY_NET_DEBT_TO_EBITDA_CEILINGS",
    "QUALITY_ROIC_FLOORS",
    "QUALITY_TIERS",
    "QUARTER_KELLY_NOTIONAL_CAP",
    "SLEEVE_QB_HIT_RATE_FLOOR",
    "SLEEVE_QB_MAX_DD_CEILING",
    "SLEEVE_QB_MIN_TRADES",
    "SLEEVE_QB_OOS_IS_RATIO_FLOOR",
    "SLEEVE_QB_PROFIT_FACTOR_FLOOR",
    "SLEEVE_QB_SHARPE_FLOOR",
    "SLEEVE_QB_T_STAT_FLOOR",
    "TARGET_GRID_SIZE",
    "BreakoutEV",
    "PromotionDecision",
    "QualityScreenRow",
    "build_param_grid",
    "build_universe",
    "check_promotion",
    "compute_breakout_ev",
    "quality_passes",
    "sleeve_qb_thresholds",
]
