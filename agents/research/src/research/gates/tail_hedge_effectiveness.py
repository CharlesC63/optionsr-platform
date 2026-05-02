"""Tail-hedge effectiveness gate — Sleeve M carve-out replacing the EV gate.

Sleeve M is a long-vol overlay whose job is to **pay** for tail-event
protection. By construction it runs negative-EV in calm regimes, so
the standard 8-gate filter (positive EV, Sharpe >= 1.0, MaxDD <= 15%,
etc.) is structurally unfit. Per the §2.7 carve-out we replace the EV
gate with a **conditional payoff** test that asks the only question
that matters for an insurance leg:

    On the days the rest of the book is bleeding the most, did this
    sleeve pay?

Specifically: take the broader-equity-book daily PnL series, isolate
the worst decile of trading days (the bottom 10% by book PnL), and
require the sleeve's PnL to be **positive on >= 70% of those tail
days**. This is the :data:`TAIL_DECILE_HIT_FLOOR`.

Cost discipline is enforced separately: the loader emits an
annualised-cost statistic (gross premium spend / NAV / years) that
must stay under :data:`SLEEVE_M_ANNUAL_COST_CAP` (1.5% of NAV per
year). A sleeve that hits enough tail days but bleeds 5% per year in
premium has failed the cost gate even if the hit rate looks good.

Fail-closed semantics
---------------------

* Sample size below :data:`MIN_TAIL_SAMPLES` (= 80 tail days across
  the walk-forward window) -> automatic fail. We need enough tail
  events to trust the conditional rate.
* Hit rate on the bottom-decile tail days below
  :data:`TAIL_DECILE_HIT_FLOOR` (= 0.70) -> fail.
* Annualised cost above :data:`SLEEVE_M_ANNUAL_COST_CAP` (= 0.015) ->
  fail. Insurance that costs 2% of NAV per year is not insurance.
* Profit factor on tail-day-only PnL below 1.0 -> fail. Even if the
  hit count is high, the magnitude of the wins must justify the loss
  days.

The :class:`TailHedgeGateResult` is shaped so the existing eight-gate
plumbing (`evaluate(...).to_dict()`) can substitute this gate in for
the ``ev`` slot when the sleeve is M. The standard gates that
*structurally fail* on a long-vol sleeve (Sharpe, MaxDD, EV) are
replaced or marked NA in the manifest.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

import pandas as pd

# Locked constants — task brief 2026-05-02.
SLEEVE_M_ANNUAL_COST_CAP: Final[float] = 0.015
TAIL_DECILE_HIT_FLOOR: Final[float] = 0.70
MIN_TAIL_SAMPLES: Final[int] = 80
TAIL_DECILE_PCT: Final[float] = 0.10
TAIL_PROFIT_FACTOR_FLOOR: Final[float] = 1.0


@dataclass(frozen=True)
class TailHedgeOutcome:
    """One sub-test of the tail-hedge gate (mirrors GateOutcome shape)."""

    gate: str
    passed: bool
    observed: float
    threshold: float
    note: str = ""


@dataclass(frozen=True)
class TailHedgeGateResult:
    """Aggregate verdict for the Sleeve M tail-hedge gate."""

    passed: bool
    outcomes: tuple[TailHedgeOutcome, ...]
    summary: dict[str, float] = field(default_factory=dict)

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


def _bottom_decile_mask(book_pnl: pd.Series, decile_pct: float) -> pd.Series:
    if book_pnl.empty:
        return pd.Series([], dtype=bool)
    threshold = float(book_pnl.quantile(decile_pct))
    return book_pnl <= threshold


def _profit_factor(values: pd.Series) -> float:
    if values.empty:
        return math.nan
    wins = float(values[values > 0].sum())
    losses = float(-values[values < 0].sum())
    if losses == 0.0:
        return math.inf if wins > 0 else math.nan
    return wins / losses


def evaluate_tail_hedge(
    sleeve_pnl: Sequence[float] | pd.Series,
    book_pnl: Sequence[float] | pd.Series,
    *,
    annualised_cost: float,
    cost_cap: float = SLEEVE_M_ANNUAL_COST_CAP,
    decile_pct: float = TAIL_DECILE_PCT,
    hit_floor: float = TAIL_DECILE_HIT_FLOOR,
    min_samples: int = MIN_TAIL_SAMPLES,
    profit_factor_floor: float = TAIL_PROFIT_FACTOR_FLOOR,
) -> TailHedgeGateResult:
    """Evaluate the tail-hedge gate.

    Args:
        sleeve_pnl: Daily Sleeve M PnL aligned with ``book_pnl`` (index ignored).
        book_pnl: Daily PnL of the rest of the book (no Sleeve M). Same length.
        annualised_cost: Premium spend on Sleeve M divided by NAV divided by
            years of the walk-forward window. A direct fraction (e.g. 0.012
            for 1.2%/yr).
        cost_cap: Maximum tolerable annualised cost.
        decile_pct: Quantile boundary for the bottom-decile tail-day mask.
        hit_floor: Required hit rate on tail days.
        min_samples: Minimum tail-day count for the verdict to count.
        profit_factor_floor: Profit-factor floor on tail-day Sleeve PnL.
    """

    sleeve_series = pd.Series(sleeve_pnl, dtype=float).reset_index(drop=True)
    book_series = pd.Series(book_pnl, dtype=float).reset_index(drop=True)
    if len(sleeve_series) != len(book_series):
        raise ValueError("evaluate_tail_hedge: sleeve and book PnL series must be the same length")

    mask = _bottom_decile_mask(book_series, decile_pct)
    tail_sleeve = sleeve_series[mask.values] if mask.any() else sleeve_series.iloc[0:0]
    tail_count = len(tail_sleeve)

    hit_rate = float((tail_sleeve > 0).mean()) if tail_count > 0 else 0.0
    pf = _profit_factor(tail_sleeve)
    pf_for_summary = 0.0 if not math.isfinite(pf) else pf
    cost_pass = float(annualised_cost) <= cost_cap

    sample_pass = tail_count >= min_samples
    hit_pass = sample_pass and hit_rate >= hit_floor
    pf_pass = sample_pass and math.isfinite(pf) and pf >= profit_factor_floor

    outcomes: tuple[TailHedgeOutcome, ...] = (
        TailHedgeOutcome(
            gate="tail_sample_size",
            passed=sample_pass,
            observed=float(tail_count),
            threshold=float(min_samples),
            note=f"bottom-decile (q={decile_pct}) tail-day count",
        ),
        TailHedgeOutcome(
            gate="tail_decile_hit_rate",
            passed=hit_pass,
            observed=float(hit_rate),
            threshold=float(hit_floor),
            note="positive sleeve PnL on bottom-decile book tail days",
        ),
        TailHedgeOutcome(
            gate="tail_profit_factor",
            passed=pf_pass,
            observed=float(pf_for_summary),
            threshold=float(profit_factor_floor),
            note="profit factor on tail-day-only sleeve PnL",
        ),
        TailHedgeOutcome(
            gate="annualised_cost",
            passed=cost_pass,
            observed=float(annualised_cost),
            threshold=float(cost_cap),
            note="premium spend / NAV / years",
        ),
    )

    passed = all(o.passed for o in outcomes)
    summary = {
        "tail_count": float(tail_count),
        "tail_decile_hit_rate": float(hit_rate),
        "tail_profit_factor": float(pf_for_summary),
        "annualised_cost": float(annualised_cost),
        "decile_pct": float(decile_pct),
    }
    return TailHedgeGateResult(passed=passed, outcomes=outcomes, summary=summary)


def annualised_cost_from_premium(
    *,
    total_premium_spend: float,
    nav: float,
    days: int,
    trading_days_per_year: int = 252,
) -> float:
    """Convert raw premium spend over a window into annualised cost-of-NAV.

    annualised_cost = (premium / nav) * (trading_days_per_year / days)
    """

    if nav <= 0.0:
        raise ValueError("annualised_cost_from_premium: nav must be positive")
    if days <= 0:
        raise ValueError("annualised_cost_from_premium: days must be positive")
    return (float(total_premium_spend) / float(nav)) * (float(trading_days_per_year) / float(days))


def degrade_to_fail(reason: str) -> TailHedgeGateResult:
    """Produce a fail-closed verdict tagged with ``reason`` (used by the kernel)."""

    outcome = TailHedgeOutcome(
        gate="tail_hedge_effectiveness",
        passed=False,
        observed=float("nan") if reason else 0.0,
        threshold=float(TAIL_DECILE_HIT_FLOOR),
        note=reason or "fail-closed",
    )
    return TailHedgeGateResult(
        passed=False,
        outcomes=(outcome,),
        summary={"reason_code": float(_reason_code(reason))},
    )


_REASON_CODES: Final[dict[str, int]] = {
    "synthetic_kernel": 1,
    "no_macro_signal": 2,
    "no_book_pnl": 3,
}


def _reason_code(reason: str) -> int:
    return _REASON_CODES.get(reason, 0)


__all__ = [
    "MIN_TAIL_SAMPLES",
    "SLEEVE_M_ANNUAL_COST_CAP",
    "TAIL_DECILE_HIT_FLOOR",
    "TAIL_DECILE_PCT",
    "TAIL_PROFIT_FACTOR_FLOOR",
    "TailHedgeGateResult",
    "TailHedgeOutcome",
    "annualised_cost_from_premium",
    "degrade_to_fail",
    "evaluate_tail_hedge",
]
