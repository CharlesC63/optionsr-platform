"""Risk-kill criteria — §11.3 + §2.7 portfolio / sleeve / regime kills.

Implements the four "old" risk-kill criteria from the Redesign Plan that
sit alongside the three growth-fund kills in ``kill_criteria.py``:

1. **Live DD kill**: portfolio live drawdown > 20 % from peak →
   pause new entries, schedule retrospective, halve sizing tier.
2. **Sleeve DD kill**: any single sleeve's live drawdown > 30 % from peak
   → mute sleeve, schedule re-validation.
3. **Regime accuracy kill**: regime classifier accuracy < 70 % over a
   rolling 60-day window → retrain regime model, hold sizing.
4. **Sleeve-Sharpe kill**: any sleeve has 3 consecutive months of live
   Sharpe < 0.3 → trigger full sleeve review.

Each checker is a small stateful class that consumes one daily / monthly
observation at a time and returns a :class:`RiskKillEvent` (or ``None``)
when its criterion is met.  State is plain Python and cheap to serialise
to Redis when the agent supports persistence (today the in-memory state
is rebuilt at restart from the cemetery + Postgres history; this is fine
for the M18 deliverable because every Phase 7 kill ultimately fires a
durable ``decay_alert`` and ``circuit_breaker_set`` via the outbox).

References:
  Master Plan v2 §2.7 — monitor & reconcile responsibilities.
  Redesign Plan §11.3 — kill criteria (live DD / sleeve DD / regime / Sharpe).
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class RiskKillEvent:
    """Describes a triggered §11.3 risk-kill criterion.

    Attributes:
        kill_type: One of ``live_dd_kill``, ``sleeve_dd_kill``,
            ``regime_accuracy_kill``, ``sleeve_sharpe_kill``.
        scope: ``"portfolio"`` for the live-DD kill, ``"regime"`` for
            the regime-accuracy kill, otherwise the affected ``sleeve_id``.
        description: Human-readable summary.
        severity: Always ``"terminal"``.
        recommended_action: Suggested action string.
        metadata: Additional structured context.
    """

    kill_type: str
    scope: str
    description: str
    severity: str = "terminal"
    recommended_action: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Live (portfolio) drawdown checker — kill 1
# ---------------------------------------------------------------------------


@dataclass
class LiveDDState:
    """Portfolio-level peak/trough drawdown state.

    Attributes:
        peak_equity: Running peak of total portfolio equity (USD).
        last_equity: Most recent equity observation.
        last_breach_date: Date of the last fired breach (used for idempotency).
    """

    peak_equity: float = 0.0
    last_equity: float = 0.0
    last_breach_date: datetime.date | None = None


class LiveDDChecker:
    """Fires when portfolio live drawdown exceeds the threshold.

    Args:
        dd_pct: Drawdown percent threshold (default 20.0 → 20 %).
    """

    def __init__(self, dd_pct: float = 20.0) -> None:
        self._dd_pct = dd_pct
        self._state = LiveDDState()

    def update(
        self,
        equity_usd: float,
        as_of: datetime.date | None = None,
    ) -> RiskKillEvent | None:
        """Record a daily portfolio equity observation and check the kill.

        Args:
            equity_usd: Current portfolio equity in dollars.
            as_of: Date of the observation (defaults to today).

        Returns:
            RiskKillEvent if the kill criterion is met for the first time
            today, else None.
        """
        if as_of is None:
            as_of = datetime.date.today()

        self._state.last_equity = equity_usd
        if equity_usd > self._state.peak_equity:
            self._state.peak_equity = equity_usd

        peak = self._state.peak_equity
        if peak <= 0:
            return None

        dd_pct = (1.0 - equity_usd / peak) * 100.0
        if dd_pct <= self._dd_pct:
            return None

        # Idempotency — only fire once per day, even on repeated observations.
        if self._state.last_breach_date == as_of:
            return None
        self._state.last_breach_date = as_of

        logger.warning(
            "live_dd_kill_triggered",
            extra={
                "dd_pct": dd_pct,
                "peak_equity": peak,
                "equity": equity_usd,
            },
        )
        return RiskKillEvent(
            kill_type="live_dd_kill",
            scope="portfolio",
            description=(
                f"Live DD kill: portfolio drawdown {dd_pct:.2f}% > {self._dd_pct:.2f}% "
                f"(peak={peak:.2f}, current={equity_usd:.2f})"
            ),
            recommended_action="halve_sizing",
            metadata={
                "dd_pct": dd_pct,
                "peak_equity": peak,
                "current_equity": equity_usd,
                "threshold_pct": self._dd_pct,
                "breach_date": as_of.isoformat(),
            },
        )

    @property
    def state(self) -> LiveDDState:
        """Expose internal state (for serialisation / testing)."""
        return self._state


# ---------------------------------------------------------------------------
# Sleeve drawdown checker — kill 2
# ---------------------------------------------------------------------------


@dataclass
class SleeveDDState:
    """Per-sleeve peak/trough drawdown state."""

    peak_equity: float = 0.0
    last_equity: float = 0.0
    last_breach_date: datetime.date | None = None


class SleeveDDChecker:
    """Fires when any single sleeve's drawdown exceeds the threshold.

    Args:
        dd_pct: Per-sleeve drawdown percent threshold (default 30.0 → 30 %).
    """

    def __init__(self, dd_pct: float = 30.0) -> None:
        self._dd_pct = dd_pct
        self._states: dict[str, SleeveDDState] = {}

    def update(
        self,
        sleeve_id: str,
        equity_usd: float,
        as_of: datetime.date | None = None,
    ) -> RiskKillEvent | None:
        """Record a daily sleeve equity observation and check the kill.

        Args:
            sleeve_id: Sleeve identifier.
            equity_usd: Current sleeve equity in dollars.
            as_of: Date of the observation (defaults to today).

        Returns:
            RiskKillEvent if the kill criterion is met for the first time
            today, else None.
        """
        if as_of is None:
            as_of = datetime.date.today()

        if sleeve_id not in self._states:
            self._states[sleeve_id] = SleeveDDState()
        state = self._states[sleeve_id]

        state.last_equity = equity_usd
        if equity_usd > state.peak_equity:
            state.peak_equity = equity_usd

        peak = state.peak_equity
        if peak <= 0:
            return None

        dd_pct = (1.0 - equity_usd / peak) * 100.0
        if dd_pct <= self._dd_pct:
            return None

        if state.last_breach_date == as_of:
            return None
        state.last_breach_date = as_of

        logger.warning(
            "sleeve_dd_kill_triggered",
            extra={
                "sleeve_id": sleeve_id,
                "dd_pct": dd_pct,
                "peak_equity": peak,
                "equity": equity_usd,
            },
        )
        return RiskKillEvent(
            kill_type="sleeve_dd_kill",
            scope=sleeve_id,
            description=(
                f"Sleeve DD kill: sleeve '{sleeve_id}' drawdown {dd_pct:.2f}% > "
                f"{self._dd_pct:.2f}% (peak={peak:.2f}, current={equity_usd:.2f})"
            ),
            recommended_action="mute_sleeve",
            metadata={
                "sleeve_id": sleeve_id,
                "dd_pct": dd_pct,
                "peak_equity": peak,
                "current_equity": equity_usd,
                "threshold_pct": self._dd_pct,
                "breach_date": as_of.isoformat(),
            },
        )

    def get_state(self, sleeve_id: str) -> SleeveDDState | None:
        """Return per-sleeve state (or None if never observed)."""
        return self._states.get(sleeve_id)


# ---------------------------------------------------------------------------
# Regime classifier accuracy checker — kill 3
# ---------------------------------------------------------------------------


@dataclass
class RegimeAccuracyState:
    """Rolling regime-accuracy state.

    Attributes:
        daily_accuracy: List of (date, accuracy_pct) over the rolling window.
        last_breach_date: Last date the kill fired (idempotency key).
    """

    daily_accuracy: list[tuple[datetime.date, float]] = field(default_factory=list)
    last_breach_date: datetime.date | None = None


class RegimeAccuracyChecker:
    """Fires when regime classifier accuracy falls below the threshold over a window.

    Args:
        min_accuracy_pct: Minimum acceptable rolling accuracy percent (default 70.0).
        window_days: Rolling window size in days (default 60).
    """

    def __init__(
        self,
        min_accuracy_pct: float = 70.0,
        window_days: int = 60,
    ) -> None:
        self._min = min_accuracy_pct
        self._window = window_days
        self._state = RegimeAccuracyState()

    def update(
        self,
        accuracy_pct: float,
        as_of: datetime.date | None = None,
    ) -> RiskKillEvent | None:
        """Record a daily regime accuracy observation and check the kill.

        Args:
            accuracy_pct: Today's regime classifier accuracy in percent.
            as_of: Date of the observation (defaults to today).

        Returns:
            RiskKillEvent if the kill criterion is met for the first time
            today, else None.
        """
        if as_of is None:
            as_of = datetime.date.today()

        # Append today's reading, then trim to the most recent ``window_days``.
        self._state.daily_accuracy = [*self._state.daily_accuracy, (as_of, accuracy_pct)][
            -self._window :
        ]

        if len(self._state.daily_accuracy) < self._window:
            # Need a full window before evaluating.
            return None

        rolling_avg = sum(a for _, a in self._state.daily_accuracy) / len(
            self._state.daily_accuracy
        )
        if rolling_avg >= self._min:
            return None

        if self._state.last_breach_date == as_of:
            return None
        self._state.last_breach_date = as_of

        logger.warning(
            "regime_accuracy_kill_triggered",
            extra={
                "rolling_accuracy_pct": rolling_avg,
                "threshold_pct": self._min,
                "window_days": self._window,
            },
        )
        return RiskKillEvent(
            kill_type="regime_accuracy_kill",
            scope="regime",
            description=(
                f"Regime accuracy kill: rolling {self._window}-day classifier "
                f"accuracy {rolling_avg:.2f}% < {self._min:.2f}%"
            ),
            recommended_action="retrain_regime_hold_sizing",
            metadata={
                "rolling_accuracy_pct": rolling_avg,
                "threshold_pct": self._min,
                "window_days": self._window,
                "breach_date": as_of.isoformat(),
            },
        )

    @property
    def state(self) -> RegimeAccuracyState:
        """Expose internal state."""
        return self._state


# ---------------------------------------------------------------------------
# Sleeve Sharpe checker — kill 4
# ---------------------------------------------------------------------------


@dataclass
class SleeveSharpeState:
    """Per-sleeve consecutive-monthly-Sharpe state.

    Attributes:
        monthly_sharpe: List of (month_label, sharpe) over the rolling window.
        consecutive_below: Consecutive months below the threshold.
        last_breach_month: Last month the kill fired (idempotency key).
    """

    monthly_sharpe: list[tuple[str, float]] = field(default_factory=list)
    consecutive_below: int = 0
    last_breach_month: str | None = None


class SleeveSharpeChecker:
    """Fires when a sleeve has N consecutive months with Sharpe < threshold.

    Args:
        min_sharpe: Sharpe threshold below which a month counts as "bad" (default 0.3).
        consecutive_months: How many consecutive bad months trigger the kill (default 3).
    """

    def __init__(
        self,
        min_sharpe: float = 0.3,
        consecutive_months: int = 3,
    ) -> None:
        self._min = min_sharpe
        self._required = consecutive_months
        self._states: dict[str, SleeveSharpeState] = {}

    def update_month(
        self,
        sleeve_id: str,
        month_label: str,
        live_sharpe: float,
    ) -> RiskKillEvent | None:
        """Record a sleeve's monthly live Sharpe and check the kill.

        Args:
            sleeve_id: Sleeve identifier.
            month_label: Month label, e.g. ``"2026-04"``.
            live_sharpe: Annualised live Sharpe ratio for the month.

        Returns:
            RiskKillEvent if the kill criterion is met for the first time
            this month, else None.
        """
        if sleeve_id not in self._states:
            self._states[sleeve_id] = SleeveSharpeState()
        state = self._states[sleeve_id]

        state.monthly_sharpe = [*state.monthly_sharpe, (month_label, live_sharpe)][
            -max(self._required * 2, 6) :
        ]

        if live_sharpe < self._min:
            state.consecutive_below += 1
        else:
            state.consecutive_below = 0

        if state.consecutive_below < self._required:
            return None

        if state.last_breach_month == month_label:
            return None
        state.last_breach_month = month_label

        logger.warning(
            "sleeve_sharpe_kill_triggered",
            extra={
                "sleeve_id": sleeve_id,
                "consecutive_below": state.consecutive_below,
                "last_sharpe": live_sharpe,
            },
        )
        return RiskKillEvent(
            kill_type="sleeve_sharpe_kill",
            scope=sleeve_id,
            description=(
                f"Sleeve Sharpe kill: sleeve '{sleeve_id}' had {state.consecutive_below} "
                f"consecutive months with live Sharpe < {self._min:.2f} "
                f"(latest month {month_label}: {live_sharpe:.3f})"
            ),
            recommended_action="full_sleeve_review",
            metadata={
                "sleeve_id": sleeve_id,
                "consecutive_below": state.consecutive_below,
                "min_sharpe": self._min,
                "required_months": self._required,
                "last_month": month_label,
                "last_sharpe": live_sharpe,
            },
        )

    def get_state(self, sleeve_id: str) -> SleeveSharpeState | None:
        """Return per-sleeve state (or None if never observed)."""
        return self._states.get(sleeve_id)


# ---------------------------------------------------------------------------
# RiskKillEngine — unified facade over all four §11.3 kills
# ---------------------------------------------------------------------------


class RiskKillEngine:
    """Unified facade wrapping all four §11.3 risk-kill checkers.

    The MonitorAgent owns one of these and feeds in observations from
    daily P&L, regime classifier reports, and monthly sleeve Sharpe.

    Args:
        live_dd_pct: Portfolio drawdown percent threshold (default 20.0).
        sleeve_dd_pct: Per-sleeve drawdown percent threshold (default 30.0).
        regime_min_accuracy_pct: Rolling regime accuracy floor (default 70.0).
        regime_window_days: Rolling window for regime accuracy (default 60).
        sleeve_sharpe_min: Sharpe threshold (default 0.3).
        sleeve_sharpe_consecutive_months: Consecutive bad months (default 3).
    """

    def __init__(
        self,
        live_dd_pct: float = 20.0,
        sleeve_dd_pct: float = 30.0,
        regime_min_accuracy_pct: float = 70.0,
        regime_window_days: int = 60,
        sleeve_sharpe_min: float = 0.3,
        sleeve_sharpe_consecutive_months: int = 3,
    ) -> None:
        self.live_dd = LiveDDChecker(dd_pct=live_dd_pct)
        self.sleeve_dd = SleeveDDChecker(dd_pct=sleeve_dd_pct)
        self.regime = RegimeAccuracyChecker(
            min_accuracy_pct=regime_min_accuracy_pct,
            window_days=regime_window_days,
        )
        self.sleeve_sharpe = SleeveSharpeChecker(
            min_sharpe=sleeve_sharpe_min,
            consecutive_months=sleeve_sharpe_consecutive_months,
        )
