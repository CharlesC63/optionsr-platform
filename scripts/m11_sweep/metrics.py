"""M11.4 metrics wiring.

Trigger-only sweep is intentionally not the right shape for PBO (needs
multiple trials) or CPCV (needs fit/predict). These return ``_skipped``
until M11.5 sweep wires multi-config trials.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any, Dict, Iterable, List, Optional

import numpy as np
import pandas as pd


def _scalar(x: Any) -> Any:
    if x is None:
        return None
    if isinstance(x, (bool, int, float, str)):
        return x
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating,)):
        v = float(x)
        if np.isnan(v) or np.isinf(v):
            return None
        return v
    if isinstance(x, (pd.Timestamp,)):
        return x.isoformat()
    if isinstance(x, (np.ndarray,)):
        return [_scalar(v) for v in x.tolist()]
    return x


def _coerce(obj: Any) -> Any:
    if obj is None:
        return None
    if is_dataclass(obj) and not isinstance(obj, type):
        return _coerce(asdict(obj))
    if isinstance(obj, dict):
        return {str(k): _coerce(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_coerce(v) for v in obj]
    if isinstance(obj, pd.Series):
        return {str(k): _scalar(v) for k, v in obj.items()}
    if isinstance(obj, pd.DataFrame):
        return {str(c): [_scalar(v) for v in obj[c].tolist()] for c in obj.columns}
    if isinstance(obj, pd.DatetimeIndex):
        return [t.isoformat() for t in obj]
    return _scalar(obj)


def _equity_to_returns(equity):
    if equity is None:
        return pd.Series(dtype=float)
    eq = pd.Series([float(x) for x in equity], dtype=float).dropna()
    if len(eq) < 2:
        return pd.Series(dtype=float)
    rets = eq.pct_change().dropna()
    rets = rets.replace([np.inf, -np.inf], np.nan).dropna()
    return rets


def _trade_returns(trades):
    rows = []
    for t in trades or []:
        pnl = getattr(t, "pnl_dollars", None)
        size = getattr(t, "sizing_dollars", None)
        if pnl is None or size in (None, 0):
            continue
        try:
            rows.append(float(pnl) / float(size))
        except Exception:
            continue
    return pd.Series(rows, dtype=float)


def run_walk_forward(cfg, result, trades, bars_df) -> Dict[str, Any]:
    """M11.4-fix: graceful skip.

    The Phase 1 WalkForwardConfig/WalkForwardRunnerConfig dataclasses do
    NOT yet accept the month-based fields (train_months / test_months /
    step_months / embargo_days) or the gate thresholds (sr_threshold /
    maxdd_threshold / min_trades). M11.5-prework will extend the harness
    config schema and implement the rolling-origin runner. Until then,
    return a config snapshot with a clear _skipped marker — never throw.
    """
    try:
        wf = cfg.wf
        config_snapshot = {
            "train_months": getattr(wf, "train_months", None),
            "test_months": getattr(wf, "test_months", None),
            "step_months": getattr(wf, "step_months", None),
            "embargo_days": getattr(wf, "embargo_days", None),
            "sr_threshold": getattr(wf, "sr_threshold", None),
            "maxdd_threshold": getattr(wf, "maxdd_threshold", None),
            "min_trades": getattr(wf, "min_trades", None),
        }
        return {
            "_skipped": "M11.4-fix: WalkForwardConfig is Phase 1 stub; harness wiring deferred to M11.5-prework.",
            "config": config_snapshot,
        }
    except Exception as e:
        return {"_error": f"run_walk_forward: {e!r}"}


def run_eight_gate(cfg, trades, equity) -> Dict[str, Any]:
    try:
        from optionsr_compute.eight_gate import evaluate, GateThresholds  # type: ignore
    except Exception as e:
        return {"_error": f"eight_gate import: {e!r}"}
    try:
        returns = _equity_to_returns(equity)
        if returns.empty:
            returns = _trade_returns(trades)
        if returns.empty:
            return {"_skipped": "no returns"}
        g = cfg.eight_gate
        thresholds = GateThresholds(
            sharpe_floor=g.sr_min,
            max_dd_ceiling=g.maxdd_max,
            min_trades=g.min_trades,
        )
        out = evaluate(returns=returns, thresholds=thresholds)
        return _coerce(out)
    except Exception as e:
        return {"_error": f"run_eight_gate: {e!r}"}


def run_dsr(cfg, equity) -> Dict[str, Any]:
    try:
        from optionsr_bt.dsr import compute_dsr, DSRConfig  # type: ignore
    except Exception as e:
        return {"_error": f"dsr import: {e!r}"}
    try:
        returns = _equity_to_returns(equity)
        if returns.empty:
            return {"_skipped": "no returns"}
        config = DSRConfig(confidence=cfg.dsr.confidence)
        out = compute_dsr(returns=returns, trial_sharpes=[], config=config)
        return _coerce(out)
    except Exception as e:
        return {"_error": f"run_dsr: {e!r}"}


def run_pbo(cfg, equity_or_matrix=None) -> Dict[str, Any]:
    try:
        from optionsr_bt.pbo import compute_pbo, PBOConfig  # type: ignore
    except Exception as e:
        return {"_error": f"pbo import: {e!r}"}
    try:
        df = None
        if isinstance(equity_or_matrix, pd.DataFrame):
            df = equity_or_matrix
        elif isinstance(equity_or_matrix, dict) and equity_or_matrix:
            df = pd.DataFrame(equity_or_matrix)
        elif isinstance(equity_or_matrix, np.ndarray) and equity_or_matrix.ndim == 2:
            df = pd.DataFrame(equity_or_matrix)
        if df is None or df.shape[1] < 2:
            return {
                "_skipped": (
                    "single-trial run; PBO requires >=2 trial columns. "
                    "Will be wired in M11.5 sweep."
                )
            }
        config = PBOConfig(n_partitions=cfg.pbo.n_splits)
        out = compute_pbo(strategy_returns=df, config=config)
        return _coerce(out)
    except Exception as e:
        return {"_error": f"run_pbo: {e!r}"}


def run_cpcv(cfg, result, trades, bars_df=None) -> Dict[str, Any]:
    try:
        from optionsr_bt.cpcv import run_cpcv as _run_cpcv, CPCVConfig  # type: ignore
    except Exception as e:
        return {"_error": f"cpcv import: {e!r}"}
    try:
        n_times = 0
        if isinstance(bars_df, pd.DataFrame) and isinstance(bars_df.index, pd.DatetimeIndex):
            n_times = int(len(bars_df.index))
        return {
            "_skipped": (
                "trigger-only run; CPCV requires fit_predict_fn. "
                "Will be wired when sleeve A becomes a trainable model."
            ),
            "n_times_available": n_times,
        }
    except Exception as e:
        return {"_error": f"run_cpcv: {e!r}"}
