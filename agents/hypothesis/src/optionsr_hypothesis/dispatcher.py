"""Dispatch a hypothesis to a Modal walk-forward sweep.

The dispatcher is a thin shim over ``libs/optionsr_compute/modal_runner``
(``run_sweep``). Two responsibilities:

1. Translate a :class:`Hypothesis` into the (universe, param_grid, folds)
   tuple ``run_sweep`` expects.
2. Refuse any sweep that would breach the per-hypothesis or nightly
   cost cap.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import pandas as pd

from optionsr_hypothesis.models import Hypothesis, NightlyBudget

logger = logging.getLogger(__name__)


# Per-job cost estimate (USD). The Modal runner caps job count, but the
# dispatcher caps dollars — they are not the same constraint.
DEFAULT_COST_PER_JOB_USD = 0.005


class SweepCallable(Protocol):
    def __call__(
        self,
        sleeve: str,
        universe: Sequence[str],
        param_grid: Sequence[dict[str, Any]],
        folds: Sequence[tuple[str, str]],
        *,
        override_cost_cap: bool = False,
        cost_cap: int = ...,
    ) -> pd.DataFrame: ...


@dataclass(frozen=True)
class DispatchResult:
    hypothesis_id: str
    sleeve_id: str
    df: pd.DataFrame
    cost_usd: float
    job_count: int


@dataclass(frozen=True)
class DispatchConfig:
    universe: Sequence[str]
    folds: Sequence[tuple[str, str]]
    cost_per_job_usd: float = DEFAULT_COST_PER_JOB_USD


class CostCapExceeded(RuntimeError):
    pass


class Dispatcher:
    """Wraps a :class:`SweepCallable` (typically ``run_sweep``) with cost caps."""

    def __init__(
        self,
        sweep: SweepCallable,
        config: DispatchConfig,
        budget: NightlyBudget,
    ) -> None:
        self._sweep = sweep
        self._config = config
        self.budget = budget

    def estimate_cost(self, hypothesis: Hypothesis) -> tuple[float, int]:
        """Return (USD, job count) for the param grid built from the hypothesis."""
        grid = self._build_param_grid(hypothesis)
        jobs = len(self._config.universe) * len(grid) * len(self._config.folds)
        return jobs * self._config.cost_per_job_usd, jobs

    def dispatch(
        self,
        hypothesis: Hypothesis,
        *,
        current_lock: dict[str, Any],
    ) -> DispatchResult:
        cost, job_count = self.estimate_cost(hypothesis)
        if not self.budget.can_afford(cost):
            raise CostCapExceeded(
                f"hypothesis {hypothesis.hypothesis_id} would cost ${cost:.2f} "
                f"(per-hypothesis cap=${self.budget.per_hypothesis_usd}, "
                f"remaining=${self.budget.remaining():.2f})"
            )
        param_grid = self._build_param_grid(hypothesis, base=current_lock)
        df = self._sweep(
            hypothesis.sleeve_id,
            self._config.universe,
            param_grid,
            self._config.folds,
        )
        self.budget.spent_usd += cost
        logger.info(
            "dispatched %s sleeve=%s jobs=%d cost=$%.2f spent=$%.2f",
            hypothesis.hypothesis_id,
            hypothesis.sleeve_id,
            job_count,
            cost,
            self.budget.spent_usd,
        )
        return DispatchResult(
            hypothesis_id=hypothesis.hypothesis_id,
            sleeve_id=hypothesis.sleeve_id,
            df=df,
            cost_usd=cost,
            job_count=job_count,
        )

    @staticmethod
    def _build_param_grid(
        hypothesis: Hypothesis,
        *,
        base: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """A two-cell grid: current lock vs the proposed delta.

        We always test both so the evaluator can compute a ratio without
        a second sweep. ``base`` defaults to an empty dict for tests.
        """
        base = dict(base or {})
        proposed = {**base, **hypothesis.param_delta}
        if base:
            return [base, proposed]
        return [proposed]
