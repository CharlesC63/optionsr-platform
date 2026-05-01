"""Decision engine — Sleeve A entry/exit rules.

Converts a :class:`~optionsr_backtest.signal_engine.SignalState` into a
:class:`Decision`:

* ``ENTER_LONG`` — all 8 sleeve scan gates pass; entry trigger fires.
* ``ENTER_SHORT`` — placeholder for Phase 2 short sleeves; this engine
  is long-only in v1, so it never produces ``ENTER_SHORT`` from the
  primary path. The action is exposed so :class:`Decision` can carry a
  short-sleeve decision later without a schema change.
* ``EXIT`` — open position triple-barrier hits (upper / lower / time).
* ``SKIP_NO_SIGNAL`` — no entry trigger; bar inactive.
* ``SKIP_BLOCKED`` — entry trigger fired but a Sleeve A entry rule
  refused (cooldown, regime off, IV-regime SKIP, low-confluence
  breakout, etc.). The reason is recorded.
* ``NO_OP`` — there's an open position and no exit reason yet; the
  engine silently rides.

Sleeve A entry rules are sourced verbatim from
``experiments/sleeve_a/003_backtest_design.md`` §5-§7 and
``experiments/sleeve_a/001_hypothesis.md`` predictions.

Charts-first / UW filter:
:meth:`apply_uw_filter` is the explicit Phase-2 hook. Phase 1 returns
the input decision unchanged. When UW historical data is available the
hook should consume it and either downgrade an ``ENTER_*`` to
``SKIP_BLOCKED`` (with reason ``uw_filter_off``) or pass it through.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import pandas as pd
import structlog

from optionsr_backtest.signal_engine import SignalState

logger = structlog.get_logger(__name__)

DecisionAction = Literal[
    "ENTER_LONG",
    "ENTER_SHORT",
    "EXIT",
    "SKIP_NO_SIGNAL",
    "SKIP_BLOCKED",
    "NO_OP",
]


@dataclass(frozen=True)
class DecisionPayload:
    """Cockpit-shaped decision payload.

    Mirrors ``services/cockpit_ui/lib/replay-types.ts`` ``DecisionPayload``.
    """

    side: Literal["long", "short"] | None = None
    strike: float | None = None
    expiry: str | None = None  # ISO date
    contracts: int | None = None


@dataclass(frozen=True)
class Decision:
    """Per-bar bot decision."""

    action: DecisionAction
    payload: DecisionPayload = field(default_factory=DecisionPayload)
    reason: str = ""
    sleeves_qualified: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class OpenPosition:
    """Minimal open-position state needed to evaluate an exit.

    The full position/order book is owned by :class:`Backtest`; this
    container is what the decision engine sees when it asks "should this
    open trade exit?"
    """

    symbol: str
    side: Literal["long", "short"]
    entry_ts: pd.Timestamp
    entry_close: float
    entry_debit_usd: float
    contracts: int
    upper_barrier_pct: float  # e.g. 0.60 = +60% of debit
    lower_barrier_pct: float  # e.g. 0.50 = -50% of debit
    time_barrier_bars: int  # number of bars after which time-stop fires
    structure: str = "LONG_CALL_50D"


@dataclass(frozen=True)
class DecisionConfig:
    """Tunable decision-engine knobs.

    All defaults come from the Phase 1 docs; Optuna scope is documented
    in ``experiments/sleeve_a/006_optuna_search_space.md``.

    Attributes:
        confluence_threshold_enter: Minimum confluence score to consider
            an ENTER. The 4-of-7 weighted equivalent ≈ 0.50; we keep
            0.50 as the floor.
        ensemble_agree_min: Minimum lookback-ensemble agree count
            required. Default 3 of 4 (75%) for the locked
            [20, 60, 120, 252] trend set.
        require_stack_aligned: If True, also require the strict EMA
            stack to be aligned and rising. Default True.
        cooldown_bars: Number of bars after an exit before re-entry on
            the same symbol. Production = 390 (5 trading days at 5m)
            per spec §1.1.7. Demo override is set explicitly via the
            CLI ``--demo`` flag.
        time_barrier_bars: Time barrier in bars. Locked 2026-05-01 to
            the spec §1.1.4 conditional rule:
              - daily-stack setup: 30 calendar days = 30*78 = 2340 bars at 5m
              - weekly-stack setup: 60 calendar days = 60*78 = 4680 bars at 5m
            Default here is the daily-stack value; the engine reads
            ``state.stack_timeframe`` to pick the right barrier when
            available.
        time_barrier_bars_weekly: Weekly-stack time barrier (default
            4680 = 60 trading days at 5m).
        upper_barrier_pct: Triple-barrier upper (+40% of debit default,
            per spec §1.1.5).
        lower_barrier_pct: Triple-barrier lower (-50% of debit default).
        require_pullback_for_low_confluence: If confluence is in the
            low band (4-weighted-equivalent), require a pullback entry
            (no breakouts at low confluence).
        confluence_low_threshold: Boundary between the "low" and
            "medium/high" confluence bands (003_backtest_design §5.2).
    """

    confluence_threshold_enter: float = 0.50
    ensemble_agree_min: int = 3  # 3 of 4 = 75% on the locked [20,60,120,252] set
    require_stack_aligned: bool = True
    cooldown_bars: int = 390  # 5 trading days at 5m, per spec §1.1.7
    time_barrier_bars: int = 2340  # 30 trading days at 5m (daily-stack default)
    time_barrier_bars_weekly: int = 4680  # 60 trading days at 5m (weekly-stack)
    upper_barrier_pct: float = 0.40  # +40% of debit per spec §1.1.5
    lower_barrier_pct: float = 0.50
    require_pullback_for_low_confluence: bool = True
    confluence_low_threshold: float = 0.55


class DecisionEngine:
    """Stateless evaluator: ``(state, ctx) -> Decision``.

    The engine is stateless w.r.t. P&L. The ``ctx`` argument carries the
    cooldown clock, open-position list, last-seen sleeve state, etc.
    The :class:`Backtest` owner mutates ``ctx`` as bars are processed.
    """

    def __init__(self, config: DecisionConfig | None = None) -> None:
        self.config = config or DecisionConfig()

    # -- core --------------------------------------------------------

    def evaluate(
        self,
        state: SignalState,
        *,
        open_position: OpenPosition | None,
        bars_since_last_exit: int | None,
        bars_since_entry: int = 0,
        sleeve_active: bool = True,
    ) -> Decision:
        """Return the bar's decision.

        Args:
            state: Per-bar signal snapshot.
            open_position: Currently open Sleeve A position, or None.
            bars_since_last_exit: Bars elapsed since the last Sleeve A
                exit on this symbol; None if there has never been one.
            bars_since_entry: Bars elapsed since the open position was
                entered (0 when no position is open).
            sleeve_active: Whether the kill switch / sleeve state machine
                considers Sleeve A entries allowed right now. When False,
                no ENTER is permitted; existing positions can still EXIT.
        """
        cfg = self.config

        # 1) Manage existing position first — exits trump entries.
        if open_position is not None:
            exit_decision = self._maybe_exit(state, open_position, bars_since_entry)
            if exit_decision is not None:
                return exit_decision
            return Decision(
                action="NO_OP",
                reason="Open position riding to triple-barrier.",
                sleeves_qualified=state.sleeves_qualified,
            )

        # 2) No open position. Evaluate entry.
        if not sleeve_active:
            return Decision(
                action="SKIP_BLOCKED",
                reason="Sleeve paused by kill switch / sleeve state machine.",
                sleeves_qualified=state.sleeves_qualified,
            )

        # 3) Confluence floor.
        if state.confluence_score < cfg.confluence_threshold_enter:
            firing = sum(1 for ind in state.indicators.values() if ind.signal == "fire")
            return Decision(
                action="SKIP_NO_SIGNAL",
                reason=(
                    f"Confluence {state.confluence_score * 100:.0f}% under "
                    f"{cfg.confluence_threshold_enter * 100:.0f}% threshold "
                    f"({firing}/7 indicators firing)."
                ),
                sleeves_qualified=state.sleeves_qualified,
            )

        # 4) Regime gate.
        if state.regime in ("trend_down", "vol_expansion"):
            return Decision(
                action="SKIP_BLOCKED",
                reason=f"Sleeve A long-only; regime is {state.regime}.",
                sleeves_qualified=state.sleeves_qualified,
            )

        # 5) Multi-lookback ensemble agree-count.
        if state.trend_ensemble_agree_count < cfg.ensemble_agree_min:
            return Decision(
                action="SKIP_BLOCKED",
                reason=(
                    f"Multi-lookback ensemble agree count "
                    f"{state.trend_ensemble_agree_count} < "
                    f"{cfg.ensemble_agree_min}; trend not aligned across lookbacks."
                ),
                sleeves_qualified=state.sleeves_qualified,
            )

        # 6) Strict EMA-stack-aligned-and-rising (the legacy CTA signal).
        if cfg.require_stack_aligned and not state.ema_stack_aligned:
            return Decision(
                action="SKIP_BLOCKED",
                reason="EMA stack not aligned and rising.",
                sleeves_qualified=state.sleeves_qualified,
            )

        # 7) Symbol cooldown after a prior exit.
        if bars_since_last_exit is not None and bars_since_last_exit < cfg.cooldown_bars:
            return Decision(
                action="SKIP_BLOCKED",
                reason=(
                    f"Symbol cooldown: {bars_since_last_exit} bars since last exit "
                    f"(< {cfg.cooldown_bars})."
                ),
                sleeves_qualified=state.sleeves_qualified,
            )

        # 8) Entry trigger: pullback-to-EMA OR breakout-of-20-bar-high on volume.
        is_pullback = bool(state.extras.get("pullback_to_ema", 0.0))
        is_breakout = bool(state.extras.get("breakout_20", 0.0)) and bool(
            state.extras.get("vol_surge", 0.0)
        )
        if not (is_pullback or is_breakout):
            return Decision(
                action="SKIP_NO_SIGNAL",
                reason="No entry trigger: neither pullback-to-EMA nor breakout-on-volume.",
                sleeves_qualified=state.sleeves_qualified,
            )

        # 9) Confluence-band rule: at low confluence, only pullbacks fire
        # (003_backtest_design §5.2). Breakouts at low confluence are
        # the most likely false starts.
        if (
            cfg.require_pullback_for_low_confluence
            and state.confluence_score < cfg.confluence_low_threshold
            and not is_pullback
        ):
            return Decision(
                action="SKIP_BLOCKED",
                reason=(
                    "Low-confluence breakout deferred to watch list "
                    f"(score {state.confluence_score:.2f} < "
                    f"{cfg.confluence_low_threshold:.2f}; pullback-only at low band)."
                ),
                sleeves_qualified=state.sleeves_qualified,
            )

        # 10) ENTER_LONG. Build payload — strike pinned to nearest $5 step
        # of close as a stand-in for the 50Δ strike (Phase 2 plugs in the
        # real chain selector).
        strike = float(round(state.close / 5.0) * 5.0)
        expiry = (state.ts + pd.Timedelta(days=45)).date().isoformat()

        return Decision(
            action="ENTER_LONG",
            payload=DecisionPayload(side="long", strike=strike, expiry=expiry, contracts=1),
            reason=(
                f"Confluence {state.confluence_score * 100:.0f}% in {state.regime}; "
                f"ensemble agree {state.trend_ensemble_agree_count}/5; "
                f"trigger={'pullback' if is_pullback else 'breakout'}."
            ),
            sleeves_qualified=state.sleeves_qualified,
        )

    # -- exit branch -------------------------------------------------

    def _maybe_exit(
        self,
        state: SignalState,
        position: OpenPosition,
        bars_since_entry: int,
    ) -> Decision | None:
        """Triple-barrier exit check.

        We don't have an options chain here, so we approximate the option
        P&L by movement of the underlying. For a long-call position the
        debit's pct-P&L tracks roughly delta x underlying-pct-move. With
        the 50Δ assumption we use 0.5 as a stand-in delta multiplier on
        underlying returns — the engine is precise about the rule
        structure even when the underlying-to-debit mapping is a Phase-2
        refinement.
        """
        # Underlying pct return from entry.
        underlying_ret = (state.close - position.entry_close) / position.entry_close
        # Approximate debit pct-P&L via 50Δ * leverage. Long calls
        # typically gear ~3-5x at 30-60 DTE. We use 4.0 as the median.
        leverage = 4.0
        debit_ret = leverage * (underlying_ret if position.side == "long" else -underlying_ret)

        if debit_ret >= position.upper_barrier_pct:
            return Decision(
                action="EXIT",
                reason=(
                    f"Upper barrier hit: debit P&L {debit_ret * 100:.0f}% "
                    f"≥ {position.upper_barrier_pct * 100:.0f}%."
                ),
                sleeves_qualified=state.sleeves_qualified,
            )
        if debit_ret <= -position.lower_barrier_pct:
            return Decision(
                action="EXIT",
                reason=(
                    f"Lower barrier hit: debit P&L {debit_ret * 100:.0f}% "
                    f"≤ -{position.lower_barrier_pct * 100:.0f}%."
                ),
                sleeves_qualified=state.sleeves_qualified,
            )
        if bars_since_entry >= position.time_barrier_bars:
            return Decision(
                action="EXIT",
                reason=(
                    f"Time barrier hit: held {bars_since_entry} bars ≥ "
                    f"{position.time_barrier_bars}."
                ),
                sleeves_qualified=state.sleeves_qualified,
            )
        return None


# -- Phase 2 hook -----------------------------------------------------


def apply_uw_filter(decision: Decision, state: SignalState) -> Decision:
    """Charts-first UW filter — passthrough in Phase 1.

    Phase 2: wire to UW historical flow. The function should accept a
    UW signal context and either pass the decision through or downgrade
    an ``ENTER_LONG`` to ``SKIP_BLOCKED`` with reason ``uw_filter_off``.
    Until then this returns the decision unchanged so the engine path
    is identical with or without UW.
    """
    del state  # phase-1 unused
    return decision
