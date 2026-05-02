"""Tests for ``research.sleeves.sleeve_m``.

100% line + branch coverage of the sleeve M kernel, covering:

* locked OTM band, universe, fold layout
* param-grid stride trim (target reached) and unbounded path (target=0)
* synthetic kernel determinism + deterministic kernel-version stamp
* run_local_sweep happy path with a tiny grid
* evaluate_param_set (every fail branch + pass branch)
* aggregate_per_param empty + non-empty
* evaluate_all happy path + empty df
* evaluate_tail_hedge_for_param thin wrapper
* OOS/IS ratio fallback paths (single-fold group, zero IS PnL)
"""

from __future__ import annotations

import json
import math

import pandas as pd
import pytest
from research.gates.tail_hedge_effectiveness import SLEEVE_M_ANNUAL_COST_CAP
from research.sleeves.sleeve_m import (
    OTM_BAND_CEILING,
    OTM_BAND_FLOOR,
    SLEEVE_M_FOLDS,
    SLEEVE_M_UNIVERSE,
    SleeveMThresholds,
    _oos_is_ratio,  # type: ignore[attr-defined]
    aggregate_per_param,
    build_param_grid,
    evaluate_all,
    evaluate_param_set,
    evaluate_tail_hedge_for_param,
    expand_jobs,
    run_local_sweep,
    sleeve_m_thresholds,
    synthetic_backtest_one,
)


def test_locked_constants() -> None:
    assert OTM_BAND_FLOOR == 0.10
    assert OTM_BAND_CEILING == 0.30
    assert len(SLEEVE_M_UNIVERSE) == 6
    assert len(SLEEVE_M_FOLDS) == 5


def test_default_thresholds() -> None:
    th = sleeve_m_thresholds()
    assert th.sharpe_floor == 0.0
    assert th.sample_floor == 80
    assert th.profit_factor_floor == 1.0
    assert th.annual_cost_cap == SLEEVE_M_ANNUAL_COST_CAP
    assert th.tail_decile_hit_floor == 0.70


def test_build_param_grid_strides_to_target() -> None:
    grid = build_param_grid(target=180)
    assert 1 <= len(grid) <= 180
    for cell in grid:
        assert OTM_BAND_FLOOR <= cell["otm_band"] <= OTM_BAND_CEILING
        assert cell["time_stop"] < cell["dte"]


def test_build_param_grid_target_zero_returns_full_grid() -> None:
    full = build_param_grid(target=0)
    strided = build_param_grid(target=180)
    assert len(full) >= len(strided)


def test_synthetic_backtest_one_is_deterministic() -> None:
    grid = build_param_grid(target=180)[:1]
    fold = SLEEVE_M_FOLDS[0]
    a = synthetic_backtest_one("VIX_CALL", grid[0], fold)
    b = synthetic_backtest_one("VIX_CALL", grid[0], fold)
    assert a.to_record() == b.to_record()
    assert a.kernel_version == "0.0.1-synthetic"


def test_run_local_sweep_returns_expected_shape() -> None:
    grid = build_param_grid(target=180)[:2]
    df = run_local_sweep(
        universe=SLEEVE_M_UNIVERSE[:2],
        grid=grid,
        folds=SLEEVE_M_FOLDS[:2],
    )
    assert len(df) == 2 * 2 * 2
    for column in (
        "symbol",
        "sleeve",
        "fold_start",
        "fold_end",
        "params",
        "sharpe",
        "annualised_cost",
        "tail_decile_hit_rate",
        "tail_count",
        "tail_profit_factor",
    ):
        assert column in df.columns


def test_expand_jobs_produces_full_cartesian() -> None:
    grid = [{"otm_band": 0.10, "dte": 30, "profit_take": 1.0, "time_stop": 7}]
    jobs = list(expand_jobs(SLEEVE_M_UNIVERSE[:2], grid, SLEEVE_M_FOLDS[:2]))
    assert len(jobs) == 2 * 1 * 2


def test_evaluate_param_set_empty_group() -> None:
    verdict = evaluate_param_set(pd.DataFrame())
    assert not verdict.passed
    assert "empty_group" in verdict.failing_gates


def _frame_for(values: dict[str, list[float | int | str]]) -> pd.DataFrame:
    return pd.DataFrame(values)


def test_evaluate_param_set_detects_every_failure() -> None:
    base = pd.DataFrame(
        {
            "params": ["{}"] * 5,
            "symbol": [f"S{i}" for i in range(5)],
            "fold_start": [f"2024-0{i + 1}-01" for i in range(5)],
            "fold_end": [f"2024-0{i + 2}-01" for i in range(5)],
            "n_trades": [10, 10, 10, 10, 10],
            "sharpe": [0.0, 0.0, 0.0, 0.0, 0.0],
            "hit_rate": [0.05, 0.05, 0.05, 0.05, 0.05],
            "pnl": [-0.01, -0.01, -0.01, -0.01, -0.01],
            "max_dd": [0.05] * 5,
            "annualised_cost": [0.05] * 5,
            "tail_decile_hit_rate": [0.0] * 5,
            "tail_count": [1, 1, 1, 1, 1],
            "tail_profit_factor": [0.0] * 5,
            "kernel_version": ["0.0.1-synthetic"] * 5,
        }
    )
    verdict = evaluate_param_set(base)
    expected_failures = {
        "sample_size",
        "hit_rate",
        "profit_factor",
        "annualised_cost",
        "tail_sample_size",
        "tail_decile_hit_rate",
        "tail_profit_factor",
    }
    assert expected_failures.issubset(set(verdict.failing_gates))
    assert not verdict.passed


def test_evaluate_param_set_passes_when_all_relaxed_gates_satisfied() -> None:
    frame = pd.DataFrame(
        {
            "params": ["{}"] * 5,
            "symbol": ["A", "B", "C", "D", "E"],
            "fold_start": [
                "2021-01-01",
                "2024-01-01",
                "2025-01-01",
                "2025-04-01",
                "2025-07-01",
            ],
            "fold_end": [
                "2024-01-01",
                "2025-01-01",
                "2025-04-01",
                "2025-07-01",
                "2025-10-01",
            ],
            "n_trades": [50] * 5,
            "sharpe": [0.0] * 5,
            "hit_rate": [0.4] * 5,
            "pnl": [0.10, 0.10, 0.10, 0.10, 0.10],
            "max_dd": [0.0] * 5,
            "annualised_cost": [0.005] * 5,
            "tail_decile_hit_rate": [0.85] * 5,
            "tail_count": [25, 25, 25, 25, 25],
            "tail_profit_factor": [2.0] * 5,
            "kernel_version": ["0.0.1-synthetic"] * 5,
        }
    )
    verdict = evaluate_param_set(frame)
    assert verdict.passed, verdict.failing_gates


def test_aggregate_per_param_empty_and_nonempty() -> None:
    assert aggregate_per_param(pd.DataFrame()).empty
    grid = build_param_grid(target=180)[:2]
    df = run_local_sweep(universe=SLEEVE_M_UNIVERSE[:2], grid=grid, folds=SLEEVE_M_FOLDS[:2])
    out = aggregate_per_param(df)
    assert "median_sharpe" in out.columns


def test_evaluate_all_empty_returns_empty() -> None:
    verdicts, passed = evaluate_all(pd.DataFrame())
    assert verdicts == []
    assert passed == 0


def test_evaluate_all_runs_against_synthetic_sweep() -> None:
    grid = build_param_grid(target=180)[:2]
    df = run_local_sweep(
        universe=SLEEVE_M_UNIVERSE[:2],
        grid=grid,
        folds=SLEEVE_M_FOLDS[:2],
    )
    verdicts, passed = evaluate_all(df)
    assert verdicts
    assert passed == 0


def test_evaluate_tail_hedge_for_param_wrapper() -> None:
    out = evaluate_tail_hedge_for_param(
        sleeve_pnl=[0.1, -0.01] * 100,
        book_pnl=[-0.05, 0.01] * 100,
        annualised_cost=0.012,
    )
    assert "tail_count" in out.summary


def test_oos_is_ratio_single_fold_falls_to_zero() -> None:
    frame = pd.DataFrame({"fold_start": ["2024-01-01"], "pnl": [0.1]})
    assert _oos_is_ratio(frame) == 0.0


def test_oos_is_ratio_zero_is_pnl_with_negative_oos() -> None:
    frame = pd.DataFrame({"fold_start": ["2024-01-01", "2024-02-01"], "pnl": [0.0, -0.1]})
    assert _oos_is_ratio(frame) == 0.0


def test_oos_is_ratio_zero_is_pnl_with_positive_oos() -> None:
    frame = pd.DataFrame({"fold_start": ["2024-01-01", "2024-02-01"], "pnl": [0.0, 0.1]})
    assert _oos_is_ratio(frame) == math.inf


def test_oos_is_ratio_normal_case() -> None:
    frame = pd.DataFrame({"fold_start": ["2024-01-01", "2024-02-01"], "pnl": [0.5, 0.25]})
    assert _oos_is_ratio(frame) == 0.5


def test_thresholds_dataclass_immutable() -> None:
    th = SleeveMThresholds()
    with pytest.raises(AttributeError):
        th.sharpe_floor = 1.0  # type: ignore[misc]


def test_synthetic_kernel_emits_json_serializable_params() -> None:
    grid = build_param_grid(target=180)[:1]
    record = synthetic_backtest_one("VIX_CALL", grid[0], SLEEVE_M_FOLDS[0]).to_record()
    parsed = json.loads(record["params"])
    assert "otm_band" in parsed


def test_param_set_verdict_to_dict_has_expected_keys() -> None:
    frame = pd.DataFrame(
        {
            "params": ["{}"] * 5,
            "symbol": ["A", "B", "C", "D", "E"],
            "fold_start": [
                "2021-01-01",
                "2024-01-01",
                "2025-01-01",
                "2025-04-01",
                "2025-07-01",
            ],
            "fold_end": [
                "2024-01-01",
                "2025-01-01",
                "2025-04-01",
                "2025-07-01",
                "2025-10-01",
            ],
            "n_trades": [50] * 5,
            "sharpe": [0.0] * 5,
            "hit_rate": [0.4] * 5,
            "pnl": [0.10, 0.10, 0.10, 0.10, 0.10],
            "max_dd": [0.0] * 5,
            "annualised_cost": [0.005] * 5,
            "tail_decile_hit_rate": [0.85] * 5,
            "tail_count": [25, 25, 25, 25, 25],
            "tail_profit_factor": [2.0] * 5,
            "kernel_version": ["0.0.1-synthetic"] * 5,
        }
    )
    verdict = evaluate_param_set(frame)
    payload = verdict.to_dict()
    for key in (
        "params_key",
        "passed",
        "failing_gates",
        "n_trades",
        "hit_rate",
        "profit_factor",
        "sharpe",
        "annualised_cost",
        "oos_is_ratio",
        "tail_gate",
    ):
        assert key in payload


def test_evaluate_all_counts_passing_param_sets() -> None:
    """A hand-crafted frame with one passing param + one failing param."""

    pass_rows = [
        {
            "params": '{"a":1}',
            "symbol": s,
            "fold_start": fs,
            "fold_end": fe,
            "n_trades": 50,
            "sharpe": 0.0,
            "hit_rate": 0.4,
            "pnl": 0.10,
            "max_dd": 0.0,
            "annualised_cost": 0.005,
            "tail_decile_hit_rate": 0.85,
            "tail_count": 25,
            "tail_profit_factor": 2.0,
            "kernel_version": "0.0.1-synthetic",
        }
        for s, fs, fe in zip(
            ["A", "B", "C", "D", "E"],
            [
                "2021-01-01",
                "2024-01-01",
                "2025-01-01",
                "2025-04-01",
                "2025-07-01",
            ],
            [
                "2024-01-01",
                "2025-01-01",
                "2025-04-01",
                "2025-07-01",
                "2025-10-01",
            ],
            strict=True,
        )
    ]
    fail_rows = [
        {
            "params": '{"a":2}',
            "symbol": s,
            "fold_start": fs,
            "fold_end": fe,
            "n_trades": 5,
            "sharpe": 0.0,
            "hit_rate": 0.0,
            "pnl": -0.05,
            "max_dd": 0.10,
            "annualised_cost": 0.05,
            "tail_decile_hit_rate": 0.0,
            "tail_count": 0,
            "tail_profit_factor": 0.0,
            "kernel_version": "0.0.1-synthetic",
        }
        for s, fs, fe in zip(
            ["A", "B"],
            ["2024-01-01", "2025-01-01"],
            ["2025-01-01", "2025-04-01"],
            strict=True,
        )
    ]
    frame = pd.DataFrame(pass_rows + fail_rows)
    verdicts, passed = evaluate_all(frame)
    assert len(verdicts) == 2
    assert passed == 1


def test_profit_factor_no_losses_no_wins_returns_zero() -> None:
    from research.sleeves.sleeve_m import _profit_factor as pf_fn  # type: ignore[attr-defined]

    out = pf_fn(pd.Series([0.0, 0.0, 0.0]))
    assert out == 0.0


def test_safe_sharpe_empty_and_zero_std() -> None:
    from research.sleeves.sleeve_m import _safe_sharpe  # type: ignore[attr-defined]

    assert _safe_sharpe(pd.Series([], dtype=float)) == 0.0
    assert _safe_sharpe(pd.Series([0.5, 0.5, 0.5])) == 0.0


def test_evaluate_param_set_oos_is_ratio_fail_branch() -> None:
    """High IS PnL, low OOS PnL trips the oos_is_ratio failure path."""

    frame = pd.DataFrame(
        {
            "params": ["{}"] * 5,
            "symbol": ["A", "B", "C", "D", "E"],
            "fold_start": [
                "2021-01-01",
                "2024-01-01",
                "2025-01-01",
                "2025-04-01",
                "2025-07-01",
            ],
            "fold_end": [
                "2024-01-01",
                "2025-01-01",
                "2025-04-01",
                "2025-07-01",
                "2025-10-01",
            ],
            "n_trades": [50] * 5,
            "sharpe": [0.0] * 5,
            "hit_rate": [0.4] * 5,
            "pnl": [1.0, 0.05, 0.05, 0.05, 0.05],
            "max_dd": [0.0] * 5,
            "annualised_cost": [0.005] * 5,
            "tail_decile_hit_rate": [0.85] * 5,
            "tail_count": [25, 25, 25, 25, 25],
            "tail_profit_factor": [2.0] * 5,
            "kernel_version": ["0.0.1-synthetic"] * 5,
        }
    )
    verdict = evaluate_param_set(frame)
    assert "oos_is_ratio" in verdict.failing_gates
