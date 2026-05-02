"""The six pre-trade EV gates from ``007_ev_gates.md``.

Implements gates 1-6 in the same evaluation order as the doc (cheap
binary first, EV last):

    Gate 5 (spread)
    Gate 6 (time-of-day window)
    Gate 4 (IV-vega cap)
    Gate 1 (raw EV > 0)
    Gate 2 (haircut EV > 0, edge halved)
    Gate 3 (two-sided self-quote, ±7.5% half-spread)

A trade passes only if **all six** pass. The ``GateEvaluation`` records
which gates passed / failed so the decision pipeline can write that to
the cockpit replay row.

Phase 1 simplifications (all documented in the summary):

* Gate 4 is evaluated as a **hard refuse** rather than the
  sizing-down-then-re-eval path described in 007_ev_gates §5.2. The
  sizing-down loop is a Phase 2 refinement.
* Gate 6 default window is 14:00-19:30 UTC (10:00-15:30 ET) — matches
  ``007_ev_gates.md`` §7.1. Configurable.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd
import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class GateConfig:
    """Tunable thresholds for the six gates."""

    # Gate 5 — spread.
    long_leg_spread_max_pct: float = 0.05
    short_leg_spread_max_pct: float = 0.10

    # Gate 6 — time-of-day window. UTC hours/minutes (10:00-15:30 ET).
    # Pre-DST: 14:00-19:30 UTC. Post-DST: 13:00-18:30 UTC. We use a wide
    # window 13:30-19:30 UTC to be robust to DST transitions; the live
    # system pulls exact ET clock per-day.
    intraday_start_utc: tuple[int, int] = (13, 30)
    intraday_end_utc: tuple[int, int] = (19, 30)

    # Gate 4 — vega cap.
    per_iv_vega_pct: float = 0.01

    # Gate 3 — self-quote half-spread.
    self_quote_half_spread: float = 0.075

    # Friction model — used by gates 1, 2.
    commission_per_contract: float = 0.65
    fee_per_contract: float = 0.01

    # Triple-barrier defaults (drive W/L in the EV formula).
    upper_barrier_pct: float = 0.60
    lower_barrier_pct: float = 0.50


@dataclass(frozen=True)
class GateEvaluation:
    """Per-trade pass/fail per gate plus aggregate."""

    gate_results: dict[str, dict[str, float | bool]] = field(default_factory=dict)
    gates_passed: tuple[str, ...] = ()
    gates_failed: tuple[str, ...] = ()
    ev_raw: float = 0.0
    ev_haircut: float = 0.0
    p_win: float = 0.0
    p_win_haircut: float = 0.0
    win_payoff_dollars: float = 0.0
    loss_payoff_dollars: float = 0.0

    @property
    def all_passed(self) -> bool:
        """True iff every gate passed."""
        return len(self.gates_failed) == 0


@dataclass(frozen=True)
class GateInputs:
    """Per-candidate inputs for the six gates."""

    ts: pd.Timestamp
    p_win: float  # win-rate prior
    debit_usd: float  # $ paid per contract (long-call debit or vertical net debit)
    contracts: int
    long_leg_spread_pct: float = 0.0
    short_leg_spread_pct: float | None = None  # None for long calls
    candidate_iv_vega_per_iv_pt: float = 0.0  # vega per IV pt x contracts
    book_iv_vega_per_iv_pt: float = 0.0  # current open book vega
    bankroll_usd: float = 6000.0
    market_mid_usd: float | None = None  # market mid; if None, gate 3 skips


class EVGate:
    """Six-gate evaluator.

    Stateless; deterministic; pure function of inputs.
    """

    def __init__(self, config: GateConfig | None = None) -> None:
        self.config = config or GateConfig()

    def evaluate(self, inputs: GateInputs) -> GateEvaluation:
        """Run all six gates against the candidate."""
        cfg = self.config
        results: dict[str, dict[str, float | bool]] = {}
        passed: list[str] = []
        failed: list[str] = []

        # Friction $ — round-trip (entry + exit) per contract.
        friction = 2.0 * (cfg.commission_per_contract + cfg.fee_per_contract) * inputs.contracts

        # W and L $ — triple-barrier x debit x contracts x 100 shares per
        # contract. Debit is *per contract* in $ (so debit x contracts =
        # total $ paid; x 100 to convert to per-share P&L scale).
        # We stay in "total $" by computing W = upper x debit x contracts,
        # L = lower x debit x contracts (the 100x is already inside debit
        # for our convention).
        win_dollars = cfg.upper_barrier_pct * inputs.debit_usd * inputs.contracts
        loss_dollars = cfg.lower_barrier_pct * inputs.debit_usd * inputs.contracts

        # Gate 5 — spread.
        long_pass = inputs.long_leg_spread_pct <= cfg.long_leg_spread_max_pct
        short_pass = (
            inputs.short_leg_spread_pct is None
            or inputs.short_leg_spread_pct <= cfg.short_leg_spread_max_pct
        )
        gate5_pass = bool(long_pass and short_pass)
        results["gate_5_spread"] = {
            "pass": gate5_pass,
            "long_pct": float(inputs.long_leg_spread_pct),
            "short_pct": float(inputs.short_leg_spread_pct or 0.0),
            "long_cap": cfg.long_leg_spread_max_pct,
            "short_cap": cfg.short_leg_spread_max_pct,
        }
        (passed if gate5_pass else failed).append("gate_5_spread")

        # Gate 6 — time window.
        gate6_pass = self._in_time_window(inputs.ts)
        results["gate_6_time_window"] = {
            "pass": gate6_pass,
            "ts_unix": float(inputs.ts.timestamp()),
        }
        (passed if gate6_pass else failed).append("gate_6_time_window")

        # Gate 4 — vega cap.
        cap_dollars = cfg.per_iv_vega_pct * inputs.bankroll_usd
        new_book_vega = inputs.book_iv_vega_per_iv_pt + inputs.candidate_iv_vega_per_iv_pt
        gate4_pass = bool(new_book_vega <= cap_dollars)
        results["gate_4_vega_budget"] = {
            "pass": gate4_pass,
            "book_vega": float(inputs.book_iv_vega_per_iv_pt),
            "candidate_vega": float(inputs.candidate_iv_vega_per_iv_pt),
            "cap": float(cap_dollars),
        }
        (passed if gate4_pass else failed).append("gate_4_vega_budget")

        # Gate 1 — raw EV.
        ev_raw = inputs.p_win * win_dollars - (1.0 - inputs.p_win) * loss_dollars - friction
        gate1_pass = bool(ev_raw > 0.0)
        results["gate_1_ev_raw"] = {
            "pass": gate1_pass,
            "value": float(ev_raw),
            "threshold": 0.0,
        }
        (passed if gate1_pass else failed).append("gate_1_ev_raw")

        # Gate 2 — haircut EV (edge-halved formulation).
        if (win_dollars + loss_dollars) > 0:
            p_break_even = (loss_dollars + friction) / (win_dollars + loss_dollars)
        else:
            p_break_even = 1.0
        edge = inputs.p_win - p_break_even
        edge_haircut = 0.5 * edge
        p_win_haircut = max(0.0, min(1.0, p_break_even + edge_haircut))
        ev_haircut = p_win_haircut * win_dollars - (1.0 - p_win_haircut) * loss_dollars - friction
        gate2_pass = bool(ev_haircut > 0.0)
        results["gate_2_ev_haircut"] = {
            "pass": gate2_pass,
            "value": float(ev_haircut),
            "p_break_even": float(p_break_even),
            "p_win_haircut": float(p_win_haircut),
            "threshold": 0.0,
        }
        (passed if gate2_pass else failed).append("gate_2_ev_haircut")

        # Gate 3 — two-sided self-quote.
        if inputs.market_mid_usd is None:
            gate3_pass = True
            results["gate_3_self_quote"] = {
                "pass": True,
                "skipped": True,
            }
        else:
            self_fair_value = (
                inputs.p_win * cfg.upper_barrier_pct * inputs.debit_usd
                - (1.0 - inputs.p_win) * cfg.lower_barrier_pct * inputs.debit_usd
                - (cfg.commission_per_contract + cfg.fee_per_contract)
            )
            self_bid = self_fair_value - cfg.self_quote_half_spread * inputs.debit_usd
            self_ask = self_fair_value + cfg.self_quote_half_spread * inputs.debit_usd
            sane = self_bid < self_ask
            inside = self_bid <= inputs.market_mid_usd <= self_ask
            gate3_pass = bool(sane and inside)
            results["gate_3_self_quote"] = {
                "pass": gate3_pass,
                "self_bid": float(self_bid),
                "self_ask": float(self_ask),
                "market_mid": float(inputs.market_mid_usd),
            }
        (passed if gate3_pass else failed).append("gate_3_self_quote")

        return GateEvaluation(
            gate_results=results,
            gates_passed=tuple(passed),
            gates_failed=tuple(failed),
            ev_raw=float(ev_raw),
            ev_haircut=float(ev_haircut),
            p_win=float(inputs.p_win),
            p_win_haircut=float(p_win_haircut),
            win_payoff_dollars=float(win_dollars),
            loss_payoff_dollars=float(loss_dollars),
        )

    def _in_time_window(self, ts: pd.Timestamp) -> bool:
        """Whether ``ts`` falls inside the configured intraday window."""
        cfg = self.config
        ts_utc = ts.tz_convert("UTC") if ts.tzinfo is not None else ts.tz_localize("UTC")
        hh, mm = ts_utc.hour, ts_utc.minute
        start_h, start_m = cfg.intraday_start_utc
        end_h, end_m = cfg.intraday_end_utc
        ts_minutes = hh * 60 + mm
        start_minutes = start_h * 60 + start_m
        end_minutes = end_h * 60 + end_m
        return bool(start_minutes <= ts_minutes <= end_minutes)
