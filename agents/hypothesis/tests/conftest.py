"""Shared fixtures."""

from __future__ import annotations

import datetime
from collections.abc import Iterable

import pandas as pd
import pytest

from optionsr_hypothesis.models import Hypothesis, ProposalSource, RunRecord, Verdict
from optionsr_hypothesis.proposer import SleeveSnapshot

UTC = datetime.UTC


@pytest.fixture
def now() -> datetime.datetime:
    return datetime.datetime(2026, 5, 2, 6, 0, tzinfo=UTC)


@pytest.fixture
def snapshot_a() -> SleeveSnapshot:
    return SleeveSnapshot(
        sleeve_id="A",
        current_lock={
            "lookback": 60,
            "ema_fib_variant": 21,
            "ensemble_agreement_pct": 0.70,
        },
        last_30d_sharpe=0.85,
        locked_sharpe=1.10,
        closest_failing_gate="sharpe",
        realised_vol_30d=0.20,
        training_regime_vol=0.18,
        gate_observed={"sharpe": 0.85, "hit_rate": 0.52, "max_dd": 0.15, "profit_factor": 1.30},
    )


@pytest.fixture
def snapshot_mr() -> SleeveSnapshot:
    return SleeveSnapshot(
        sleeve_id="MR",
        current_lock={
            "lookback": 5,
            "rsi_lower": 30,
            "rsi_upper": 70,
            "bb_period": 20,
        },
        last_30d_sharpe=1.50,
        locked_sharpe=1.10,
        closest_failing_gate="hit_rate",
        realised_vol_30d=0.30,
        training_regime_vol=0.18,
        gate_observed={"sharpe": 1.50, "hit_rate": 0.45, "max_dd": 0.12, "profit_factor": 1.40},
    )


@pytest.fixture
def hyp_for_a(snapshot_a: SleeveSnapshot) -> Hypothesis:
    return Hypothesis(
        sleeve_id="A",
        source=ProposalSource.BAYESIAN,
        param_delta={"lookback": 66},
        rationale="local nudge",
        expected_improvement=0.05,
        risk_to_existing_lock="low",
    )


@pytest.fixture
def history_empty() -> list[RunRecord]:
    return []


def make_history(
    sleeve: str = "A",
    *,
    days_ago: int,
    verdict: Verdict = Verdict.PROMOTE,
    count: int = 1,
    now_dt: datetime.datetime | None = None,
) -> list[RunRecord]:
    base = now_dt or datetime.datetime.now(tz=UTC)
    out: list[RunRecord] = []
    for i in range(count):
        ts = base - datetime.timedelta(days=days_ago, hours=i)
        out.append(
            RunRecord(
                sleeve_id=sleeve,
                hypothesis_id=f"hyp-{i:04d}",
                verdict=verdict,
                created_at=ts.isoformat(),
            )
        )
    return out


@pytest.fixture
def sweep_two_param_sets() -> pd.DataFrame:
    """A sweep df with one row for the lock and one row for the proposed params."""
    rows = []
    base_lock = {"lookback": 60, "ema_fib_variant": 21, "ensemble_agreement_pct": 0.70}
    proposed = {**base_lock, "lookback": 66}
    folds = [("2024-01-01", "2024-06-30"), ("2024-07-01", "2024-12-31"),
             ("2025-01-01", "2025-06-30"), ("2025-07-01", "2025-12-31")]
    import json as _json
    for fs, fe in folds:
        rows.append({
            "symbol": "SPY", "sleeve": "A",
            "fold_start": fs, "fold_end": fe,
            "params": _json.dumps(base_lock, sort_keys=True),
            "n_trades": 60, "sharpe": 1.05,
            "hit_rate": 0.52, "pnl": 0.04, "max_dd": 0.10,
        })
        rows.append({
            "symbol": "SPY", "sleeve": "A",
            "fold_start": fs, "fold_end": fe,
            "params": _json.dumps(proposed, sort_keys=True),
            "n_trades": 60, "sharpe": 1.40,
            "hit_rate": 0.55, "pnl": 0.06, "max_dd": 0.10,
        })
    return pd.DataFrame(rows)


def fake_history_seq(records: Iterable[RunRecord]) -> list[RunRecord]:
    return list(records)
