"""Apply 8-gate + lock-improvement scoring to a sweep dataframe.

Promotion criteria (all must be true):

1. New params pass the 8-gate filter.
2. New params beat the current lock by ≥ ``min_uplift_pct`` Sharpe.
3. OOS/IS ratio of the new lock is ≥ ``oos_is_floor``.

Carve-outs:
- Sleeve-specific stricter gates can be passed via ``thresholds_by_sleeve``.
- The 8-gate floors themselves are immutable; this module only consults
  them, it never mutates them.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from optionsr_hypothesis.models import Hypothesis, HypothesisVerdict, Verdict

logger = logging.getLogger(__name__)


# Default per-sleeve carve-outs. Match the locked CLAUDE.md gates.
SLEEVE_THRESHOLDS: dict[str, dict[str, float]] = {
    "0DTE": {"sharpe": 1.20, "max_dd": 0.12, "hit": 0.65, "pf": 1.40},
    "I39": {"sharpe": 1.0, "max_dd": 0.18, "hit": 0.55, "pf": 1.30},
    "I78": {"sharpe": 1.0, "max_dd": 0.18, "hit": 0.55, "pf": 1.30},
    "D":   {"sharpe": 1.0, "max_dd": 0.18, "hit": 0.55, "pf": 1.30},
    # Default floor — sleeves not listed here use these values.
    "_default": {"sharpe": 1.0, "max_dd": 0.20, "hit": 0.50, "pf": 1.20},
}

DEFAULT_MIN_UPLIFT_PCT = 0.10
DEFAULT_OOS_IS_FLOOR = 0.70


@dataclass(frozen=True)
class GateInputs:
    """Aggregate sweep stats split into the four signals the gates need."""

    sharpe: float
    max_dd: float
    hit: float
    pf: float
    n_trades: int
    fold_sharpes: list[float]


def _safe_div(num: float, den: float) -> float:
    return num / den if den not in (0, 0.0) and not np.isnan(den) else float("nan")


def _aggregate(df: pd.DataFrame) -> GateInputs:
    if df.empty:
        return GateInputs(0.0, 0.0, 0.0, 0.0, 0, [])
    sharpe = float(df["sharpe"].mean())
    max_dd = float(df["max_dd"].max())
    hit = float(df["hit_rate"].mean())
    n_trades = int(df["n_trades"].sum())
    pnl = df["pnl"].astype(float)
    wins = float(pnl[pnl > 0].sum())
    losses = float(-pnl[pnl < 0].sum())
    pf = _safe_div(wins, losses) if losses else (np.inf if wins > 0 else 0.0)
    fold_sharpes = df.groupby(["fold_start", "fold_end"])["sharpe"].mean().tolist()
    return GateInputs(sharpe, max_dd, hit, pf, n_trades, fold_sharpes)


def _carve_out(sleeve_id: str, override: Mapping[str, Mapping[str, float]] | None) -> dict[str, float]:
    if override and sleeve_id in override:
        return dict(override[sleeve_id])
    return dict(SLEEVE_THRESHOLDS.get(sleeve_id, SLEEVE_THRESHOLDS["_default"]))


def _gate_check(
    inputs: GateInputs, thresholds: dict[str, float]
) -> tuple[bool, list[str]]:
    failures: list[str] = []
    if inputs.sharpe < thresholds["sharpe"]:
        failures.append(f"sharpe {inputs.sharpe:.2f}<{thresholds['sharpe']}")
    if inputs.max_dd > thresholds["max_dd"]:
        failures.append(f"max_dd {inputs.max_dd:.2f}>{thresholds['max_dd']}")
    if inputs.hit < thresholds["hit"]:
        failures.append(f"hit {inputs.hit:.2f}<{thresholds['hit']}")
    if inputs.pf < thresholds["pf"]:
        failures.append(f"pf {inputs.pf:.2f}<{thresholds['pf']}")
    if inputs.n_trades < 100:
        failures.append(f"n_trades {inputs.n_trades}<100")
    if inputs.fold_sharpes and not all(s > 0 for s in inputs.fold_sharpes):
        failures.append("walk_forward not all folds positive")
    return (not failures, failures)


def _oos_is_ratio(fold_sharpes: list[float]) -> float:
    """Approximate OOS/IS by splitting the fold list in half."""
    if len(fold_sharpes) < 2:
        return float("nan")
    mid = len(fold_sharpes) // 2
    is_avg = float(np.mean(fold_sharpes[:mid]))
    oos_avg = float(np.mean(fold_sharpes[mid:]))
    if is_avg <= 0:
        return float("nan")
    return oos_avg / is_avg


def evaluate(
    hypothesis: Hypothesis,
    sweep_df: pd.DataFrame,
    *,
    current_lock_params: dict[str, Any] | None = None,
    min_uplift_pct: float = DEFAULT_MIN_UPLIFT_PCT,
    oos_is_floor: float = DEFAULT_OOS_IS_FLOOR,
    thresholds_by_sleeve: Mapping[str, Mapping[str, float]] | None = None,
) -> HypothesisVerdict:
    """Decide PROMOTE / HOLD / KILL for one hypothesis.

    The sweep df is expected to contain rows for both the locked params
    and the proposed params (when ``current_lock_params`` is given). The
    proposed run is identified by matching on every key/value of the
    hypothesis's param_delta.
    """
    if sweep_df.empty:
        return HypothesisVerdict(
            hypothesis_id=hypothesis.hypothesis_id,
            verdict=Verdict.KILL,
            notes="empty sweep dataframe",
        )

    proposed_df = _filter(sweep_df, hypothesis.param_delta)
    if proposed_df.empty:
        return HypothesisVerdict(
            hypothesis_id=hypothesis.hypothesis_id,
            verdict=Verdict.KILL,
            notes="proposed params not present in sweep df",
        )

    if current_lock_params:
        lock_df = _filter(sweep_df, current_lock_params)
    else:
        lock_df = sweep_df.iloc[0:0]

    proposed_inputs = _aggregate(proposed_df)
    lock_inputs = _aggregate(lock_df) if not lock_df.empty else None

    thresholds = _carve_out(hypothesis.sleeve_id, thresholds_by_sleeve)
    gate_passed, failures = _gate_check(proposed_inputs, thresholds)

    new_sharpe = proposed_inputs.sharpe
    lock_sharpe = lock_inputs.sharpe if lock_inputs else None
    uplift = (
        (new_sharpe - lock_sharpe) / abs(lock_sharpe)
        if lock_sharpe and lock_sharpe != 0
        else None
    )
    oos_is = _oos_is_ratio(proposed_inputs.fold_sharpes)

    verdict = _decide(
        gate_passed=gate_passed,
        uplift=uplift,
        oos_is=oos_is,
        min_uplift=min_uplift_pct,
        oos_is_floor=oos_is_floor,
    )
    notes = _build_notes(verdict, failures, uplift, oos_is, min_uplift_pct, oos_is_floor)
    return HypothesisVerdict(
        hypothesis_id=hypothesis.hypothesis_id,
        verdict=verdict,
        new_sharpe=new_sharpe,
        current_lock_sharpe=lock_sharpe,
        sharpe_uplift_pct=uplift,
        oos_is_ratio=oos_is,
        gate_passed=gate_passed,
        gate_failures=failures,
        notes=notes,
    )


def _filter(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    """Return rows whose ``params`` JSON string matches every k/v in ``params``."""
    if "params" not in df.columns or not params:
        return df.iloc[0:0]
    target = sorted(params.items())
    mask = df["params"].apply(lambda blob: _matches(blob, target))
    return df[mask]


def _matches(blob: Any, target: list[tuple[str, Any]]) -> bool:
    import json as _json

    try:
        as_dict = _json.loads(blob) if isinstance(blob, str) else dict(blob)
    except Exception:
        return False
    return all(as_dict.get(k) == v for k, v in target)


def _decide(
    *,
    gate_passed: bool,
    uplift: float | None,
    oos_is: float,
    min_uplift: float,
    oos_is_floor: float,
) -> Verdict:
    if not gate_passed:
        return Verdict.KILL
    if uplift is None:
        # Without a lock baseline we can't validate uplift — be conservative.
        return Verdict.HOLD
    if uplift < min_uplift:
        return Verdict.HOLD
    if np.isnan(oos_is) or oos_is < oos_is_floor:
        return Verdict.HOLD
    return Verdict.PROMOTE


def _build_notes(
    verdict: Verdict,
    failures: list[str],
    uplift: float | None,
    oos_is: float,
    min_uplift: float,
    oos_is_floor: float,
) -> str:
    if verdict == Verdict.KILL:
        return f"gate failures: {failures}"
    if verdict == Verdict.HOLD:
        bits = []
        if uplift is None:
            bits.append("no lock baseline for uplift comparison")
        elif uplift < min_uplift:
            bits.append(f"uplift {uplift:.2%} < {min_uplift:.0%}")
        if not np.isnan(oos_is) and oos_is < oos_is_floor:
            bits.append(f"oos/is {oos_is:.2f} < {oos_is_floor}")
        return "; ".join(bits) or "did not clear promotion bar"
    return "all promotion criteria met"
