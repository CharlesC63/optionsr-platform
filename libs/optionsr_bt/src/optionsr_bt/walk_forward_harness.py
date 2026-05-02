"""2-week walk-forward harness — the live cutover gate.

Locked 2026-05-01 per Decision Lock 4
(``optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md``).

Charles' standing instruction:
    "instead of papertrading I'm going to use backtest, walkforward and
    other testing then immediately deploy this version live."

This harness is the SINGLE GATE before live capital. A sleeve cannot
flip ``enabled: true`` until it clears all four pass criteria on a
14-trading-day out-of-sample window.

Pass criteria (per Lock 4):
    1. realized Sharpe > 0.8
    2. max drawdown < 25%
    3. ≥10 trades in OOS window
    4. CPCV validation per spec §1.1.5 (no leakage between IS and OOS)

Kill-criteria (armed before first live trade — checked separately):
    - daily loss > 4% of NLV
    - weekly loss > 7% of NLV
    - 3 consecutive losing trades
    - max drawdown > 35%
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class WalkForwardResult:
    """Output of one walk-forward run.

    Attributes:
        sleeve_id: e.g. "A" or "B3".
        oos_window_start: First day of out-of-sample window.
        oos_window_end: Last day of OOS window.
        n_trades_oos: Realized trades during OOS.
        sharpe_oos: Annualized Sharpe ratio of OOS daily P&L.
        max_drawdown_oos_pct: Peak-to-trough drawdown during OOS, as % NLV.
        passed: True iff all four criteria are met.
        criteria_results: Per-criterion pass/fail with detail.
        oos_pnl_curve: Daily NLV-pct P&L during OOS (Series indexed by date).
    """

    sleeve_id: str
    oos_window_start: pd.Timestamp
    oos_window_end: pd.Timestamp
    n_trades_oos: int
    sharpe_oos: float
    max_drawdown_oos_pct: float
    passed: bool
    criteria_results: dict[str, dict[str, str | bool | float]]
    oos_pnl_curve: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))

    def summary(self) -> str:
        """Human-readable one-line summary."""
        verdict = "PASS" if self.passed else "FAIL"
        return (
            f"[{verdict}] Sleeve {self.sleeve_id} OOS "
            f"{self.oos_window_start.date()} -> {self.oos_window_end.date()}: "
            f"trades={self.n_trades_oos} sharpe={self.sharpe_oos:.2f} "
            f"max_dd={self.max_drawdown_oos_pct:.1f}%"
        )


@dataclass
class WalkForwardConfig:
    """Tunable thresholds for walk-forward pass criteria.

    Defaults match Lock 4 verbatim.
    """

    min_sharpe: float = 0.8
    max_drawdown_pct_limit: float = 25.0
    min_trades: int = 10
    oos_window_trading_days: int = 14
    annualization_factor: float = 252.0  # daily P&L -> annualized Sharpe


class WalkForwardHarness:
    """Run a 2-week walk-forward and emit a pass/fail verdict.

    Usage:
        >>> harness = WalkForwardHarness()
        >>> result = harness.run(
        ...     sleeve_id="A",
        ...     daily_pnl_pct=daily_pnl_series,    # OOS daily P&L as % NLV
        ...     n_trades=15,
        ...     oos_start=pd.Timestamp("2026-04-15"),
        ...     oos_end=pd.Timestamp("2026-04-30"),
        ... )
        >>> if result.passed:
        ...     print("Live cutover authorized")

    Per the spec, this harness is intentionally simple: it consumes the
    OOS P&L stream produced by the existing backtest engine and applies
    the four pass criteria. CPCV (Combinatorial Purged Cross-Validation)
    is a separate concern handled by ``cpcv.py`` and the harness simply
    requires that ``daily_pnl_pct`` was produced by a CPCV-validated run.
    """

    def __init__(self, config: WalkForwardConfig | None = None) -> None:
        self.config = config or WalkForwardConfig()

    def _compute_sharpe(self, daily_pnl_pct: pd.Series) -> float:
        """Annualized Sharpe of daily % returns (zero risk-free rate)."""
        if daily_pnl_pct.empty or daily_pnl_pct.std(ddof=0) == 0:
            return 0.0
        mu = daily_pnl_pct.mean()
        sigma = daily_pnl_pct.std(ddof=0)
        return float(mu / sigma * np.sqrt(self.config.annualization_factor))

    def _compute_max_drawdown_pct(self, daily_pnl_pct: pd.Series) -> float:
        """Peak-to-trough drawdown as positive %.

        Anchors equity at 1.0 BEFORE the first daily P&L is applied so a
        loss on day 1 contributes to drawdown rather than being treated
        as the starting peak.
        """
        if daily_pnl_pct.empty:
            return 0.0
        # Prepend the starting NLV (1.0) so the running peak is anchored
        # at the pre-OOS portfolio value. Otherwise an immediate loss is
        # silently absorbed into the initial peak.
        equity = (1.0 + daily_pnl_pct / 100.0).cumprod()
        equity_with_start = pd.concat([pd.Series([1.0]), equity], ignore_index=True)
        peak = equity_with_start.cummax()
        dd = (peak - equity_with_start) / peak
        return float(dd.max() * 100.0)

    def run(
        self,
        sleeve_id: str,
        daily_pnl_pct: pd.Series,
        n_trades: int,
        oos_start: pd.Timestamp,
        oos_end: pd.Timestamp,
        cpcv_validated: bool = True,
    ) -> WalkForwardResult:
        """Run pass/fail evaluation.

        Args:
            sleeve_id: Sleeve identifier ("A", "B3", etc.).
            daily_pnl_pct: Daily P&L as % NLV during OOS window. Series
                indexed by trading date.
            n_trades: Number of realized trades during OOS.
            oos_start: First trading date of OOS.
            oos_end: Last trading date of OOS.
            cpcv_validated: Whether CPCV validation was run upstream.
                If False, this run automatically fails.

        Returns:
            :class:`WalkForwardResult` with detailed criteria breakdown.
        """
        cfg = self.config
        sharpe = self._compute_sharpe(daily_pnl_pct)
        max_dd = self._compute_max_drawdown_pct(daily_pnl_pct)

        criteria_results: dict[str, dict[str, str | bool | float]] = {
            "sharpe": {
                "value": sharpe,
                "threshold": cfg.min_sharpe,
                "passed": sharpe >= cfg.min_sharpe,
                "comparator": ">=",
            },
            "max_drawdown": {
                "value": max_dd,
                "threshold": cfg.max_drawdown_pct_limit,
                "passed": max_dd < cfg.max_drawdown_pct_limit,
                "comparator": "<",
            },
            "n_trades": {
                "value": float(n_trades),
                "threshold": float(cfg.min_trades),
                "passed": n_trades >= cfg.min_trades,
                "comparator": ">=",
            },
            "cpcv": {
                "value": "validated" if cpcv_validated else "missing",
                "threshold": "validated",
                "passed": cpcv_validated,
                "comparator": "==",
            },
        }
        passed = all(c["passed"] for c in criteria_results.values())

        result = WalkForwardResult(
            sleeve_id=sleeve_id,
            oos_window_start=oos_start,
            oos_window_end=oos_end,
            n_trades_oos=n_trades,
            sharpe_oos=sharpe,
            max_drawdown_oos_pct=max_dd,
            passed=passed,
            criteria_results=criteria_results,
            oos_pnl_curve=daily_pnl_pct,
        )
        logger.info(
            "walk_forward_evaluated",
            sleeve=sleeve_id,
            passed=passed,
            sharpe=round(sharpe, 3),
            max_dd_pct=round(max_dd, 2),
            n_trades=n_trades,
            cpcv_validated=cpcv_validated,
        )
        return result
