"""Eight-gate validator (Sleeve Research Plan v1 sec 6.6 + locked CLAUDE.md gates).

A sleeve sweep produces per-fold metrics. The validator collapses those
metrics into a single :class:`GateResult` describing whether the sweep is
fit for promotion. The eight gates are:

1. Hit rate — overall trade win rate above the configured floor.
2. Profit factor — gross profit divided by gross loss above floor.
3. Sharpe — portfolio Sharpe (after costs) above floor.
4. Maximum drawdown — peak-to-trough loss below ceiling.
5. Sample size — total trades meets the minimum trade count.
6. Param robustness — k-of-n perturbation runs profitable (default 4 of 5).
7. Walk-forward consistency — every walk-forward fold positive.
8. Regime stability — Sharpe positive in every regime tag (bull, bear, chop).

The validator is pure Python with only :mod:`pandas` / :mod:`numpy` for
math; no Modal, no S3. Sleeve research subagents (Wave C) feed already
aggregated DataFrames into :func:`evaluate`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

import numpy as np
import pandas as pd

# Defaults pulled from Sleeve Plan v1 sec 6.6 + locked CLAUDE.md rules.
# Override via :class:`GateThresholds` at call sites that need looser
# pre-promotion screening (e.g. eighth-Kelly research tier).
_DEFAULT_HIT_RATE: Final[float] = 0.50
_DEFAULT_PROFIT_FACTOR: Final[float] = 1.20
_DEFAULT_SHARPE: Final[float] = 1.0
_DEFAULT_MAX_DD: Final[float] = 0.20
_DEFAULT_MIN_TRADES: Final[int] = 100
_DEFAULT_PARAM_ROBUSTNESS_K: Final[int] = 4
_DEFAULT_PARAM_ROBUSTNESS_N: Final[int] = 5
_DEFAULT_REGIME_SHARPE_FLOOR: Final[float] = 0.0


@dataclass(frozen=True)
class GateThresholds:
    """Per-gate pass thresholds. All defaults track Sleeve Plan v1 sec 6.6."""

    hit_rate_floor: float = _DEFAULT_HIT_RATE
    profit_factor_floor: float = _DEFAULT_PROFIT_FACTOR
    sharpe_floor: float = _DEFAULT_SHARPE
    max_dd_ceiling: float = _DEFAULT_MAX_DD
    min_trades: int = _DEFAULT_MIN_TRADES
    param_robustness_k: int = _DEFAULT_PARAM_ROBUSTNESS_K
    param_robustness_n: int = _DEFAULT_PARAM_ROBUSTNESS_N
    regime_sharpe_floor: float = _DEFAULT_REGIME_SHARPE_FLOOR


@dataclass(frozen=True)
class GateOutcome:
    """One gate's pass/fail with the observed value and threshold."""

    gate: str
    passed: bool
    observed: float
    threshold: float
    note: str = ""


@dataclass(frozen=True)
class GateResult:
    """Aggregate validator output."""

    passed: bool
    outcomes: tuple[GateOutcome, ...]
    thresholds: GateThresholds
    summary: Mapping[str, float] = field(default_factory=dict)

    def failing_gates(self) -> tuple[str, ...]:
        return tuple(o.gate for o in self.outcomes if not o.passed)

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "failing_gates": list(self.failing_gates()),
            "outcomes": [
                {
                    "gate": o.gate,
                    "passed": o.passed,
                    "observed": o.observed,
                    "threshold": o.threshold,
                    "note": o.note,
                }
                for o in self.outcomes
            ],
            "summary": dict(self.summary),
        }


def _safe_float(value: object, default: float = math.nan) -> float:
    try:
        f = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _hit_rate(returns: pd.Series) -> float:
    if returns.empty:
        return math.nan
    return float((returns > 0).mean())


def _profit_factor(returns: pd.Series) -> float:
    if returns.empty:
        return math.nan
    wins = float(returns[returns > 0].sum())
    losses = float(-returns[returns < 0].sum())
    if losses == 0.0:
        return math.inf if wins > 0 else math.nan
    return wins / losses


def _sharpe(returns: pd.Series, periods_per_year: int) -> float:
    if returns.empty:
        return math.nan
    std = float(returns.std(ddof=1))
    if std == 0.0 or not math.isfinite(std):
        return math.nan
    mean = float(returns.mean())
    return mean / std * math.sqrt(periods_per_year)


def _max_drawdown(returns: pd.Series) -> float:
    if returns.empty:
        return math.nan
    equity = (1.0 + returns).cumprod()
    peak = equity.cummax()
    drawdown = equity / peak - 1.0
    return float(-drawdown.min())


def evaluate(
    returns: pd.Series,
    *,
    fold_returns: Sequence[float] | None = None,
    perturbation_returns: Sequence[float] | None = None,
    regime_sharpes: Mapping[str, float] | None = None,
    thresholds: GateThresholds | None = None,
    periods_per_year: int = 252,
) -> GateResult:
    """Run the eight gates against a sleeve sweep result.

    Args:
        returns: per-trade or per-bar return series. Index is not interpreted.
        fold_returns: aggregate per-fold returns (one float per walk-forward fold).
            All folds must be > 0 for gate 7 to pass.
        perturbation_returns: aggregate returns from the param-grid perturbation
            runs (one float each). Gate 6 passes when at least
            ``param_robustness_k`` of ``param_robustness_n`` are > 0.
        regime_sharpes: mapping of regime tag (bull / bear / chop / ...) to
            realised Sharpe. Gate 8 passes when every value is above the
            ``regime_sharpe_floor`` threshold.
        thresholds: optional override of the default thresholds.
        periods_per_year: annualisation factor for the Sharpe gate.

    Returns:
        :class:`GateResult` with the per-gate outcomes, an aggregate boolean,
        and a numeric summary.
    """

    th = thresholds or GateThresholds()
    returns = pd.Series(returns, dtype=float)

    hit = _hit_rate(returns)
    pf = _profit_factor(returns)
    sharpe = _sharpe(returns, periods_per_year)
    max_dd = _max_drawdown(returns)
    n_trades = len(returns)

    folds = list(fold_returns or [])
    fold_pass_count = sum(1 for f in folds if _safe_float(f) > 0)
    walk_forward_pass = bool(folds) and fold_pass_count == len(folds)

    perts = list(perturbation_returns or [])
    pert_pass_count = sum(1 for p in perts if _safe_float(p) > 0)
    pert_required = th.param_robustness_k
    pert_total = th.param_robustness_n if perts else 0
    pert_pass = pert_total > 0 and pert_pass_count >= pert_required

    regime_min = math.inf
    regime_pass = False
    if regime_sharpes:
        regime_values = [_safe_float(v) for v in regime_sharpes.values()]
        if regime_values and all(math.isfinite(v) for v in regime_values):
            regime_min = min(regime_values)
            regime_pass = regime_min > th.regime_sharpe_floor

    outcomes: list[GateOutcome] = [
        GateOutcome(
            gate="hit_rate",
            passed=_safe_float(hit) >= th.hit_rate_floor,
            observed=_safe_float(hit),
            threshold=th.hit_rate_floor,
        ),
        GateOutcome(
            gate="profit_factor",
            passed=(pf == math.inf) or (_safe_float(pf) >= th.profit_factor_floor),
            observed=(float("inf") if pf == math.inf else _safe_float(pf)),
            threshold=th.profit_factor_floor,
        ),
        GateOutcome(
            gate="sharpe",
            passed=_safe_float(sharpe) >= th.sharpe_floor,
            observed=_safe_float(sharpe),
            threshold=th.sharpe_floor,
        ),
        GateOutcome(
            gate="max_drawdown",
            passed=_safe_float(max_dd) <= th.max_dd_ceiling,
            observed=_safe_float(max_dd),
            threshold=th.max_dd_ceiling,
        ),
        GateOutcome(
            gate="sample_size",
            passed=n_trades >= th.min_trades,
            observed=float(n_trades),
            threshold=float(th.min_trades),
        ),
        GateOutcome(
            gate="param_robustness",
            passed=pert_pass,
            observed=float(pert_pass_count),
            threshold=float(pert_required),
            note=f"requires {pert_required} of {pert_total or th.param_robustness_n} runs > 0",
        ),
        GateOutcome(
            gate="walk_forward_consistency",
            passed=walk_forward_pass,
            observed=float(fold_pass_count),
            threshold=float(len(folds)) if folds else 0.0,
            note=f"all {len(folds)} folds must be positive" if folds else "no folds supplied",
        ),
        GateOutcome(
            gate="regime_stability",
            passed=regime_pass,
            observed=regime_min if math.isfinite(regime_min) else float("nan"),
            threshold=th.regime_sharpe_floor,
            note="min regime Sharpe must clear the floor",
        ),
    ]

    summary = {
        "hit_rate": _safe_float(hit),
        "profit_factor": _safe_float(pf) if math.isfinite(pf) else float("inf"),
        "sharpe": _safe_float(sharpe),
        "max_drawdown": _safe_float(max_dd),
        "n_trades": float(n_trades),
        "param_robustness_pass_count": float(pert_pass_count),
        "walk_forward_fold_pass_count": float(fold_pass_count),
        "min_regime_sharpe": regime_min if math.isfinite(regime_min) else float("nan"),
    }

    return GateResult(
        passed=all(o.passed for o in outcomes),
        outcomes=tuple(outcomes),
        thresholds=th,
        summary=summary,
    )


def evaluate_from_frame(
    df: pd.DataFrame,
    *,
    return_col: str = "return",
    fold_col: str | None = "fold",
    regime_col: str | None = "regime",
    perturbation_col: str | None = "perturbation",
    thresholds: GateThresholds | None = None,
    periods_per_year: int = 252,
) -> GateResult:
    """Convenience wrapper that pulls fold / regime / perturbation aggregates from a DataFrame."""

    if return_col not in df.columns:
        raise ValueError(f"DataFrame missing required column {return_col!r}")
    returns = df[return_col].astype(float)

    fold_returns: list[float] | None = None
    if fold_col and fold_col in df.columns:
        fold_returns = df.groupby(fold_col)[return_col].sum().tolist()

    perturbation_returns: list[float] | None = None
    if perturbation_col and perturbation_col in df.columns:
        perturbation_returns = df.groupby(perturbation_col)[return_col].sum().tolist()

    regime_sharpes: dict[str, float] | None = None
    if regime_col and regime_col in df.columns:
        regime_sharpes = {}
        for regime, sub in df.groupby(regime_col):
            sub_returns = sub[return_col].astype(float)
            regime_sharpes[str(regime)] = _sharpe(sub_returns, periods_per_year)

    return evaluate(
        returns,
        fold_returns=fold_returns,
        perturbation_returns=perturbation_returns,
        regime_sharpes=regime_sharpes,
        thresholds=thresholds,
        periods_per_year=periods_per_year,
    )


__all__ = [
    "GateOutcome",
    "GateResult",
    "GateThresholds",
    "evaluate",
    "evaluate_from_frame",
]


# Touch numpy so type-checkers see the import as used (it's used inside helpers
# transitively via pandas).
_ = np
