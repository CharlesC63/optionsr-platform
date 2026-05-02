from __future__ import annotations

import json
from typing import Any

import pandas as pd

from optionsr_hypothesis.models import NightlyBudget, RunRecord, Verdict
from optionsr_hypothesis.nightly import NightlyContext, NightlyResult, run_nightly
from optionsr_hypothesis.proposer import SleeveSnapshot


class _FakeState:
    def __init__(self, paused: bool = False) -> None:
        self._paused = paused
        self.records: list[RunRecord] = []

    def is_paused(self) -> bool:
        return self._paused

    def append_run(self, record: RunRecord) -> None:
        self.records.append(record)

    def write_artifact(self, key: str, body: bytes, *, content_type: str = "text/csv") -> str:
        return f"s3://test/{key}"


class _FakePR:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._n = 0

    def open_pr(self, *, repo, base, head, title, body, labels) -> str:
        self._n += 1
        self.calls.append({"head": head, "title": title})
        return f"https://github.com/{repo}/pull/{self._n}"


_LOCK_BASE = {"lookback": 60, "ema_fib_variant": 21, "ensemble_agreement_pct": 0.70}


def _strong_sweep(sleeve, universe, param_grid, folds, **kwargs) -> pd.DataFrame:
    rows = []
    for grid in param_grid:
        is_proposed = any(grid.get(k) != v for k, v in _LOCK_BASE.items())
        for i, (fs, fe) in enumerate(folds):
            # Slight per-fold variation so OOS/IS ratio computes to ~1.0
            sharpe = (1.55 if is_proposed else 1.0) + 0.01 * i
            rows.append({
                "params": json.dumps(grid, sort_keys=True),
                "sharpe": sharpe,
                "max_dd": 0.10,
                "hit_rate": 0.55,
                "pnl": 0.05,
                "n_trades": 80,
                "fold_start": fs,
                "fold_end": fe,
                "sleeve": sleeve,
                "symbol": "SPY",
            })
    return pd.DataFrame(rows)


def _make_snapshot() -> SleeveSnapshot:
    return SleeveSnapshot(
        sleeve_id="A",
        current_lock={"lookback": 60, "ema_fib_variant": 21,
                      "ensemble_agreement_pct": 0.70},
        last_30d_sharpe=0.85,
        locked_sharpe=1.10,
        closest_failing_gate="sharpe",
        realised_vol_30d=0.18,
        training_regime_vol=0.18,
        gate_observed={"sharpe": 0.85},
    )


def _ctx(**overrides) -> NightlyContext:
    base = NightlyContext(
        snapshots=[_make_snapshot()],
        locks={"A": {"lookback": 60, "ema_fib_variant": 21,
                     "ensemble_agreement_pct": 0.70}},
        history=[],
        blackout_sleeves=[],
        vix_close=18.0,
        state=_FakeState(),
        sweep_callable=_strong_sweep,
        universe=["SPY"],
        folds=[("a1", "b1"), ("a2", "b2"), ("a3", "b3"), ("a4", "b4")],
        repo="o/r",
        pr_backend=_FakePR(),
        budget=NightlyBudget(),
    )
    for k, v in overrides.items():
        setattr(base, k, v)
    return base


def test_nightly_skipped_on_pause():
    ctx = _ctx(state=_FakeState(paused=True))
    result = run_nightly(ctx)
    assert isinstance(result, NightlyResult)
    assert result.skipped
    assert "pause" in result.skipped_reason


def test_nightly_skipped_on_high_vix():
    ctx = _ctx(vix_close=42.0)
    result = run_nightly(ctx)
    assert result.skipped
    assert "VIX" in result.skipped_reason


def test_nightly_promotes_strong_proposal():
    pr = _FakePR()
    ctx = _ctx(pr_backend=pr)
    result = run_nightly(ctx)
    assert not result.skipped
    assert result.proposals > 0
    # At least one promoted PR opened
    assert result.promoted >= 1
    assert pr.calls


def test_nightly_dry_run_opens_no_pr():
    pr = _FakePR()
    ctx = _ctx(pr_backend=pr, dry_run=True)
    result = run_nightly(ctx)
    assert pr.calls == []
    # Dry-run downgrades any would-be promote into HOLD for accounting.
    assert result.promoted == 0


def test_nightly_records_audit_for_every_proposal():
    state = _FakeState()
    ctx = _ctx(state=state)
    result = run_nightly(ctx)
    assert len(state.records) == result.proposals


def test_nightly_kills_when_dispatcher_overruns():
    """Force a CostCapExceeded by tiny budget."""
    budget = NightlyBudget(per_hypothesis_usd=0.0001, per_night_usd=0.0001)
    ctx = _ctx(budget=budget)
    result = run_nightly(ctx)
    assert result.killed > 0
