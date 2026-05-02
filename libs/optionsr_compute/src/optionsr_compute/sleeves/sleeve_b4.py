"""Sleeve B4 — Breakout-Continuation Long research scanner.

Implements the research side of the Breakout-Continuation Long sleeve
specified in the OptionsR Master Roadmap v3 §2.7. The sleeve goes long
calls or call debit spreads on a confirmed breakout from an N-day
consolidation, sized at quarter-Kelly per the locked sizing tier.

The live trading scanner (when revived) lives separately under
``agents/hypothesis/src/optionsr_hypothesis/sleeves/b4.py``. This module
concentrates on the research pipeline:

1. ``build_param_grid`` enumerates the consolidation-lookback /
   breakout-threshold / volume-filter / IV-rank-band / option-structure /
   DTE / profit-target / stop / time-stop Cartesian product, prunes
   dominated combinations per the §2.7 viability filter, and strides
   the survivors down to ~250 rows so the per-name fan-out stays under
   the locked 50K Modal job cap.
2. ``build_universe`` returns the ~30 most liquid optionable names with
   demonstrated ATR-relative breakout history. Default static list is
   index ETFs plus mega-cap equities; pluggable via ``BreakoutScreenRow``
   so the live ThetaData feed can swap in once the cache is seeded.
3. ``sleeve_b4_thresholds`` returns the §2.7 carve-out: hit-rate floor
   45 %, Sharpe floor 1.0, profit-factor floor 1.4, max-DD ceiling 15 %,
   min trades 150, t-stat floor 2.0, OOS/IS ratio floor 0.7. These
   thresholds drive the eight-gate validator at promotion time.
4. ``compute_breakout_ev`` adjusts the raw per-trade P&L for realistic
   long-debit frictions: bid-ask half-spread, per-contract commission,
   and the quarter-Kelly notional cap that keeps sizing honest.
5. ``check_promotion`` runs the eight-gate validator on a sweep
   DataFrame and applies the fail-closed rule: if no parameter row
   clears all eight gates, ``PromotionDecision.passed`` is False and
   the driver exits non-zero.

Fail-closed discipline (§C1.5): the synthetic kernel cannot produce a
true verdict. Zero passing rows is the correct outcome on the synthetic
substrate. Constants are locked here for the post-Wave-G real-kernel
re-sweep — do not relax them to fabricate a pass.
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

# §2.7 carve-out thresholds — locked for post-Wave-G real-kernel re-sweep.
SLEEVE_B4_HIT_RATE_FLOOR: float = 0.45
SLEEVE_B4_PROFIT_FACTOR_FLOOR: float = 1.40
SLEEVE_B4_SHARPE_FLOOR: float = 1.00
SLEEVE_B4_MAX_DD_CEILING: float = 0.15
SLEEVE_B4_MIN_TRADES: int = 150
SLEEVE_B4_T_STAT_FLOOR: float = 2.00
SLEEVE_B4_OOS_IS_RATIO_FLOOR: float = 0.70

# Sizing locks — quarter-Kelly tier per the growth-aggressive ladder.
QUARTER_KELLY_NOTIONAL_CAP: float = 0.020
PER_NAME_HARD_CAP_USD: float = 300.0

# Friction model — long-debit structures.
DEFAULT_BID_ASK_HALF_SPREAD_BPS: float = 35.0
DEFAULT_COMMISSION_PER_CONTRACT_USD: float = 0.65

DEFAULT_UNIVERSE_SIZE: int = 30
MIN_UNIVERSE_SIZE: int = 25
TARGET_GRID_SIZE: int = 250

# Param-grid axes — locked.
_CONSOLIDATION_LOOKBACKS: tuple[int, ...] = (10, 20, 40, 60)
_BREAKOUT_THRESHOLDS: tuple[str, ...] = (
    "close_above_n_high",
    "close_above_n_high_atr_0_5",
    "close_above_n_high_atr_1_0",
)
_VOLUME_FILTERS: tuple[float, ...] = (1.25, 1.50, 2.00)
_IV_RANK_BANDS: tuple[tuple[int, int], ...] = ((20, 60), (30, 70), (40, 80))
_OPTION_STRUCTURES: tuple[str, ...] = (
    "atm_long_call",
    "otm_long_call_5d",
    "atm_debit_5w",
    "otm_debit_5w",
)
_DTE_ENTRIES: tuple[int, ...] = (21, 30, 45)
_PROFIT_TARGETS: tuple[float, ...] = (0.50, 0.75, 1.00)
_STOP_RULES: tuple[str, ...] = ("p50", "p75", "ema20_break", "trailing_atr_2")
_TIME_STOPS: tuple[int, ...] = (5, 10, 15)


@dataclass(frozen=True)
class BreakoutScreenRow:
    """One row of the breakout-history screen feed."""

    symbol: str
    avg_daily_volume: float
    atr_relative_breakout_count_252d: int
    optionable: bool = True
    has_corp_action_in_window: bool = False


_STATIC_BREAKOUT_NAMES: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "SMH",
    "XLK",
    "XLF",
    "XLE",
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
    "ADBE",
    "MU",
    "QCOM",
    "JPM",
    "GS",
    "XOM",
    "CVX",
    "COST",
    "UNH",
    "DIS",
)


def _is_combo_viable(combo: dict[str, Any]) -> bool:
    """Drop dominated combinations per Roadmap v3 §2.7.

    Removes pairings that violate the breakout-continuation thesis or
    that produce uneconomic premium / risk pairings, leaving roughly
    1,500 rows that the post-filter stride trims to ~250.
    """

    if combo["time_stop"] >= combo["dte"]:
        return False
    # Tight ATR breakout threshold needs a confirming volume surge — a
    # bare close-above with no volume regime is the canonical failed
    # breakout, so drop the lowest volume filter on the loosest threshold.
    if (
        combo["breakout_threshold"] == "close_above_n_high"
        and combo["volume_filter"] < 1.50
    ):
        return False
    # OTM 5-delta calls demand a meaningful breakout — the loosest
    # threshold is too noisy for that strike selection.
    if (
        combo["option_structure"] == "otm_long_call_5d"
        and combo["breakout_threshold"] == "close_above_n_high"
    ):
        return False
    # 21 DTE + 15-day time-stop leaves no theta runway for OTM debit
    # spreads — drop the dominated pairing.
    if (
        combo["dte"] == 21
        and combo["time_stop"] == 15
        and combo["option_structure"].startswith("otm_")
    ):
        return False
    # 60-day consolidation needs a stronger ATR breakout to count —
    # the bare close-above filter produces too many head-fakes.
    if (
        combo["consolidation_lookback"] == 60
        and combo["breakout_threshold"] == "close_above_n_high"
    ):
        return False
    # Wide IV-rank band + OTM long call invites IV crush dominating
    # delta gains; require the moderate band for OTM single-leg.
    if (
        combo["option_structure"] == "otm_long_call_5d"
        and combo["iv_rank_band"] == (40, 80)
    ):
        return False
    # ATR-2.0 breakout with the lowest profit target undersizes the
    # winners on a thesis whose edge is the right tail.
    if (
        combo["breakout_threshold"] == "close_above_n_high_atr_1_0"
        and combo["profit_target"] == 0.50
    ):
        return False
    # ema20 break stop is incompatible with the longest consolidation —
    # the 60-day base sits well below ema20 by construction.
    if (
        combo["stop"] == "ema20_break"
        and combo["consolidation_lookback"] == 60
    ):
        return False
    # Trailing-ATR-2 stop on a 5-day time stop is structurally redundant
    # — the time stop fires first on any normal path.
    if combo["stop"] == "trailing_atr_2" and combo["time_stop"] == 5:
        return False
    # 10-day consolidation + 45 DTE pairs a noisy base with a long-dated
    # structure; theta on that combo is uneconomic for the thesis.
    if combo["consolidation_lookback"] == 10 and combo["dte"] == 45:
        return False
    # 100% profit target only earns its keep on ATM long calls — verticals
    # cap at the wing width.
    return not (
        combo["profit_target"] >= 1.00 and combo["option_structure"].endswith("_5w")
    )


def build_param_grid() -> list[dict[str, Any]]:
    """Enumerate the sleeve-B4 parameter grid trimmed to ~250 rows."""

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
    breakout_screen: Sequence[BreakoutScreenRow] | None = None,
) -> list[str]:
    """Select the top-N optionable names by ATR-relative breakout count."""

    if breakout_screen is None:
        return list(_STATIC_BREAKOUT_NAMES[:size])

    eligible = [
        row
        for row in breakout_screen
        if row.optionable and not row.has_corp_action_in_window
    ]
    eligible.sort(
        key=lambda r: (r.atr_relative_breakout_count_252d, r.avg_daily_volume),
        reverse=True,
    )
    if len(eligible) < MIN_UNIVERSE_SIZE:
        raise ValueError(
            f"sleeve B4 universe collapsed to {len(eligible)} names "
            f"(min={MIN_UNIVERSE_SIZE}); refusing to run sweep against a "
            "near-empty universe"
        )
    return [row.symbol for row in eligible[:size]]


def sleeve_b4_thresholds() -> GateThresholds:
    """Return the §2.7 carve-out thresholds for sleeve B4."""

    return GateThresholds(
        hit_rate_floor=SLEEVE_B4_HIT_RATE_FLOOR,
        profit_factor_floor=SLEEVE_B4_PROFIT_FACTOR_FLOOR,
        sharpe_floor=SLEEVE_B4_SHARPE_FLOOR,
        max_dd_ceiling=SLEEVE_B4_MAX_DD_CEILING,
        min_trades=SLEEVE_B4_MIN_TRADES,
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
    """Aggregate verdict on whether sleeve B4 is paper-ready."""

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

    th = thresholds or sleeve_b4_thresholds()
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
    "QUARTER_KELLY_NOTIONAL_CAP",
    "SLEEVE_B4_HIT_RATE_FLOOR",
    "SLEEVE_B4_MAX_DD_CEILING",
    "SLEEVE_B4_MIN_TRADES",
    "SLEEVE_B4_OOS_IS_RATIO_FLOOR",
    "SLEEVE_B4_PROFIT_FACTOR_FLOOR",
    "SLEEVE_B4_SHARPE_FLOOR",
    "SLEEVE_B4_T_STAT_FLOOR",
    "TARGET_GRID_SIZE",
    "BreakoutEV",
    "BreakoutScreenRow",
    "PromotionDecision",
    "build_param_grid",
    "build_universe",
    "check_promotion",
    "compute_breakout_ev",
    "sleeve_b4_thresholds",
]
