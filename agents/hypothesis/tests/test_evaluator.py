from __future__ import annotations

import json

import pandas as pd

from optionsr_hypothesis.evaluator import (
    DEFAULT_MIN_UPLIFT_PCT,
    DEFAULT_OOS_IS_FLOOR,
    SLEEVE_THRESHOLDS,
    evaluate,
)
from optionsr_hypothesis.models import Hypothesis, ProposalSource, Verdict


def _hyp(sleeve: str, delta: dict) -> Hypothesis:
    return Hypothesis(
        sleeve_id=sleeve,
        source=ProposalSource.BAYESIAN,
        param_delta=delta,
        rationale="r",
        expected_improvement=0.05,
        risk_to_existing_lock="low",
    )


def _make_sweep_df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _row(*, params: dict, sharpe: float = 1.0, hit: float = 0.55,
         max_dd: float = 0.10, pnl: float = 0.05, n_trades: int = 50,
         fold_start: str = "2024-01-01", fold_end: str = "2024-06-30") -> dict:
    return {
        "params": json.dumps(params, sort_keys=True),
        "sharpe": sharpe,
        "hit_rate": hit,
        "max_dd": max_dd,
        "pnl": pnl,
        "n_trades": n_trades,
        "fold_start": fold_start,
        "fold_end": fold_end,
    }


def test_evaluate_empty_sweep_kills():
    h = _hyp("A", {"lookback": 66})
    v = evaluate(h, pd.DataFrame())
    assert v.verdict == Verdict.KILL
    assert "empty sweep" in v.notes


def test_evaluate_proposed_missing_kills():
    h = _hyp("A", {"lookback": 66})
    df = _make_sweep_df([_row(params={"lookback": 60}, sharpe=1.5)])
    v = evaluate(h, df, current_lock_params={"lookback": 60})
    assert v.verdict == Verdict.KILL
    assert "not present" in v.notes


def test_evaluate_promote_path():
    h = _hyp("A", {"lookback": 66})
    folds = [("2024-01-01", "2024-06-30"), ("2024-07-01", "2024-12-31"),
             ("2025-01-01", "2025-06-30"), ("2025-07-01", "2025-12-31")]
    rows = []
    for fs, fe in folds:
        rows.append(_row(params={"lookback": 60}, sharpe=1.0,
                         fold_start=fs, fold_end=fe, n_trades=80))
        rows.append(_row(params={"lookback": 66}, sharpe=1.5,
                         fold_start=fs, fold_end=fe, n_trades=80))
    df = _make_sweep_df(rows)
    v = evaluate(h, df, current_lock_params={"lookback": 60})
    assert v.verdict == Verdict.PROMOTE
    assert v.gate_passed
    assert v.sharpe_uplift_pct is not None
    assert v.sharpe_uplift_pct >= DEFAULT_MIN_UPLIFT_PCT


def test_evaluate_hold_when_no_lock_baseline():
    h = _hyp("A", {"lookback": 66})
    folds = [("2024-01-01", "2024-06-30"), ("2024-07-01", "2024-12-31"),
             ("2025-01-01", "2025-06-30"), ("2025-07-01", "2025-12-31")]
    rows = [_row(params={"lookback": 66}, sharpe=1.5, fold_start=fs, fold_end=fe, n_trades=60)
            for fs, fe in folds]
    df = _make_sweep_df(rows)
    v = evaluate(h, df)
    assert v.verdict == Verdict.HOLD
    assert "no lock baseline" in v.notes


def test_evaluate_hold_when_uplift_too_small():
    h = _hyp("A", {"lookback": 66})
    folds = [("2024-01-01", "2024-06-30"), ("2024-07-01", "2024-12-31"),
             ("2025-01-01", "2025-06-30"), ("2025-07-01", "2025-12-31")]
    rows = []
    for fs, fe in folds:
        rows.append(_row(params={"lookback": 60}, sharpe=1.40,
                         fold_start=fs, fold_end=fe, n_trades=60))
        rows.append(_row(params={"lookback": 66}, sharpe=1.45,
                         fold_start=fs, fold_end=fe, n_trades=60))
    df = _make_sweep_df(rows)
    v = evaluate(h, df, current_lock_params={"lookback": 60})
    assert v.verdict == Verdict.HOLD
    assert "uplift" in v.notes


def test_evaluate_kill_when_gate_fails():
    h = _hyp("A", {"lookback": 66})
    rows = [_row(params={"lookback": 66}, sharpe=0.4, n_trades=50,
                 fold_start="a", fold_end="b")]
    df = _make_sweep_df(rows)
    v = evaluate(h, df, current_lock_params={"lookback": 60})
    assert v.verdict == Verdict.KILL
    assert v.gate_failures


def test_evaluate_carve_out_for_zerodte():
    h = _hyp("0DTE", {"defensive_sigma": 1.0})
    folds = [("2024-01-01", "2024-06-30"), ("2024-07-01", "2024-12-31"),
             ("2025-01-01", "2025-06-30"), ("2025-07-01", "2025-12-31")]
    rows = []
    for fs, fe in folds:
        # 0DTE carve-out requires sharpe >= 1.20
        rows.append(_row(params={"defensive_sigma": 1.5}, sharpe=1.0, hit=0.70,
                         max_dd=0.05, fold_start=fs, fold_end=fe, n_trades=80))
        rows.append(_row(params={"defensive_sigma": 1.0}, sharpe=1.10, hit=0.70,
                         max_dd=0.05, fold_start=fs, fold_end=fe, n_trades=80))
    df = _make_sweep_df(rows)
    v = evaluate(h, df, current_lock_params={"defensive_sigma": 1.5})
    # sharpe 1.10 < 1.20 carve-out floor => KILL
    assert v.verdict == Verdict.KILL


def test_evaluate_oos_is_floor_blocks_promote():
    h = _hyp("A", {"lookback": 66})
    folds = [("a1", "b1"), ("a2", "b2"), ("a3", "b3"), ("a4", "b4")]
    rows = []
    # IS half (folds 0,1) high; OOS half (folds 2,3) very low → fails OOS/IS floor
    for i, (fs, fe) in enumerate(folds):
        is_part = i < 2
        s_lock = 1.0 if is_part else 0.5  # ensures all folds positive but oos<<is
        s_prop = 2.0 if is_part else 0.5
        rows.append(_row(params={"lookback": 60}, sharpe=s_lock, n_trades=80,
                         fold_start=fs, fold_end=fe))
        rows.append(_row(params={"lookback": 66}, sharpe=s_prop, n_trades=80,
                         fold_start=fs, fold_end=fe))
    df = _make_sweep_df(rows)
    v = evaluate(h, df, current_lock_params={"lookback": 60})
    assert v.verdict == Verdict.HOLD
    # uplift IS huge but OOS/IS<<0.7
    assert v.oos_is_ratio is not None
    assert v.oos_is_ratio < DEFAULT_OOS_IS_FLOOR


def test_evaluate_walk_forward_failure_kills():
    h = _hyp("A", {"lookback": 66})
    folds = [("a1", "b1"), ("a2", "b2"), ("a3", "b3"), ("a4", "b4")]
    rows = []
    for i, (fs, fe) in enumerate(folds):
        s = 1.5 if i < 3 else -0.2  # last fold negative
        rows.append(_row(params={"lookback": 66}, sharpe=s, n_trades=80,
                         fold_start=fs, fold_end=fe))
    df = _make_sweep_df(rows)
    v = evaluate(h, df, current_lock_params=None)
    assert v.verdict == Verdict.KILL
    assert any("walk_forward" in f for f in v.gate_failures)


def test_sleeve_thresholds_default_present():
    assert "_default" in SLEEVE_THRESHOLDS
    assert SLEEVE_THRESHOLDS["0DTE"]["sharpe"] == 1.20


def test_evaluate_respects_threshold_override():
    h = _hyp("A", {"lookback": 66})
    folds = [("a1", "b1"), ("a2", "b2"), ("a3", "b3"), ("a4", "b4")]
    rows = [_row(params={"lookback": 66}, sharpe=0.6, n_trades=80,
                 fold_start=fs, fold_end=fe) for fs, fe in folds]
    df = _make_sweep_df(rows)
    # Drop floor to 0.5 → gate would pass
    override = {"A": {"sharpe": 0.5, "max_dd": 0.20, "hit": 0.50, "pf": 1.20}}
    v = evaluate(h, df, current_lock_params=None, thresholds_by_sleeve=override)
    assert v.gate_passed
