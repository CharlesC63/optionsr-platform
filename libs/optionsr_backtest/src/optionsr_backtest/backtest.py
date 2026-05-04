"""Per-bar backtest loop for Sleeve A.

Iterates the panel: for every bar,

    1. Compute / look up the SignalState (signal_engine).
    2. Decide via DecisionEngine.
    3. (Optional) UW filter — Phase-2 hook, passthrough by default.
    4. If the decision is ENTER: build EVGate inputs, run gates,
       run PositionSizer.
    5. Simulate fill, mutate portfolio state, write the replay row.
    6. Tick kill-switch state.

Per-bar rows are written to an in-memory list of dicts that
:func:`replay_writer.write_replay_parquet` can consume directly to
produce the cockpit-shape parquet.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd
import structlog

from optionsr_backtest.data_loader import LoadRequest, load_bars
from optionsr_backtest.decision_engine import (
    Decision,
    DecisionEngine,
    OpenPosition,
    apply_uw_filter,
)
from optionsr_backtest.ev_gate import EVGate, GateConfig, GateInputs
from optionsr_backtest.kill_switch import (
    BacktestKillSwitch,
    KillState,
)
from optionsr_backtest.position_sizer import PositionSizer
from optionsr_backtest.signal_engine import SignalEngine, SignalState

logger = structlog.get_logger(__name__)


@dataclass
class BacktestConfig:
    """Top-level backtest config."""

    symbol: str
    starting_capital_usd: float = 6000.0
    p_win_prior: float = 0.55  # base-rate for long calls per OptionsUltra §18.4
    debit_per_contract_usd: float = 250.0  # synthetic stand-in for option debit
    iv_vega_per_contract: float = 0.20  # 20¢ per IV pt — typical 50Δ ATM call
    long_leg_spread_pct: float = 0.03  # 3% spread under the 5% cap
    market_mid_for_self_quote: float | None = None  # None = skip Gate 3


@dataclass
class TradeRecord:
    """One closed trade — mirrors trades.parquet schema (subset)."""

    trade_id: str
    symbol: str
    entry_ts: pd.Timestamp
    exit_ts: pd.Timestamp
    entry_close: float
    exit_close: float
    contracts: int
    sizing_dollars: float
    pnl_dollars: float
    exit_reason: str


@dataclass
class BacktestResult:
    """Backtest output."""

    bars: list[dict[str, Any]] = field(default_factory=list)
    trades: list[TradeRecord] = field(default_factory=list)
    final_equity_usd: float = 0.0
    final_pnl_usd: float = 0.0
    starting_capital_usd: float = 0.0
    n_trades: int = 0
    n_winners: int = 0
    n_losers: int = 0


class Backtest:
    """End-to-end Phase 1 Sleeve A backtest.

    Usage::

        engine = Backtest(BacktestConfig(symbol="NVDA"))
        result = engine.run(LoadRequest(symbol="NVDA", source="synthetic"))

    The result holds the per-bar replay rows + trade list. Use
    :func:`replay_writer.write_replay_parquet` to persist the bars into
    the cockpit-compatible parquet.
    """

    def __init__(
        self,
        config: BacktestConfig,
        *,
        signal_engine: SignalEngine | None = None,
        decision_engine: DecisionEngine | None = None,
        ev_gate: EVGate | None = None,
        position_sizer: PositionSizer | None = None,
        kill_switch: BacktestKillSwitch | None = None,
    ) -> None:
        self.config = config
        self.signal_engine = signal_engine or SignalEngine()
        self.decision_engine = decision_engine or DecisionEngine()
        self.ev_gate = ev_gate or EVGate(GateConfig())
        self.position_sizer = position_sizer or PositionSizer()
        self.kill_switch = kill_switch or BacktestKillSwitch()

    # -- main entry --------------------------------------------------

    def run(self, request: LoadRequest) -> BacktestResult:
        """Run the backtest for the given load request."""
        df = load_bars(request)
        states = self.signal_engine.compute(df, symbol=self.config.symbol)
        return self.run_on_states(states)

    def run_on_states(self, states: list[SignalState]) -> BacktestResult:
        """Run the backtest on a pre-computed signal-state list.

        Useful for tests that want full control over the inputs.
        """
        cfg = self.config
        kill_state = KillState(peak_equity_usd=cfg.starting_capital_usd)

        result = BacktestResult(
            starting_capital_usd=cfg.starting_capital_usd,
            final_equity_usd=cfg.starting_capital_usd,
        )

        equity = cfg.starting_capital_usd
        sleeve_exposure_usd = 0.0
        day_exposure_usd = 0.0
        daily_pnl_usd = 0.0
        day_open_equity = cfg.starting_capital_usd
        current_day: pd.Timestamp | None = None

        open_position: OpenPosition | None = None
        bars_since_entry = 0
        bars_since_last_exit: int | None = None
        trades_completed = 0

        for state in states:
            # Day-boundary handling: reset daily counters at midnight UTC.
            day_key = state.ts.normalize()
            if current_day is None or day_key != current_day:
                current_day = day_key
                day_open_equity = equity
                daily_pnl_usd = 0.0
                day_exposure_usd = 0.0
                kill_state.daily_halt_active = False

            # Tick the kill switch (advances pause counters).
            self.kill_switch.tick(kill_state)

            # Daily auto-halt re-check (in case mark-to-market degraded).
            self.kill_switch.evaluate_daily_halt(
                kill_state,
                day_open_equity_usd=day_open_equity,
                current_equity_usd=equity,
            )

            sleeve_active = self.kill_switch.is_sleeve_active(kill_state)

            if open_position is not None:
                bars_since_entry += 1
            if bars_since_last_exit is not None:
                bars_since_last_exit += 1

            # 1) Decision.
            decision = self.decision_engine.evaluate(
                state,
                open_position=open_position,
                bars_since_last_exit=bars_since_last_exit,
                bars_since_entry=bars_since_entry,
                sleeve_active=sleeve_active,
            )
            decision = apply_uw_filter(decision, state)

            # 2) Initialize per-bar replay metrics.
            ev_value = 0.0
            kelly_fraction = 0.0
            sizing_dollars = 0.0
            gates_passed: tuple[str, ...] = ()
            gates_failed: tuple[str, ...] = ()
            win_rate_prior = 0.0
            payoff_ratio = 0.0
            reason = decision.reason

            # 3) Handle EXIT first (close before potentially re-entering).
            if decision.action == "EXIT" and open_position is not None:
                trade = self._close_position(state, open_position, equity_before_close=equity)
                pnl = trade.pnl_dollars
                equity += pnl
                daily_pnl_usd += pnl
                sleeve_exposure_usd = max(0.0, sleeve_exposure_usd - trade.sizing_dollars)
                trades_completed += 1
                if pnl > 0:
                    result.n_winners += 1
                else:
                    result.n_losers += 1
                self.kill_switch.on_trade_closed(kill_state, pnl_usd=pnl, sleeve_equity_usd=equity)
                result.trades.append(trade)
                open_position = None
                bars_since_entry = 0
                bars_since_last_exit = 0

            # 4) Handle ENTER_LONG — gate + size.
            elif decision.action == "ENTER_LONG":
                gate_inputs = GateInputs(
                    ts=state.ts,
                    p_win=cfg.p_win_prior,
                    debit_usd=cfg.debit_per_contract_usd,
                    contracts=int(decision.payload.contracts or 1),
                    long_leg_spread_pct=cfg.long_leg_spread_pct,
                    short_leg_spread_pct=None,
                    candidate_iv_vega_per_iv_pt=cfg.iv_vega_per_contract
                    * float(decision.payload.contracts or 1),
                    book_iv_vega_per_iv_pt=0.0,
                    bankroll_usd=equity,
                    market_mid_usd=cfg.market_mid_for_self_quote,
                )
                evaluation = self.ev_gate.evaluate(gate_inputs)
                ev_value = evaluation.ev_haircut
                gates_passed = evaluation.gates_passed
                gates_failed = evaluation.gates_failed
                win_rate_prior = evaluation.p_win_haircut
                payoff_ratio = evaluation.win_payoff_dollars / max(
                    1e-6, evaluation.loss_payoff_dollars
                )

                if not evaluation.all_passed:
                    decision = Decision(
                        action="SKIP_BLOCKED",
                        payload=decision.payload,
                        reason=(f"EV gates failed: {', '.join(evaluation.gates_failed)}."),
                        sleeves_qualified=decision.sleeves_qualified,
                    )
                    reason = decision.reason
                else:
                    sizing = self.position_sizer.size(
                        p_win=evaluation.p_win_haircut,
                        bankroll_usd=equity,
                        sleeve_exposure_usd=sleeve_exposure_usd,
                        day_exposure_usd=day_exposure_usd,
                        position_iv_vega=cfg.iv_vega_per_contract,
                        trades_completed=trades_completed,
                        daily_pnl_usd=daily_pnl_usd,
                    )
                    kelly_fraction = sizing.kelly_fraction
                    sizing_dollars = sizing.sizing_dollars

                    if not sizing.allowed:
                        decision = Decision(
                            action="SKIP_BLOCKED",
                            payload=decision.payload,
                            reason=f"Sizer refused: {sizing.reason}",
                            sleeves_qualified=decision.sleeves_qualified,
                        )
                        reason = decision.reason
                    else:
                        # Open the position. Contracts derived from
                        # sizing $ / debit. We are conservative — at
                        # least 1 contract.
                        contracts = max(1, int(sizing_dollars // cfg.debit_per_contract_usd))
                        open_position = OpenPosition(
                            symbol=cfg.symbol,
                            side="long",
                            entry_ts=state.ts,
                            entry_close=state.close,
                            entry_debit_usd=cfg.debit_per_contract_usd,
                            contracts=contracts,
                            upper_barrier_pct=self.decision_engine.config.upper_barrier_pct,
                            lower_barrier_pct=self.decision_engine.config.lower_barrier_pct,
                            time_barrier_bars=self.decision_engine.config.time_barrier_bars,
                        )
                        sleeve_exposure_usd += sizing_dollars
                        day_exposure_usd += sizing_dollars
                        bars_since_entry = 0
                        reason = decision.reason

            # 5) Append the per-bar replay row.
            result.bars.append(
                self._make_replay_row(
                    state,
                    decision,
                    ev=ev_value,
                    win_rate_prior=win_rate_prior,
                    payoff_ratio=payoff_ratio,
                    kelly_fraction=kelly_fraction,
                    sizing_dollars=sizing_dollars,
                    gates_passed=gates_passed,
                    gates_failed=gates_failed,
                    reason=reason,
                )
            )

        result.final_equity_usd = equity
        result.final_pnl_usd = equity - cfg.starting_capital_usd
        result.n_trades = len(result.trades)
        return result

    # -- helpers -----------------------------------------------------

    def _close_position(
        self,
        state: SignalState,
        position: OpenPosition,
        *,
        equity_before_close: float,
    ) -> TradeRecord:
        """Close the position and compute realised P&L.

        Phase 1 P&L mirrors the decision engine's leveraged-underlying
        approximation so triple-barrier exits map to the right $ values.
        Concretely: P&L = leverage x underlying_ret x notional. The
        notional = entry_debit x contracts (this is the $ at risk).
        Leverage is 4 (median 50Δ 30-60 DTE call).
        """
        del equity_before_close  # only used for context logging
        leverage = 4.0
        underlying_ret = (state.close - position.entry_close) / position.entry_close
        debit_ret = leverage * (underlying_ret if position.side == "long" else -underlying_ret)
        # Cap debit_ret to the triple-barrier — exit fills can't exceed it.
        debit_ret = max(
            -position.lower_barrier_pct,
            min(position.upper_barrier_pct, debit_ret),
        )
        notional = position.entry_debit_usd * position.contracts
        pnl_dollars = debit_ret * notional
        # Subtract round-trip friction.
        friction = 2.0 * (0.65 + 0.01) * position.contracts
        pnl_dollars -= friction

        if debit_ret >= position.upper_barrier_pct - 1e-9:
            exit_reason = "UPPER"
        elif debit_ret <= -position.lower_barrier_pct + 1e-9:
            exit_reason = "LOWER"
        else:
            exit_reason = "TIME"

        return TradeRecord(
            trade_id=f"{state.symbol}-{position.entry_ts.value}-{state.ts.value}",
            symbol=state.symbol,
            entry_ts=position.entry_ts,
            exit_ts=state.ts,
            entry_close=position.entry_close,
            exit_close=state.close,
            contracts=position.contracts,
            sizing_dollars=notional,
            pnl_dollars=pnl_dollars,
            exit_reason=exit_reason,
        )

    def _make_replay_row(
        self,
        state: SignalState,
        decision: Decision,
        *,
        ev: float,
        win_rate_prior: float,
        payoff_ratio: float,
        kelly_fraction: float,
        sizing_dollars: float,
        gates_passed: tuple[str, ...],
        gates_failed: tuple[str, ...],
        reason: str,
    ) -> dict[str, Any]:
        """Build the per-bar replay row, ready for parquet write."""
        # Extract per-indicator nested data into the cockpit-shape columns.
        inds = state.indicators
        return {
            "ts": int(state.ts.timestamp()),
            "symbol": state.symbol,
            "open": float(state.open),
            "high": float(state.high),
            "low": float(state.low),
            "close": float(state.close),
            "volume": int(state.volume),
            "regime": state.regime,
            "ind_quant_pivots": _ind_payload(inds["quant_pivots"]),
            "ind_momentum_cont": _ind_payload(inds["momentum_cont"]),
            "ind_reversal": _ind_payload(inds["reversal"]),
            "ind_raf": _ind_payload(inds["raf"]),
            "ind_10x": _ind_payload(inds["ten_x"]),
            "ind_hilo_pro": _ind_payload(inds["hilo_pro"]),
            "ind_squeeze_ultra": _ind_payload(inds["squeeze_ultra"]),
            "confluence_score": float(state.confluence_score),
            "sleeves_qualified": list(state.sleeves_qualified),
            "decision_action": decision.action,
            "decision_payload_json": _payload_json(decision),
            "ev": float(ev),
            "win_rate_prior": float(win_rate_prior),
            "payoff_ratio": float(payoff_ratio),
            "kelly_fraction": float(kelly_fraction),
            "sizing_dollars": float(sizing_dollars),
            "gates_passed": list(gates_passed),
            "gates_failed": list(gates_failed),
            "reason": reason,
            "ema_10": float(state.ema_10),
            "ema_20": float(state.ema_20),
            "ema_60": float(state.ema_60),
            "ema_120": float(state.ema_120),
            "ema_252": float(state.ema_252),
        }


def _ind_payload(state: Any) -> dict[str, float | str]:
    """Pack an :class:`IndicatorState` as a column dict."""
    return {
        "value": float(state.value),
        "signal": state.signal,
        "weight": float(state.weight),
    }


def _payload_json(decision: Decision) -> str:
    """JSON-encode the decision payload for the parquet column."""
    import json

    payload = decision.payload
    obj = {
        k: v
        for k, v in {
            "side": payload.side,
            "strike": payload.strike,
            "expiry": payload.expiry,
            "contracts": payload.contracts,
        }.items()
        if v is not None
    }
    return json.dumps(obj, sort_keys=True)
