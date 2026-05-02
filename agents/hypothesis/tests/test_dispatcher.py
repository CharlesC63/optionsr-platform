from __future__ import annotations

import json
from typing import Any

import pandas as pd
import pytest

from optionsr_hypothesis.dispatcher import (
    CostCapExceeded,
    DispatchConfig,
    Dispatcher,
    DispatchResult,
)
from optionsr_hypothesis.models import Hypothesis, NightlyBudget, ProposalSource


def _hyp(delta: dict) -> Hypothesis:
    return Hypothesis(
        sleeve_id="A",
        source=ProposalSource.BAYESIAN,
        param_delta=delta,
        rationale="r",
        expected_improvement=0.05,
        risk_to_existing_lock="low",
    )


def _fake_sweep(records: list[dict]):
    def inner(sleeve, universe, param_grid, folds, *, override_cost_cap=False, cost_cap=50_000):
        return pd.DataFrame.from_records(records)
    return inner


def test_dispatch_runs_under_budget():
    config = DispatchConfig(
        universe=["SPY"],
        folds=[("2024-01-01", "2024-06-30")],
        cost_per_job_usd=0.001,
    )
    budget = NightlyBudget()
    sweep = _fake_sweep([
        {"params": json.dumps({"lookback": 60}, sort_keys=True), "sharpe": 1.0,
         "max_dd": 0.1, "hit_rate": 0.55, "pnl": 0.02, "n_trades": 50,
         "fold_start": "2024-01-01", "fold_end": "2024-06-30"},
        {"params": json.dumps({"lookback": 66}, sort_keys=True), "sharpe": 1.4,
         "max_dd": 0.1, "hit_rate": 0.55, "pnl": 0.03, "n_trades": 50,
         "fold_start": "2024-01-01", "fold_end": "2024-06-30"},
    ])
    d = Dispatcher(sweep, config, budget)
    h = _hyp({"lookback": 66})
    result = d.dispatch(h, current_lock={"lookback": 60})
    assert isinstance(result, DispatchResult)
    assert result.cost_usd > 0
    assert budget.spent_usd == result.cost_usd
    assert not result.df.empty


def test_dispatch_rejects_overage_per_hypothesis():
    config = DispatchConfig(
        universe=["A"] * 50_000,
        folds=[("2024-01-01", "2024-06-30")],
        cost_per_job_usd=0.001,
    )
    budget = NightlyBudget()
    d = Dispatcher(_fake_sweep([]), config, budget)
    h = _hyp({"lookback": 66})
    with pytest.raises(CostCapExceeded):
        d.dispatch(h, current_lock={"lookback": 60})


def test_dispatch_rejects_when_global_budget_full():
    config = DispatchConfig(
        universe=["SPY"] * 100,
        folds=[("2024-01-01", "2024-06-30")] * 10,
        cost_per_job_usd=0.005,
    )
    # 100*1*10*$0.005 = $5 per call. Budget cap is $75.
    budget = NightlyBudget()
    budget.spent_usd = 73.0  # only $2 remaining
    d = Dispatcher(_fake_sweep([]), config, budget)
    h = _hyp({"lookback": 66})
    with pytest.raises(CostCapExceeded):
        d.dispatch(h, current_lock={"lookback": 60})


def test_estimate_cost_returns_jobs_and_dollars():
    config = DispatchConfig(
        universe=["SPY", "QQQ"],
        folds=[("a", "b")],
        cost_per_job_usd=0.01,
    )
    d = Dispatcher(_fake_sweep([]), config, NightlyBudget())
    h = _hyp({"lookback": 66})
    cost, jobs = d.estimate_cost(h)
    # Without a base, grid is single cell.
    assert jobs == 2 * 1 * 1
    assert cost == jobs * 0.01


def test_dispatch_param_grid_uses_lock_when_provided():
    captured: dict[str, Any] = {}

    def sweep(sleeve, universe, param_grid, folds, **kwargs):
        captured["grid"] = list(param_grid)
        return pd.DataFrame()

    config = DispatchConfig(universe=["SPY"], folds=[("a", "b")])
    d = Dispatcher(sweep, config, NightlyBudget())
    h = _hyp({"lookback": 66})
    d.dispatch(h, current_lock={"lookback": 60, "ema_fib_variant": 21})
    grid = captured["grid"]
    assert {"lookback": 60, "ema_fib_variant": 21} in grid
    assert {"lookback": 66, "ema_fib_variant": 21} in grid


def test_dispatch_param_grid_empty_lock_single_cell():
    captured: dict[str, Any] = {}

    def sweep(sleeve, universe, param_grid, folds, **kwargs):
        captured["grid"] = list(param_grid)
        return pd.DataFrame()

    config = DispatchConfig(universe=["SPY"], folds=[("a", "b")])
    d = Dispatcher(sweep, config, NightlyBudget())
    h = _hyp({"lookback": 66})
    d.dispatch(h, current_lock={})
    grid = captured["grid"]
    assert grid == [{"lookback": 66}]
