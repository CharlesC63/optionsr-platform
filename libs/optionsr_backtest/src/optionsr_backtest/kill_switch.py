"""Sleeve A kill switch + state machine.

Implements:

* Global daily auto-halt at -2% bankroll (``MASTER_LOG.md`` rule 14;
  also enforced inside :mod:`position_sizer`, kept here for the
  state-machine view).
* Sleeve-level pause/kill conditions from ``008_kill_conditions.md`` §2:

    - 5 consecutive losing trades  → pause for 2 trading days
    - drawdown > 15% from peak     → research-only (existing rides)
    - drawdown > 25% from peak     → KILL (flat-close)
    - regime mismatch (regime_off) → pause until 2-day clear
    - indicator-stack breadth break → pause (universe-level metric)
    - IV-crush event                → pause for 1 stable day
    - EV-haircut decay (trailing 50 ≤ 0) → pause until re-fit

The Phase-1 backtest evaluates these on a per-bar basis and emits a
:class:`KillState` so the decision engine knows whether the sleeve is
``ACTIVE`` (ENTERs allowed) or paused/killed (no new ENTERs).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import structlog

logger = structlog.get_logger(__name__)


class SleeveState(str, Enum):
    """Runtime states for Sleeve A.

    Mirrors ``008_kill_conditions.md`` §8 state machine.
    """

    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    RESEARCH_ONLY = "RESEARCH_ONLY"
    KILLED = "KILLED"


@dataclass
class KillState:
    """Mutable kill / sleeve state carried through the backtest loop.

    Attributes:
        sleeve_state: Current state of Sleeve A.
        daily_halt_active: Whether the global daily auto-halt is active
            for the current trading day. Reset at the day boundary by
            :class:`Backtest`.
        consecutive_losses: Running streak of losing trades.
        bars_until_resume: When the sleeve is in ``PAUSED``, the number
            of bars remaining before auto-resume. 0 means ready to
            resume on the next ``ACTIVE`` re-evaluation.
        peak_equity_usd: Running peak of sleeve equity (starting capital
            + closed-trade P&L). Used for drawdown.
        last_trigger: The most recent trigger label (matches
            ``008_kill_conditions.md`` §6 trigger enum).
    """

    sleeve_state: SleeveState = SleeveState.ACTIVE
    daily_halt_active: bool = False
    consecutive_losses: int = 0
    bars_until_resume: int = 0
    peak_equity_usd: float = 0.0
    last_trigger: str = ""
    history: list[dict[str, str | float]] = field(default_factory=list)


@dataclass(frozen=True)
class KillConfig:
    """Tunable kill thresholds (defaults from 008_kill_conditions.md)."""

    daily_halt_pct: float = 0.02
    consecutive_loss_threshold: int = 5
    consecutive_loss_pause_bars: int = 156  # 2 trading days x 78 bars
    drawdown_research_only_pct: float = 0.15
    drawdown_kill_pct: float = 0.25


class BacktestKillSwitch:
    """Sleeve-A-specific state-machine evaluator.

    The full live system has a richer state machine with regime/breadth
    inputs; this Phase-1 backtest variant covers what the engine can
    measure with synthetic OHLCV alone:

    * daily auto-halt
    * consecutive-loss pause / resume
    * drawdown 15% → RESEARCH_ONLY
    * drawdown 25% → KILLED

    Regime / breadth / IV-crush / EV-decay hooks are documented but
    return ``None`` — Phase 2 wires real inputs.
    """

    def __init__(self, config: KillConfig | None = None) -> None:
        self.config = config or KillConfig()

    # -- daily auto-halt ---------------------------------------------

    def evaluate_daily_halt(
        self,
        state: KillState,
        *,
        day_open_equity_usd: float,
        current_equity_usd: float,
    ) -> bool:
        """Return True iff the global daily auto-halt should fire.

        Mutates ``state.daily_halt_active`` for the rest of the day.
        Caller resets ``state.daily_halt_active = False`` at the day
        boundary.
        """
        if day_open_equity_usd <= 0.0:
            return False
        threshold = self.config.daily_halt_pct * day_open_equity_usd
        pnl = current_equity_usd - day_open_equity_usd
        if pnl <= -threshold:
            if not state.daily_halt_active:
                logger.warning(
                    "kill_switch.daily_halt_fired",
                    pnl=pnl,
                    threshold=-threshold,
                    day_open_equity=day_open_equity_usd,
                )
                state.daily_halt_active = True
                state.history.append(
                    {
                        "trigger": "DAILY_AUTO_HALT",
                        "pnl_usd": pnl,
                        "threshold_usd": -threshold,
                    }
                )
            return True
        return False

    # -- per-trade-result update -------------------------------------

    def on_trade_closed(
        self,
        state: KillState,
        *,
        pnl_usd: float,
        sleeve_equity_usd: float,
    ) -> None:
        """Update streak + drawdown state after a trade closes.

        Drives the consecutive-loss pause and the drawdown-based state
        transitions.
        """
        cfg = self.config

        # Update peak / drawdown tracking.
        if sleeve_equity_usd > state.peak_equity_usd:
            state.peak_equity_usd = sleeve_equity_usd
        peak = max(state.peak_equity_usd, 1.0)
        drawdown_pct = max(0.0, (peak - sleeve_equity_usd) / peak)

        # Drawdown transitions take precedence.
        if drawdown_pct >= cfg.drawdown_kill_pct:
            state.sleeve_state = SleeveState.KILLED
            state.last_trigger = "DD_25_KILL"
            state.history.append({"trigger": "DD_25_KILL", "drawdown_pct": drawdown_pct})
            logger.warning("kill_switch.sleeve_killed_drawdown", drawdown_pct=drawdown_pct)
            return
        if drawdown_pct >= cfg.drawdown_research_only_pct:
            state.sleeve_state = SleeveState.RESEARCH_ONLY
            state.last_trigger = "DRAWDOWN_15"
            state.history.append({"trigger": "DRAWDOWN_15", "drawdown_pct": drawdown_pct})
            return

        # Consecutive-loss pause.
        if pnl_usd < 0:
            state.consecutive_losses += 1
        else:
            state.consecutive_losses = 0

        if state.consecutive_losses >= cfg.consecutive_loss_threshold and (
            state.sleeve_state == SleeveState.ACTIVE
        ):
            state.sleeve_state = SleeveState.PAUSED
            state.bars_until_resume = cfg.consecutive_loss_pause_bars
            state.last_trigger = "CONSECUTIVE_LOSSES"
            state.history.append(
                {
                    "trigger": "CONSECUTIVE_LOSSES",
                    "streak": state.consecutive_losses,
                }
            )
            logger.warning(
                "kill_switch.sleeve_paused_streak",
                streak=state.consecutive_losses,
            )

    # -- per-bar tick ------------------------------------------------

    def tick(self, state: KillState) -> None:
        """Advance pause clocks one bar.

        If a paused sleeve's resume countdown hits zero, return to
        ACTIVE. Drawdown-based RESEARCH_ONLY / KILLED transitions are
        not reset here; they require a fresh recovery measurement done
        in :meth:`on_trade_closed`.
        """
        if state.sleeve_state == SleeveState.PAUSED and state.bars_until_resume > 0:
            state.bars_until_resume -= 1
            if state.bars_until_resume == 0:
                state.sleeve_state = SleeveState.ACTIVE
                state.consecutive_losses = 0
                state.last_trigger = "RESUME_FROM_PAUSE"
                state.history.append({"trigger": "RESUME_FROM_PAUSE"})
                logger.info("kill_switch.sleeve_resumed")

    # -- view --------------------------------------------------------

    def is_sleeve_active(self, state: KillState) -> bool:
        """True iff Sleeve A is allowed to take new entries."""
        return state.sleeve_state == SleeveState.ACTIVE and not state.daily_halt_active
