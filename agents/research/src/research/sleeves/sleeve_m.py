"""Sleeve M — Macro long-vol overlay (TAIL HEDGE).

Sleeve M is the **insurance** leg of the OptionsR book. It buys long
volatility and short-equity convexity (long VIX calls, long VXX
calls, long SPY/SPX puts, put debit spreads) and is **allowed to run
negative-EV in calm regimes** — that is the cost of insurance. The
sleeve only wins on its own merits when the rest of the book is being
hurt the most. Per the Master Roadmap §2.7 carve-out, the standard
8-gate filter (positive EV, Sharpe >= 1.0, MaxDD <= 15%) is structurally
unfit. The Sleeve-M-specific filter substitutes
:mod:`research.gates.tail_hedge_effectiveness` for the EV gate and
relaxes the others (no Sharpe floor, no MaxDD ceiling, lower hit/PF/sample
thresholds — see :func:`sleeve_m_thresholds`).

Param-grid mechanics (C1.2)
---------------------------

Six structures x ~30 grid cells per structure ≈ 180 parameter sets,
covering:

* OTM-band (0.10-0.30, locked floor/ceiling)
* DTE band (15-90 days)
* Profit-take (50% / 100% / 200% of premium)
* Time-stop (calendar days)
* Regime trigger combo (VIX inversion / credit / RV / composite)
* Profit-lock thresholds for the cheap-OTM tail call branch

Walk-forward folds (C1.3) match the rest of Wave-C: 5 rolling folds
covering 2021-01-01 through 2025-10-01. Universe is 6 instruments.

Synthetic substrate
-------------------

The current backtest kernel is a deterministic synthetic
(``kernel_version=0.0.1-synthetic``); fail-closed is the **expected**
outcome. The driver still exercises the full pipeline so the
substrate is verifiable end to end before the Wave-C real-kernel
wiring lands.
"""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Final

import numpy as np
import pandas as pd

from research.data.macro_regime_loader import (
    CREDIT_SPREAD_BREACH_BPS,
    KERNEL_VERSION,
    REGIME_INVERSION_THRESHOLD,
)
from research.gates.tail_hedge_effectiveness import (
    MIN_TAIL_SAMPLES,
    SLEEVE_M_ANNUAL_COST_CAP,
    TAIL_DECILE_HIT_FLOOR,
    TailHedgeGateResult,
    annualised_cost_from_premium,
    degrade_to_fail,
    evaluate_tail_hedge,
)

# Locked OTM band (task brief).
OTM_BAND_FLOOR: Final[float] = 0.10
OTM_BAND_CEILING: Final[float] = 0.30


# C1.1 universe — 6 instruments.
SLEEVE_M_UNIVERSE: Final[tuple[str, ...]] = (
    "VIX_CALL",
    "VXX_CALL",
    "SPY_PUT",
    "SPX_PUT",
    "SPY_PUT_DEBIT_SPREAD",
    "VXX_CALL_DEBIT_SPREAD",
)


# C1.3 walk-forward folds (rolling; same window as B1).
SLEEVE_M_FOLDS: Final[tuple[tuple[str, str], ...]] = (
    ("2021-01-01", "2024-01-01"),
    ("2024-01-01", "2025-01-01"),
    ("2025-01-01", "2025-04-01"),
    ("2025-04-01", "2025-07-01"),
    ("2025-07-01", "2025-10-01"),
)


# Sleeve M relaxed gate thresholds.
@dataclass(frozen=True)
class SleeveMThresholds:
    """Sleeve-M-tier thresholds. The standard EV / Sharpe / DD gates are NA."""

    sharpe_floor: float = 0.0  # NOT required — long-vol runs negative-Sharpe in calm
    sample_floor: int = 80
    hit_rate_floor: float = 0.10  # most tail bets expire worthless
    profit_factor_floor: float = 1.0  # the 10% that hit must pay the rest
    oos_is_ratio_floor: float = 0.5
    annual_cost_cap: float = SLEEVE_M_ANNUAL_COST_CAP
    tail_decile_hit_floor: float = TAIL_DECILE_HIT_FLOOR
    min_tail_samples: int = MIN_TAIL_SAMPLES


def sleeve_m_thresholds() -> SleeveMThresholds:
    return SleeveMThresholds()


# ---------------------------------------------------------------------------
# Param grid (C1.2)
# ---------------------------------------------------------------------------


def _build_param_grid_full() -> list[dict[str, Any]]:
    otm_bands = (0.10, 0.15, 0.20, 0.25, 0.30)
    dtes = (15, 30, 45, 60, 90)
    profit_takes = (0.5, 1.0, 2.0)
    time_stops = (15, 30, 45)
    regime_triggers = (
        "vix_inversion",
        "credit_breach",
        "rv_breach",
        "composite_any",
    )
    inversion_thresholds = (
        REGIME_INVERSION_THRESHOLD,
        REGIME_INVERSION_THRESHOLD + 0.05,
        REGIME_INVERSION_THRESHOLD + 0.10,
    )
    credit_thresholds = (
        CREDIT_SPREAD_BREACH_BPS,
        CREDIT_SPREAD_BREACH_BPS + 25.0,
        CREDIT_SPREAD_BREACH_BPS + 50.0,
    )
    profit_locks = (1.5, 2.0, 3.0)

    grid: list[dict[str, Any]] = []
    for combo in itertools.product(
        otm_bands,
        dtes,
        profit_takes,
        time_stops,
        regime_triggers,
        inversion_thresholds,
        credit_thresholds,
        profit_locks,
    ):
        otm, dte, pt, ts, trig, inv_thr, credit_thr, lock = combo
        if ts >= dte:
            continue
        grid.append(
            {
                "otm_band": float(otm),
                "dte": int(dte),
                "profit_take": float(pt),
                "time_stop": int(ts),
                "regime_trigger": trig,
                "inversion_threshold": float(inv_thr),
                "credit_threshold_bps": float(credit_thr),
                "profit_lock_multiple": float(lock),
            }
        )
    return grid


def build_param_grid(target: int = 180) -> list[dict[str, Any]]:
    """Cartesian-product the locked params, trim by constraints, stride to ~target."""

    grid = _build_param_grid_full()
    if target > 0 and len(grid) > target:
        stride = max(1, len(grid) // target)
        grid = grid[::stride][:target]
    return grid


# ---------------------------------------------------------------------------
# Synthetic backtest kernel
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SyntheticKernelResult:
    """One (instrument, params, fold) synthetic kernel record."""

    instrument: str
    sleeve: str
    fold_start: str
    fold_end: str
    params: str
    n_trades: int
    sharpe: float
    hit_rate: float
    pnl: float
    max_dd: float
    annualised_cost: float
    tail_decile_hit_rate: float
    tail_count: int
    tail_profit_factor: float
    kernel_version: str

    def to_record(self) -> dict[str, Any]:
        return {
            "symbol": self.instrument,
            "sleeve": self.sleeve,
            "fold_start": self.fold_start,
            "fold_end": self.fold_end,
            "params": self.params,
            "n_trades": int(self.n_trades),
            "sharpe": float(self.sharpe),
            "hit_rate": float(self.hit_rate),
            "pnl": float(self.pnl),
            "max_dd": float(self.max_dd),
            "annualised_cost": float(self.annualised_cost),
            "tail_decile_hit_rate": float(self.tail_decile_hit_rate),
            "tail_count": int(self.tail_count),
            "tail_profit_factor": float(self.tail_profit_factor),
            "kernel_version": self.kernel_version,
        }


def _seed_for(instrument: str, params: dict[str, Any], fold: tuple[str, str]) -> int:
    payload = f"{instrument}|{fold[0]}|{fold[1]}|" + "|".join(
        f"{k}={v}" for k, v in sorted(params.items())
    )
    return abs(hash(payload)) % (2**32)


def _synthetic_book_pnl(rng: np.random.Generator, n: int) -> np.ndarray:
    drift = rng.normal(loc=0.0006, scale=0.012, size=n)
    drift[: max(1, n // 25)] -= 0.05
    return drift.astype(float)


def _synthetic_sleeve_pnl(
    rng: np.random.Generator,
    n_days: int,
    *,
    otm_band: float,
    dte: int,
    profit_take: float,
    profit_lock_multiple: float,
) -> np.ndarray:
    base_cost = -0.0008 * (1.0 + (OTM_BAND_CEILING - otm_band) * 2.0)
    pnl = rng.normal(loc=base_cost, scale=0.004, size=n_days)
    n_winners = max(1, n_days // 20)
    winner_idx = rng.choice(n_days, size=n_winners, replace=False)
    pnl[winner_idx] += rng.uniform(
        low=0.5 * profit_take * profit_lock_multiple,
        high=2.0 * profit_take * profit_lock_multiple,
        size=n_winners,
    )
    horizon_factor = 1.0 + (90.0 - float(dte)) / 360.0
    pnl *= horizon_factor
    return pnl.astype(float)


def synthetic_backtest_one(
    instrument: str,
    params: dict[str, Any],
    fold: tuple[str, str],
    *,
    n_days: int = 252,
) -> SyntheticKernelResult:
    """Deterministic synthetic kernel — fail-closed by design.

    Returns per-fold aggregates only (no per-trade tape). The kernel
    is intentionally biased to bleed in calm regimes so the
    fail-closed gate verdict is the expected substrate outcome.
    """

    seed = _seed_for(instrument, params, fold)
    rng = np.random.default_rng(seed)
    sleeve = _synthetic_sleeve_pnl(
        rng,
        n_days,
        otm_band=float(params["otm_band"]),
        dte=int(params["dte"]),
        profit_take=float(params["profit_take"]),
        profit_lock_multiple=float(params["profit_lock_multiple"]),
    )
    book = _synthetic_book_pnl(rng, n_days)

    sharpe = float(sleeve.mean() / (sleeve.std(ddof=1) or 1.0)) * math.sqrt(252.0)
    hit_rate = float((sleeve > 0).mean())
    pnl = float((1.0 + sleeve).prod() - 1.0)
    equity = (1.0 + pd.Series(sleeve)).cumprod()
    peak = equity.cummax()
    max_dd = float(-(equity / peak - 1.0).min()) if not equity.empty else 0.0

    decile_threshold = float(np.quantile(book, 0.10))
    mask = book <= decile_threshold
    tail_sleeve = sleeve[mask]
    tail_count = int(tail_sleeve.size)
    tail_hit = float((tail_sleeve > 0).mean()) if tail_count > 0 else 0.0
    tail_wins = float(tail_sleeve[tail_sleeve > 0].sum())
    tail_losses = float(-tail_sleeve[tail_sleeve < 0].sum())
    tail_pf = tail_wins / tail_losses if tail_losses > 0 else (math.inf if tail_wins > 0 else 0.0)

    annualised_cost = annualised_cost_from_premium(
        total_premium_spend=float(-min(0.0, sleeve.sum())),
        nav=1.0,
        days=n_days,
    )

    return SyntheticKernelResult(
        instrument=instrument,
        sleeve="M",
        fold_start=fold[0],
        fold_end=fold[1],
        params=json.dumps(params, sort_keys=True),
        n_trades=int(n_days),
        sharpe=float(sharpe),
        hit_rate=float(hit_rate),
        pnl=float(pnl),
        max_dd=float(max_dd),
        annualised_cost=float(annualised_cost),
        tail_decile_hit_rate=float(tail_hit),
        tail_count=int(tail_count),
        tail_profit_factor=float(0.0 if not math.isfinite(tail_pf) else tail_pf),
        kernel_version=KERNEL_VERSION,
    )


def expand_jobs(
    universe: Sequence[str],
    grid: Sequence[dict[str, Any]],
    folds: Sequence[tuple[str, str]],
) -> Iterator[tuple[str, dict[str, Any], tuple[str, str]]]:
    for inst in universe:
        for params in grid:
            for fold in folds:
                yield inst, params, fold


def run_local_sweep(
    *,
    universe: Sequence[str] = SLEEVE_M_UNIVERSE,
    grid: Sequence[dict[str, Any]] | None = None,
    folds: Sequence[tuple[str, str]] = SLEEVE_M_FOLDS,
) -> pd.DataFrame:
    """In-process Sleeve M sweep — used by tests and synthetic-substrate driver."""

    grid = list(grid) if grid is not None else build_param_grid()
    records: list[dict[str, Any]] = []
    for inst, params, fold in expand_jobs(universe, grid, folds):
        records.append(synthetic_backtest_one(inst, params, fold).to_record())
    return pd.DataFrame.from_records(records)


# ---------------------------------------------------------------------------
# Per-param-set evaluation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParamSetVerdict:
    """Aggregate verdict for one param set across the walk-forward window."""

    params_key: str
    passed: bool
    failing_gates: tuple[str, ...]
    n_trades: int
    hit_rate: float
    profit_factor: float
    sharpe: float
    annualised_cost: float
    oos_is_ratio: float
    tail_gate: TailHedgeGateResult

    def to_dict(self) -> dict[str, Any]:
        return {
            "params_key": self.params_key,
            "passed": self.passed,
            "failing_gates": list(self.failing_gates),
            "n_trades": int(self.n_trades),
            "hit_rate": float(self.hit_rate),
            "profit_factor": float(self.profit_factor),
            "sharpe": float(self.sharpe),
            "annualised_cost": float(self.annualised_cost),
            "oos_is_ratio": float(self.oos_is_ratio),
            "tail_gate": self.tail_gate.to_dict(),
        }


def _profit_factor(pnl: pd.Series) -> float:
    wins = float(pnl[pnl > 0].sum())
    losses = float(-pnl[pnl < 0].sum())
    if losses == 0.0:
        return math.inf if wins > 0 else 0.0
    return wins / losses


def _safe_sharpe(returns: pd.Series) -> float:
    if returns.empty:
        return 0.0
    std = float(returns.std(ddof=1))
    if std == 0.0:
        return 0.0
    return float(returns.mean()) / std * math.sqrt(252.0)


def _oos_is_ratio(group: pd.DataFrame) -> float:
    folds = group.sort_values("fold_start")
    if len(folds) < 2:
        return 0.0
    is_pnl = float(folds["pnl"].iloc[0])
    oos_pnl = float(folds["pnl"].iloc[1:].mean())
    if is_pnl == 0.0:
        return 0.0 if oos_pnl <= 0 else math.inf
    return oos_pnl / is_pnl


def evaluate_param_set(
    group: pd.DataFrame,
    *,
    thresholds: SleeveMThresholds | None = None,
) -> ParamSetVerdict:
    """Evaluate one param-set group against the Sleeve-M relaxed gate stack."""

    th = thresholds or sleeve_m_thresholds()
    if group.empty:
        return ParamSetVerdict(
            params_key="",
            passed=False,
            failing_gates=("empty_group",),
            n_trades=0,
            hit_rate=0.0,
            profit_factor=0.0,
            sharpe=0.0,
            annualised_cost=0.0,
            oos_is_ratio=0.0,
            tail_gate=degrade_to_fail("no_book_pnl"),
        )

    pnl = group["pnl"].astype(float)
    sharpe = _safe_sharpe(pnl)
    hit_rate = float((pnl > 0).mean())
    pf = _profit_factor(pnl)
    n_trades = int(group["n_trades"].sum())
    annualised_cost = float(group["annualised_cost"].mean())
    oos_is_ratio = _oos_is_ratio(group)
    tail_count_total = int(group["tail_count"].sum())
    weighted_tail_hit = (
        float((group["tail_decile_hit_rate"] * group["tail_count"]).sum()) / float(tail_count_total)
        if tail_count_total > 0
        else 0.0
    )
    tail_pf_mean = (
        float(group["tail_profit_factor"].replace([np.inf, -np.inf], 0.0).mean())
        if not group.empty
        else 0.0
    )

    failing: list[str] = []
    if n_trades < th.sample_floor:
        failing.append("sample_size")
    if hit_rate < th.hit_rate_floor:
        failing.append("hit_rate")
    if math.isnan(pf) or pf < th.profit_factor_floor:
        failing.append("profit_factor")
    if oos_is_ratio < th.oos_is_ratio_floor:
        failing.append("oos_is_ratio")
    if annualised_cost > th.annual_cost_cap:
        failing.append("annualised_cost")
    if tail_count_total < th.min_tail_samples:
        failing.append("tail_sample_size")
    if weighted_tail_hit < th.tail_decile_hit_floor:
        failing.append("tail_decile_hit_rate")
    if tail_pf_mean < 1.0:
        failing.append("tail_profit_factor")

    passed = not failing
    tail_gate_result = TailHedgeGateResult(
        passed=(
            tail_count_total >= th.min_tail_samples
            and weighted_tail_hit >= th.tail_decile_hit_floor
            and tail_pf_mean >= 1.0
            and annualised_cost <= th.annual_cost_cap
        ),
        outcomes=(),
        summary={
            "tail_count_total": float(tail_count_total),
            "weighted_tail_hit": float(weighted_tail_hit),
            "tail_pf_mean": float(tail_pf_mean),
            "annualised_cost": float(annualised_cost),
        },
    )

    params_key_value: str = (
        str(group["params"].iloc[0]) if "params" in group.columns and len(group) > 0 else ""
    )

    return ParamSetVerdict(
        params_key=params_key_value,
        passed=passed,
        failing_gates=tuple(failing),
        n_trades=int(n_trades),
        hit_rate=float(hit_rate),
        profit_factor=float(0.0 if not math.isfinite(pf) else pf),
        sharpe=float(sharpe),
        annualised_cost=float(annualised_cost),
        oos_is_ratio=float(0.0 if not math.isfinite(oos_is_ratio) else oos_is_ratio),
        tail_gate=tail_gate_result,
    )


def aggregate_per_param(df: pd.DataFrame) -> pd.DataFrame:
    """Median/mean roll-up by param key, mirroring the B1 driver shape."""

    if df.empty:
        return df
    agg = df.groupby("params").agg(
        median_sharpe=("sharpe", "median"),
        mean_sharpe=("sharpe", "mean"),
        median_hit_rate=("hit_rate", "median"),
        mean_pnl=("pnl", "mean"),
        sum_n_trades=("n_trades", "sum"),
        median_max_dd=("max_dd", "median"),
        median_annualised_cost=("annualised_cost", "median"),
        weighted_tail_hit=("tail_decile_hit_rate", "mean"),
        tail_count_total=("tail_count", "sum"),
        n_rows=("symbol", "size"),
    )
    return agg.sort_values("mean_pnl", ascending=False).reset_index()


def evaluate_all(
    df: pd.DataFrame,
    *,
    thresholds: SleeveMThresholds | None = None,
) -> tuple[list[ParamSetVerdict], int]:
    """Evaluate every param set in the sweep frame; return verdicts + pass count."""

    th = thresholds or sleeve_m_thresholds()
    verdicts: list[ParamSetVerdict] = []
    passed_count = 0
    if df.empty:
        return verdicts, 0
    for params_key, group in df.groupby("params"):
        verdict_obj = evaluate_param_set(group, thresholds=th)
        replaced = ParamSetVerdict(
            params_key=str(params_key),
            passed=verdict_obj.passed,
            failing_gates=verdict_obj.failing_gates,
            n_trades=verdict_obj.n_trades,
            hit_rate=verdict_obj.hit_rate,
            profit_factor=verdict_obj.profit_factor,
            sharpe=verdict_obj.sharpe,
            annualised_cost=verdict_obj.annualised_cost,
            oos_is_ratio=verdict_obj.oos_is_ratio,
            tail_gate=verdict_obj.tail_gate,
        )
        verdicts.append(replaced)
        if replaced.passed:
            passed_count += 1
    return verdicts, passed_count


# ---------------------------------------------------------------------------
# Re-exports for the standalone gate (used by drivers + tests)
# ---------------------------------------------------------------------------


def evaluate_tail_hedge_for_param(
    sleeve_pnl: Sequence[float],
    book_pnl: Sequence[float],
    *,
    annualised_cost: float,
) -> TailHedgeGateResult:
    """Convenience wrapper used when a real per-day tape is available."""

    return evaluate_tail_hedge(
        sleeve_pnl=sleeve_pnl,
        book_pnl=book_pnl,
        annualised_cost=annualised_cost,
    )


__all__ = [
    "OTM_BAND_CEILING",
    "OTM_BAND_FLOOR",
    "SLEEVE_M_FOLDS",
    "SLEEVE_M_UNIVERSE",
    "ParamSetVerdict",
    "SleeveMThresholds",
    "SyntheticKernelResult",
    "aggregate_per_param",
    "build_param_grid",
    "evaluate_all",
    "evaluate_param_set",
    "evaluate_tail_hedge_for_param",
    "expand_jobs",
    "run_local_sweep",
    "sleeve_m_thresholds",
    "synthetic_backtest_one",
]
