"""Kill criteria — velocity, concentration, and capacity kills.

Implements §2.7 growth-specific kill triggers:

1. **Velocity kill**: rolling 6-month realized compounding < 30% annualized
   for two consecutive quarters → retire slowest-compounding sleeve.

2. **Concentration kill**: any single sleeve provides > 60% of total P&L for
   6+ months → auto-trigger research priority on diversifying sleeves.

3. **Capacity kill**: realized slippage exceeds modeled slippage by > 50%
   for 30+ days → sizing freeze on that sleeve.

Each detector maintains a simple rolling window and returns a KillEvent when
the criterion is met.  State is serialisable for Redis persistence.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class KillEvent:
    """Describes a triggered kill criterion.

    Attributes:
        kill_type: One of 'velocity_kill', 'concentration_kill', 'capacity_kill'.
        sleeve_id: Affected sleeve.
        signal_id: Affected signal (may be empty for sleeve-level kills).
        description: Human-readable summary.
        severity: Always 'terminal' for kill events.
        recommended_action: Suggested action.
        metadata: Additional context dict.
    """

    kill_type: str
    sleeve_id: str
    signal_id: str
    description: str
    severity: str = "terminal"
    recommended_action: str = "retire_to_cemetery"
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Velocity kill tracker
# ---------------------------------------------------------------------------


@dataclass
class VelocityState:
    """Per-sleeve velocity kill state.

    Attributes:
        sleeve_id: Sleeve identifier.
        quarterly_returns: List of (quarter_label, annualised_pct) for the
            rolling two-quarter window.
        below_threshold_quarters: Consecutive quarters below the threshold.
    """

    sleeve_id: str = ""
    quarterly_returns: list[tuple[str, float]] = field(default_factory=list)
    below_threshold_quarters: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sleeve_id": self.sleeve_id,
            "quarterly_returns": self.quarterly_returns,
            "below_threshold_quarters": self.below_threshold_quarters,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> VelocityState:
        qr = [(str(x[0]), float(x[1])) for x in d.get("quarterly_returns", [])]
        return cls(
            sleeve_id=str(d.get("sleeve_id", "")),
            quarterly_returns=qr,
            below_threshold_quarters=int(d.get("below_threshold_quarters", 0)),
        )


class VelocityKillChecker:
    """Checks velocity kill criterion per §2.7.

    Args:
        min_annual_pct: Minimum annualized compounding % threshold (default 30%).
        required_quarters: Consecutive quarters below threshold before kill
            (default 2).
    """

    def __init__(
        self,
        min_annual_pct: float = 30.0,
        required_quarters: int = 2,
    ) -> None:
        self._min = min_annual_pct
        self._required = required_quarters
        self._states: dict[str, VelocityState] = {}

    def update_quarter(
        self,
        sleeve_id: str,
        quarter_label: str,
        annualized_return_pct: float,
    ) -> KillEvent | None:
        """Record a quarterly return and check the velocity kill criterion.

        Args:
            sleeve_id: Sleeve identifier.
            quarter_label: Label like '2026-Q1'.
            annualized_return_pct: Annualized compounding return in percent.

        Returns:
            KillEvent if the kill criterion is met, else None.
        """
        if sleeve_id not in self._states:
            self._states[sleeve_id] = VelocityState(sleeve_id=sleeve_id)
        state = self._states[sleeve_id]

        state.quarterly_returns = [
            *state.quarterly_returns,
            (quarter_label, annualized_return_pct),
        ][-4:]

        if annualized_return_pct < self._min:
            state.below_threshold_quarters += 1
        else:
            state.below_threshold_quarters = 0

        if state.below_threshold_quarters >= self._required:
            logger.warning(
                "velocity_kill_triggered",
                extra={
                    "sleeve_id": sleeve_id,
                    "below_threshold_quarters": state.below_threshold_quarters,
                    "last_annual_pct": annualized_return_pct,
                },
            )
            return KillEvent(
                kill_type="velocity_kill",
                sleeve_id=sleeve_id,
                signal_id="",
                description=(
                    f"Velocity kill: sleeve '{sleeve_id}' annualized compounding "
                    f"{annualized_return_pct:.1f}% < {self._min:.1f}% for "
                    f"{state.below_threshold_quarters} consecutive quarters"
                ),
                recommended_action="retire_to_cemetery",
                metadata={
                    "below_threshold_quarters": state.below_threshold_quarters,
                    "threshold_pct": self._min,
                    "last_annual_pct": annualized_return_pct,
                    "quarterly_returns": state.quarterly_returns,
                },
            )
        return None

    def get_state(self, sleeve_id: str) -> VelocityState | None:
        """Return velocity state for a sleeve."""
        return self._states.get(sleeve_id)


# ---------------------------------------------------------------------------
# Concentration kill tracker
# ---------------------------------------------------------------------------


@dataclass
class ConcentrationState:
    """Per-sleeve concentration kill state.

    Attributes:
        sleeve_id: Sleeve identifier.
        monthly_pnl_share: List of (month_label, pnl_share_pct).
        above_threshold_months: Consecutive months above threshold.
    """

    sleeve_id: str = ""
    monthly_pnl_share: list[tuple[str, float]] = field(default_factory=list)
    above_threshold_months: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sleeve_id": self.sleeve_id,
            "monthly_pnl_share": self.monthly_pnl_share,
            "above_threshold_months": self.above_threshold_months,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ConcentrationState:
        ms = [(str(x[0]), float(x[1])) for x in d.get("monthly_pnl_share", [])]
        return cls(
            sleeve_id=str(d.get("sleeve_id", "")),
            monthly_pnl_share=ms,
            above_threshold_months=int(d.get("above_threshold_months", 0)),
        )


class ConcentrationKillChecker:
    """Checks concentration kill criterion per §2.7.

    Args:
        max_pnl_share_pct: Max single-sleeve P&L share % (default 60%).
        required_months: Consecutive months above threshold (default 6).
    """

    def __init__(
        self,
        max_pnl_share_pct: float = 60.0,
        required_months: int = 6,
    ) -> None:
        self._max = max_pnl_share_pct
        self._required = required_months
        self._states: dict[str, ConcentrationState] = {}

    def update_month(
        self,
        sleeve_pnl: dict[str, float],
        month_label: str,
    ) -> list[KillEvent]:
        """Check monthly P&L shares and fire concentration kill if needed.

        Args:
            sleeve_pnl: Mapping of sleeve_id → monthly P&L contribution.
            month_label: Label like '2026-05'.

        Returns:
            List of KillEvent (may be empty or multiple).
        """
        total_pnl = sum(abs(v) for v in sleeve_pnl.values())
        if total_pnl == 0.0:
            return []

        events: list[KillEvent] = []
        for sleeve_id, pnl in sleeve_pnl.items():
            share_pct = (abs(pnl) / total_pnl) * 100.0

            if sleeve_id not in self._states:
                self._states[sleeve_id] = ConcentrationState(sleeve_id=sleeve_id)
            state = self._states[sleeve_id]

            state.monthly_pnl_share = [*state.monthly_pnl_share, (month_label, share_pct)][-8:]

            if share_pct > self._max:
                state.above_threshold_months += 1
            else:
                state.above_threshold_months = 0

            if state.above_threshold_months >= self._required:
                logger.warning(
                    "concentration_kill_triggered",
                    extra={
                        "sleeve_id": sleeve_id,
                        "share_pct": share_pct,
                        "above_threshold_months": state.above_threshold_months,
                    },
                )
                events.append(
                    KillEvent(
                        kill_type="concentration_kill",
                        sleeve_id=sleeve_id,
                        signal_id="",
                        description=(
                            f"Concentration kill: sleeve '{sleeve_id}' provided "
                            f"{share_pct:.1f}% of total P&L for "
                            f"{state.above_threshold_months} consecutive months "
                            f"(threshold: {self._max:.1f}%)"
                        ),
                        recommended_action="notify_charles",
                        metadata={
                            "above_threshold_months": state.above_threshold_months,
                            "share_pct": share_pct,
                            "threshold_pct": self._max,
                        },
                    )
                )

        return events

    def get_state(self, sleeve_id: str) -> ConcentrationState | None:
        """Return concentration state for a sleeve."""
        return self._states.get(sleeve_id)


# ---------------------------------------------------------------------------
# Capacity kill tracker
# ---------------------------------------------------------------------------


@dataclass
class SlippageRecord:
    """Daily slippage ratio record for capacity kill tracking.

    Attributes:
        date: Trading date.
        realized_slippage: Realized slippage dollars for the day.
        modeled_slippage: Model-predicted slippage dollars for the day.
        ratio: realized / modeled (None if modeled is zero).
    """

    date: datetime.date
    realized_slippage: float
    modeled_slippage: float
    ratio: float | None = None

    def __post_init__(self) -> None:
        if self.modeled_slippage > 0:
            self.ratio = self.realized_slippage / self.modeled_slippage
        else:
            self.ratio = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date.isoformat(),
            "realized_slippage": self.realized_slippage,
            "modeled_slippage": self.modeled_slippage,
            "ratio": self.ratio,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SlippageRecord:
        r = cls(
            date=datetime.date.fromisoformat(str(d["date"])),
            realized_slippage=float(d.get("realized_slippage", 0.0)),
            modeled_slippage=float(d.get("modeled_slippage", 0.0)),
        )
        r.ratio = d.get("ratio")
        return r


@dataclass
class CapacityState:
    """Per-sleeve capacity kill state.

    Attributes:
        sleeve_id: Sleeve identifier.
        daily_slippage: Rolling window of daily SlippageRecord objects.
        consecutive_excess_days: Days in a row where ratio > threshold.
    """

    sleeve_id: str = ""
    daily_slippage: list[SlippageRecord] = field(default_factory=list)
    consecutive_excess_days: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sleeve_id": self.sleeve_id,
            "daily_slippage": [r.to_dict() for r in self.daily_slippage],
            "consecutive_excess_days": self.consecutive_excess_days,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CapacityState:
        records = [SlippageRecord.from_dict(r) for r in d.get("daily_slippage", [])]
        return cls(
            sleeve_id=str(d.get("sleeve_id", "")),
            daily_slippage=records,
            consecutive_excess_days=int(d.get("consecutive_excess_days", 0)),
        )


class CapacityKillChecker:
    """Checks capacity kill criterion per §2.7.

    Fires when realized slippage exceeds modeled by > 50% for 30+ days.

    Args:
        max_ratio: Maximum realized/modeled slippage ratio (default 1.5 = 150%).
        required_days: Consecutive days above ratio before kill (default 30).
    """

    def __init__(
        self,
        max_ratio: float = 1.5,
        required_days: int = 30,
    ) -> None:
        self._max_ratio = max_ratio
        self._required_days = required_days
        self._states: dict[str, CapacityState] = {}

    def update_day(
        self,
        sleeve_id: str,
        date: datetime.date,
        realized_slippage: float,
        modeled_slippage: float,
    ) -> KillEvent | None:
        """Record daily slippage and check capacity kill criterion.

        Args:
            sleeve_id: Sleeve identifier.
            date: Trading date.
            realized_slippage: Total realized slippage dollars for the day.
            modeled_slippage: Total modeled slippage dollars for the day.

        Returns:
            KillEvent if the kill criterion is met, else None.
        """
        if sleeve_id not in self._states:
            self._states[sleeve_id] = CapacityState(sleeve_id=sleeve_id)
        state = self._states[sleeve_id]

        record = SlippageRecord(
            date=date,
            realized_slippage=realized_slippage,
            modeled_slippage=modeled_slippage,
        )
        state.daily_slippage = [*state.daily_slippage, record][-45:]  # keep 45d window

        if record.ratio is not None and record.ratio > self._max_ratio:
            state.consecutive_excess_days += 1
        else:
            state.consecutive_excess_days = 0

        if state.consecutive_excess_days >= self._required_days:
            ratio_str = f"{record.ratio:.3f}" if record.ratio is not None else "n/a"
            logger.warning(
                "capacity_kill_triggered",
                extra={
                    "sleeve_id": sleeve_id,
                    "consecutive_days": state.consecutive_excess_days,
                    "ratio": ratio_str,
                },
            )
            return KillEvent(
                kill_type="capacity_kill",
                sleeve_id=sleeve_id,
                signal_id="",
                description=(
                    f"Capacity kill: sleeve '{sleeve_id}' realized/modeled "
                    f"slippage ratio {ratio_str} > {self._max_ratio:.2f} for "
                    f"{state.consecutive_excess_days} consecutive days"
                ),
                recommended_action="pause_new_entries",
                metadata={
                    "consecutive_days": state.consecutive_excess_days,
                    "ratio": record.ratio,
                    "threshold_ratio": self._max_ratio,
                    "required_days": self._required_days,
                },
            )
        return None

    def get_state(self, sleeve_id: str) -> CapacityState | None:
        """Return capacity state for a sleeve."""
        return self._states.get(sleeve_id)

    def compute_daily_slippage(self, slippage_reports: list[dict[str, Any]]) -> tuple[float, float]:
        """Aggregate realized and modeled slippage from slippage_report messages.

        Args:
            slippage_reports: List of slippage_report payload dicts for one day.

        Returns:
            Tuple of (total_realized_dollars, total_modeled_dollars).
        """
        total_realized = Decimal("0.0")
        total_modeled = Decimal("0.0")
        for report in slippage_reports:
            try:
                realized = Decimal(
                    str(
                        report.get("total_slippage_dollars")
                        or report.get("slippage_per_combo", "0")
                    )
                )
                qty = int(report.get("quantity", 1))
                if (
                    "total_slippage_dollars" not in report
                    or report["total_slippage_dollars"] is None
                ):
                    realized = realized * qty
                total_realized += abs(realized)
                modeled_raw = report.get("modeled_slippage")
                if modeled_raw is not None:
                    total_modeled += abs(Decimal(str(modeled_raw))) * qty
            except Exception:
                continue
        return float(total_realized), float(total_modeled)


# ---------------------------------------------------------------------------
# KillCriteriaEngine — unified facade
# ---------------------------------------------------------------------------


class KillCriteriaEngine:
    """Unified engine wrapping all three kill criteria checkers.

    Args:
        velocity_min_annual_pct: Minimum annualized compounding % threshold.
        velocity_quarters: Consecutive quarters threshold.
        concentration_max_pct: Max single-sleeve P&L share %.
        concentration_months: Consecutive months threshold.
        capacity_max_ratio: Max realized/modeled slippage ratio.
        capacity_days: Consecutive days threshold.
    """

    def __init__(
        self,
        velocity_min_annual_pct: float = 30.0,
        velocity_quarters: int = 2,
        concentration_max_pct: float = 60.0,
        concentration_months: int = 6,
        capacity_max_ratio: float = 1.5,
        capacity_days: int = 30,
    ) -> None:
        self.velocity = VelocityKillChecker(
            min_annual_pct=velocity_min_annual_pct,
            required_quarters=velocity_quarters,
        )
        self.concentration = ConcentrationKillChecker(
            max_pnl_share_pct=concentration_max_pct,
            required_months=concentration_months,
        )
        self.capacity = CapacityKillChecker(
            max_ratio=capacity_max_ratio,
            required_days=capacity_days,
        )
