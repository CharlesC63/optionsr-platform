"""Walk-forward harness — Wave-4 deterministic mock.

Distinct from :mod:`signal_research.harnesses.backtest` only by the
``harness_id`` it stamps and a small post-hoc haircut on Sharpe / win
rate that emulates out-of-sample degradation (the typical 10-25% Sharpe
loss between IS and OOS).  Same deterministic-from-hash contract.

Quant-K replaces this with the real walk-forward runner in Wave-5.
"""

from __future__ import annotations

import logging

from signal_research.harnesses.backtest import (
    HarnessRequest,
    HarnessResult,
    run_backtest,
)

logger = logging.getLogger(__name__)

HARNESS_ID: str = "walk_forward.v1"

# Out-of-sample haircuts — empirical guidance from the Lead Quant board.
_SHARPE_HAIRCUT_RATIO: float = 0.85
_WIN_RATE_HAIRCUT_PP: float = 0.02


def run_walk_forward(request: HarnessRequest) -> HarnessResult:
    """Run the deterministic-mock walk-forward harness.

    Args:
        request: The harness request.

    Returns:
        A :class:`HarnessResult` derived from the backtest result with a
        small OOS haircut applied to Sharpe and win-rate.  Same input →
        same output.
    """
    base = run_backtest(request)
    new_sharpe = round(base.sharpe * _SHARPE_HAIRCUT_RATIO, 4)
    new_win_rate = round(max(0.0, base.win_rate - _WIN_RATE_HAIRCUT_PP), 4)
    new_deflated_sharpe = (
        round(base.deflated_sharpe * _SHARPE_HAIRCUT_RATIO, 4)
        if base.deflated_sharpe is not None
        else None
    )
    out = HarnessResult(
        n_trades=base.n_trades,
        win_rate=new_win_rate,
        avg_R=base.avg_R,
        sharpe=new_sharpe,
        max_dd=base.max_dd,
        kelly_fraction=base.kelly_fraction,
        deflated_sharpe=new_deflated_sharpe,
        pbo=base.pbo,
        harness_id=HARNESS_ID,
    )
    logger.debug(
        "walk_forward_harness_complete",
        extra={
            "strategy_id": request.strategy_id,
            "sleeve_id": request.sleeve_id,
            "sharpe_is": base.sharpe,
            "sharpe_oos": out.sharpe,
        },
    )
    return out
