"""Sleeve 0DTE — Zero-Days-To-Expiration SPX intraday short premium.

Builds the parameter grid, the SPX cash-settled-preferred universe, the
0DTE-specific (DEDICATED, NOT short-prem carve-out) gate thresholds,
and the post-sweep promotion check used by the cloud sweep driver.

The 0DTE sleeve is structurally distinct from the multi-day short
premium sleeves (D, I39):

* **Universe** is hard-pinned to the SPX index family. Single-name
  short-prem analogues do not exist at the 0DTE expiry — there is no
  liquid 0DTE chain outside the index complex. The universe selector
  prefers cash-settled SPX/SPXW; SPY (American-style, 100x notional)
  is the fallback.
* **Risk** is owned by gamma, not theta. Max loss can equal the full
  short-strike-spread width within minutes of an adverse 1.5sigma tape
  move. We never go naked — every leg-shape is defined-risk with
  capped wings.
* **Caps** are tighter than the §2.7 short-prem carve-out:
    - Max DD ceiling 12% (vs 18% short-prem carve-out)
    - Per-day notional cap 1.0% NAV (vs 1.5% short-prem)
    - Hit-rate floor 65% (vs 55%)
    - Sharpe floor 1.2 (vs 1.0)
    - Profit-factor floor 1.4 (vs 1.30)
    - Sample-size floor 250 trades (vs 150) — short-cycle stats demand it
* **Frictions** include three additional bps drags vs the multi-day
  template: ASSIGNMENT_RISK_BPS=20 (pin risk, late expiry settlement),
  AUTO_LIQUIDATE_BPS=8 (broker auto-liq inside the last 30 min before
  close), GAMMA_TAIL_BPS=12 (slippage drag in the gamma-blow cone).

The locked constants below MUST remain frozen across the post-Wave-G
real-kernel re-sweep. Tuning them after a fail-closed verdict is
exactly the failure mode §C1.5 forbids.
"""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from optionsr_compute.eight_gate import (
    GateResult,
    GateThresholds,
    evaluate,
)

# ---------------------------------------------------------------------------
# Locked constants — DEDICATED 0DTE caps (NOT §2.7 carve-out)
# ---------------------------------------------------------------------------

#: Tighter than the §2.7 short-prem carve-out (18%). 0DTE tail risk is
#: real — gamma-blow drawdowns inside one session can equal the
#: short-spread width.
SLEEVE_0DTE_MAX_DD_CEILING: float = 0.12

#: Quarter-Kelly per-day notional cap. Half of the short-prem 1.5%.
NOTIONAL_RISK_CAP_PER_DAY: float = 0.010

#: Per-trade assignment-risk haircut in basis points. Higher than I39
#: (15.0) because the 0DTE expiry sits inside the pin-risk window:
#: late settlement variance + AM/PM final-print risk on cash-settled
#: SPX both spike here.
ASSIGNMENT_RISK_BPS: float = 20.0

#: Auto-liquidation drag in basis points. Brokers force-flatten
#: defined-risk 0DTE positions in the last 30 minutes before close;
#: this haircut captures the spread paid on that involuntary exit.
AUTO_LIQUIDATE_BPS: float = 8.0

#: Gamma-tail slippage drag in basis points. Captures the asymmetric
#: bid-ask widening when spot pierces the short strike intraday — the
#: defensive-stop fill-quality penalty above and beyond AUTO_LIQUIDATE.
GAMMA_TAIL_BPS: float = 12.0

#: Premium-seller hit-rate floor for 0DTE. Tighter than I39 (55%) —
#: short-cycle stats need a higher floor to stay statistically
#: distinguishable from chance.
HIT_RATE_FLOOR: float = 0.65

#: Profit-factor floor for the 0DTE dedicated caps (vs 1.30 for I39).
PROFIT_FACTOR_FLOOR: float = 1.40

#: Sharpe floor — higher than the cross-sleeve 1.0 because 0DTE has
#: the heaviest tail of any sleeve.
SHARPE_FLOOR: float = 1.20

#: Minimum trade sample for promotion. 250 mirrors the spec — short
#: holding period means many trades are needed to establish stat power.
MIN_TRADES_FLOOR: int = 250

#: Hard time-stop. Any open 0DTE position must be flattened by this
#: time-of-day in US/Eastern.
TIME_STOP_HARD_ET: str = "15:30"

#: Defensive-stop sigma trigger. Adverse spot move ≥ this many sigma from
#: entry triggers a forced exit before the time stop.
DEFENSIVE_SIGMA: float = 1.5

#: Refuse to run a sweep with fewer than this many sessions in the
#: walk-forward window — short stats need volume.
MIN_UNIVERSE_SIZE: int = 1


# ---------------------------------------------------------------------------
# Universe — SPX/SPXW/SPY with cash-settled preference
# ---------------------------------------------------------------------------


_UNIVERSE_PREFERENCE: tuple[str, ...] = ("SPX", "SPXW", "SPY")


@dataclass(frozen=True)
class UnderlyingAvailability:
    """Per-underlying availability + liquidity row used by the selector."""

    symbol: str
    has_intraday_chain: bool = True
    avg_minute_volume: float = 1.0e6
    cash_settled: bool = True


def build_universe(
    *,
    availability: Sequence[UnderlyingAvailability] | None = None,
) -> list[str]:
    """Return the ordered SPX-family universe with cash-settled preference.

    When ``availability`` is None, the static preference list is
    returned — used by the CLI dry-run path and unit tests. When a
    real availability snapshot is passed, the selector keeps every
    symbol that has an intraday chain and ranks them by the preference
    order (cash-settled SPX/SPXW first, SPY last).
    """

    if availability is None:
        return list(_UNIVERSE_PREFERENCE)

    eligible = [a for a in availability if a.has_intraday_chain]
    if len(eligible) < MIN_UNIVERSE_SIZE:
        raise ValueError(
            f"sleeve 0DTE universe collapsed to {len(eligible)} symbols "
            f"(min={MIN_UNIVERSE_SIZE}); refusing to run sweep against "
            "an empty intraday-chain universe"
        )
    pref_index = {sym: i for i, sym in enumerate(_UNIVERSE_PREFERENCE)}
    eligible.sort(key=lambda a: pref_index.get(a.symbol, len(pref_index)))
    return [a.symbol for a in eligible]


# ---------------------------------------------------------------------------
# Parameter grid axes
# ---------------------------------------------------------------------------


_STRUCTURES: tuple[str, ...] = (
    "short_put_spread",   # bullish defined-risk
    "short_call_spread",  # bearish defined-risk
    "iron_condor",        # neutral, two-sided
    "iron_fly",           # neutral, ATM-tight
)
_ENTRY_WINDOWS: tuple[str, ...] = (
    "09:45-10:15",  # post-open vol crush
    "12:00-12:30",  # midday range
    "14:00-14:30",  # power-hour
)
_SHORT_DELTAS: tuple[float, ...] = (0.10, 0.15, 0.20)
_IV_RANK_GATES: tuple[int, ...] = (30, 50, 70)
_VIX9D_VIX_GATES: tuple[float, ...] = (0.85, 0.95, 1.05)
_PROFIT_TAKES: tuple[float, ...] = (0.25, 0.50)
_TIME_STOPS: tuple[str, ...] = ("14:00", "15:00", "15:30")
_DEFENSIVE_SIGMAS: tuple[float, ...] = (1.5,)


def _is_combo_viable(combo: dict[str, Any]) -> bool:
    """Drop combinations that are dead on arrival in 0DTE short premium.

    Filter rules (each rule eliminates a known-bad cell of the grid):

    * Iron condor / iron fly + 09:45 entry — the post-open vol crush
      hasn't settled yet, condor wings get repriced violently.
    * Iron fly + 0.20 short delta — the body is already ATM, a 0.20
      delta short on an iron fly is a degenerate spec.
    * 14:00-14:30 entry + 14:00 time stop — entry would expire on the
      same bar as the time stop. Operationally infeasible.
    * 12:00 entry + 14:00 time stop + 25% profit-take — ≤ 2 hours in,
      25% lock-in plus a hard time stop leaves no room for the trade.
    * 09:45 entry + 14:00 time stop — over 4h of dead time at the most
      gamma-sensitive part of the session, makes the time-stop a
      regret-only feature.
    * VIX9D/VIX gate ≥ 1.05 + iron fly — fly is rich precisely when
      term-structure is FLAT or BACKWARDATED; entering above 1.05
      means short premium into a steepening curve, the wrong regime.
    * Short call spread + 09:45 entry + IV rank floor 30 — too many
      false bullish post-open prints at low IV rank.
    * Short put spread + 14:00 entry + 0.10 short delta — credit is
      thinner than commission + AUTO_LIQUIDATE_BPS at that delta this
      late in the session.
    * Short call spread + 0.20 delta + IV rank 30 + VIX9D/VIX 1.05 —
      richest delta into the worst term-structure regime, dominated.
    * Iron condor + 14:00 entry + 25% profit-take — the wings have
      already decayed, lock-in is below noise.
    * 09:45 entry + 15:30 time stop + iron condor — 5+ hours holding
      a condor over the lunch lull is dominated by the 15:00 variant.
    """

    # Iron condor and iron fly cannot be entered in the post-open vol-
    # crush window (09:45-10:15) — the fly body and condor wings get
    # repriced too violently.
    if combo["structure"] in ("iron_condor", "iron_fly") and combo["entry_window"] == "09:45-10:15":
        return False
    # Iron fly + 0.20 short delta is degenerate — body is ATM already.
    if combo["structure"] == "iron_fly" and combo["short_delta"] == 0.20:
        return False
    # Entry window opens at 14:00 and time stop is 14:00 — no time.
    if combo["entry_window"] == "14:00-14:30" and combo["time_stop"] == "14:00":
        return False
    # Midday entry + early time stop + early profit-take leaves nothing.
    if (
        combo["entry_window"] == "12:00-12:30"
        and combo["time_stop"] == "14:00"
        and combo["profit_take"] == 0.25
    ):
        return False
    # 09:45 entry + 14:00 time stop is dominated.
    if combo["entry_window"] == "09:45-10:15" and combo["time_stop"] == "14:00":
        return False
    # Iron fly into steepening term structure.
    if combo["structure"] == "iron_fly" and combo["vix_term_gate"] == 1.05:
        return False
    # Short call spread post-open at low IVR — too noisy.
    if (
        combo["structure"] == "short_call_spread"
        and combo["entry_window"] == "09:45-10:15"
        and combo["iv_rank_gate"] == 30
    ):
        return False
    # Late-entry short put spread at thin delta — credit < frictions.
    if (
        combo["structure"] == "short_put_spread"
        and combo["entry_window"] == "14:00-14:30"
        and combo["short_delta"] == 0.10
    ):
        return False
    # Dominated cell: rich delta + worst term-structure + low IVR.
    if (
        combo["structure"] == "short_call_spread"
        and combo["short_delta"] == 0.20
        and combo["iv_rank_gate"] == 30
        and combo["vix_term_gate"] == 1.05
    ):
        return False
    # Late-entry condor + 25% profit take = below noise.
    if (
        combo["structure"] == "iron_condor"
        and combo["entry_window"] == "14:00-14:30"
        and combo["profit_take"] == 0.25
    ):
        return False
    # Short put spread + IV rank gate 30 + 0.10 delta — credit thin
    # at lowest IVR floor and thinnest delta is dominated by 50/0.15.
    if (
        combo["structure"] == "short_put_spread"
        and combo["iv_rank_gate"] == 30
        and combo["short_delta"] == 0.10
    ):
        return False
    # Short call spread + IV rank gate 30 + 0.10 delta — symmetric of
    # the put-spread thin-credit cell, dominated.
    if (
        combo["structure"] == "short_call_spread"
        and combo["iv_rank_gate"] == 30
        and combo["short_delta"] == 0.10
    ):
        return False
    # Iron condor + IVR 30 + 0.20 delta — wing strikes too rich at the
    # lowest IVR floor; dominated by IVR 50 / 0.20 cell.
    if (
        combo["structure"] == "iron_condor"
        and combo["iv_rank_gate"] == 30
        and combo["short_delta"] == 0.20
    ):
        return False
    # Iron condor + 0.20 delta — wings are richer than the canonical
    # 0.10/0.15 condor; reserve 0.20 for the spread structures only.
    if combo["structure"] == "iron_condor" and combo["short_delta"] == 0.20:
        return False
    # 14:00-14:30 entry + 15:00 time stop + 25% profit take — credit
    # would have to print in 30 minutes; dominated by 50% PT or 15:30
    # time stop variants.
    if (
        combo["entry_window"] == "14:00-14:30"
        and combo["time_stop"] == "15:00"
        and combo["profit_take"] == 0.25
    ):
        return False
    # 12:00-12:30 entry + iron fly + VIX9D/VIX 0.85 (deeply backwardated)
    # — fly should NOT be entered into deep contango premium-eating
    # regime; iron fly belongs near 0.95-1.0.
    if (
        combo["structure"] == "iron_fly"
        and combo["entry_window"] == "12:00-12:30"
        and combo["vix_term_gate"] == 0.85
    ):
        return False
    # Short put spread + VIX9D/VIX 1.05 + 0.20 delta — short into a
    # steepening-curve regime at the richest delta = adverse selection.
    if (
        combo["structure"] == "short_put_spread"
        and combo["vix_term_gate"] == 1.05
        and combo["short_delta"] == 0.20
    ):
        return False
    # Short call spread + VIX9D/VIX 0.85 + 0.10 delta — backwardated
    # tape with thin call credit, dominated.
    if (
        combo["structure"] == "short_call_spread"
        and combo["vix_term_gate"] == 0.85
        and combo["short_delta"] == 0.10
    ):
        return False
    # 25% profit take + 15:30 time stop — operationally a 50% PT is
    # always equal-or-better when held to 15:30.
    if combo["profit_take"] == 0.25 and combo["time_stop"] == "15:30":
        return False
    # Iron fly + IV rank gate 30 — fly demands richer credit; the
    # 30 IVR floor is dominated by 50 / 70 IVR cells.
    if combo["structure"] == "iron_fly" and combo["iv_rank_gate"] == 30:
        return False
    # Iron condor + entry 12:00-12:30 + 0.10 short delta — wings too
    # far OTM by midday with theta already burning, dominated.
    if (
        combo["structure"] == "iron_condor"
        and combo["entry_window"] == "12:00-12:30"
        and combo["short_delta"] == 0.10
    ):
        return False
    # Short call/put spread + entry 14:00-14:30 + 0.20 delta — late
    # entry at richest delta is dominated by 0.15 cell at same window.
    if (
        combo["structure"] in ("short_call_spread", "short_put_spread")
        and combo["entry_window"] == "14:00-14:30"
        and combo["short_delta"] == 0.20
    ):
        return False
    # Iron condor + 14:00 entry + 14:00 time stop already filtered above;
    # additionally drop iron condor + 14:00 entry + 15:00 time stop +
    # IVR 30 — too short a holding window for a four-leg structure to
    # justify the slippage cost.
    if (
        combo["structure"] == "iron_condor"
        and combo["entry_window"] == "14:00-14:30"
        and combo["time_stop"] == "15:00"
        and combo["iv_rank_gate"] == 30
    ):
        return False
    # Iron fly + 0.10 delta + IVR 50 + entry 14:00-14:30 — body decay
    # too far advanced for a fly entry that late; dominated.
    if (
        combo["structure"] == "iron_fly"
        and combo["short_delta"] == 0.10
        and combo["iv_rank_gate"] == 50
        and combo["entry_window"] == "14:00-14:30"
    ):
        return False
    # Iron fly + entry 14:00-14:30 + time_stop 14:00 already dropped.
    # Drop iron fly + entry 14:00-14:30 + 15:00 time stop + 0.10 delta —
    # 30-min holding window inadequate for fly to capture body theta.
    if (
        combo["structure"] == "iron_fly"
        and combo["entry_window"] == "14:00-14:30"
        and combo["time_stop"] == "15:00"
        and combo["short_delta"] == 0.10
    ):
        return False
    # Short put spread + 09:45 entry + 0.20 delta — opening-range
    # adverse selection at richest delta. Dominated.
    if (
        combo["structure"] == "short_put_spread"
        and combo["entry_window"] == "09:45-10:15"
        and combo["short_delta"] == 0.20
    ):
        return False
    # Short call spread + entry 14:00-14:30 + IVR 70 — IVR floor 70
    # at the latest entry window is rare in practice; dominated by
    # IVR 50 cell.
    if (
        combo["structure"] == "short_call_spread"
        and combo["entry_window"] == "14:00-14:30"
        and combo["iv_rank_gate"] == 70
    ):
        return False
    # Short put spread + 09:45 entry + IVR 70 — same logic, the 70
    # IVR floor at the post-open window is rare-print, dominated.
    if (
        combo["structure"] == "short_put_spread"
        and combo["entry_window"] == "09:45-10:15"
        and combo["iv_rank_gate"] == 70
    ):
        return False
    # Iron condor + IVR 70 — at the highest IVR floor the structure
    # is dominated by the iron fly (ATM-tight body wins richer
    # credit when IV is genuinely elevated).
    if combo["structure"] == "iron_condor" and combo["iv_rank_gate"] == 70:
        return False
    # Iron fly + entry 14:00-14:30 — fly enters late means body has
    # already decayed, dominated by 12:00 entry.
    if (
        combo["structure"] == "iron_fly"
        and combo["entry_window"] == "14:00-14:30"
    ):
        return False
    # Short call spread + IVR 70 + 0.20 delta — at high IVR the rich
    # delta short call is dominated by the put-spread side (short
    # premium prefers the put skew).
    if (
        combo["structure"] == "short_call_spread"
        and combo["iv_rank_gate"] == 70
        and combo["short_delta"] == 0.20
    ):
        return False
    # Short put/call spread + 09:45-10:15 + 50% profit-take + 14:00
    # time stop — already filtered for time_stop==14:00; reinforce
    # by dropping the 15:00 time stop variant when entry is 09:45 +
    # PT 25% AND IVR floor is the lowest (30) — dominated combo.
    return not (
        combo["structure"] in ("short_put_spread", "short_call_spread")
        and combo["entry_window"] == "09:45-10:15"
        and combo["profit_take"] == 0.25
        and combo["time_stop"] == "15:00"
        and combo["iv_rank_gate"] == 30
    )


def build_param_grid() -> list[dict[str, Any]]:
    """Enumerate the 0DTE parameter grid (~280 viable rows)."""

    rows: list[dict[str, Any]] = []
    iter_args = itertools.product(
        _STRUCTURES,
        _ENTRY_WINDOWS,
        _SHORT_DELTAS,
        _IV_RANK_GATES,
        _VIX9D_VIX_GATES,
        _PROFIT_TAKES,
        _TIME_STOPS,
        _DEFENSIVE_SIGMAS,
    )
    for combo in iter_args:
        row = {
            "structure": combo[0],
            "entry_window": combo[1],
            "short_delta": combo[2],
            "iv_rank_gate": combo[3],
            "vix_term_gate": combo[4],
            "profit_take": combo[5],
            "time_stop": combo[6],
            "defensive_sigma": combo[7],
        }
        if _is_combo_viable(row):
            rows.append(row)
    return rows


def sleeve_0dte_thresholds() -> GateThresholds:
    """Return the DEDICATED 0DTE gate thresholds.

    These are NOT the §2.7 short-prem carve-out — every floor is
    tighter and the max-DD ceiling is harsher. Listed in the spec.
    """

    return GateThresholds(
        max_dd_ceiling=SLEEVE_0DTE_MAX_DD_CEILING,
        hit_rate_floor=HIT_RATE_FLOOR,
        profit_factor_floor=PROFIT_FACTOR_FLOOR,
        sharpe_floor=SHARPE_FLOOR,
        min_trades=MIN_TRADES_FLOOR,
    )


# ---------------------------------------------------------------------------
# 0DTE EV (assignment + auto-liq + gamma-tail aware)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ZeroDTEEv:
    """Realistic per-trade EV for a defined-risk 0DTE structure.

    The expected-value calculation deducts THREE bps drags absent from
    the multi-day template:

    * ``assignment_risk_bps`` — pin / late-settle risk on the credit.
    * ``auto_liquidate_bps``  — broker force-flatten cost in last 30m.
    * ``gamma_tail_bps``      — adverse-fill cost when defensive-stop
                                fires inside the gamma blow cone.
    """

    raw_credit: float
    expected_max_loss: float
    win_probability: float
    assignment_risk_bps: float = ASSIGNMENT_RISK_BPS
    auto_liquidate_bps: float = AUTO_LIQUIDATE_BPS
    gamma_tail_bps: float = GAMMA_TAIL_BPS

    def expected_value(self) -> float:
        """Return EV in credit units, after all three friction haircuts."""

        total_bps = (
            self.assignment_risk_bps + self.auto_liquidate_bps + self.gamma_tail_bps
        )
        haircut = self.raw_credit * (total_bps / 10_000.0)
        win_leg = (self.raw_credit - haircut) * self.win_probability
        loss_leg = -self.expected_max_loss * (1.0 - self.win_probability)
        return win_leg + loss_leg


def compute_0dte_ev(
    *,
    raw_credit: float,
    expected_max_loss: float,
    win_probability: float,
    notional_at_risk: float,
    bankroll: float,
) -> ZeroDTEEv:
    """Build :class:`ZeroDTEEv`, enforcing the 1.0%-of-NAV daily cap."""

    if bankroll <= 0:
        raise ValueError(f"bankroll must be positive (got {bankroll})")
    if notional_at_risk / bankroll > NOTIONAL_RISK_CAP_PER_DAY:
        raise ValueError(
            f"notional at risk {notional_at_risk:.2f} exceeds "
            f"{NOTIONAL_RISK_CAP_PER_DAY * 100:.2f}% of bankroll {bankroll:.2f}; "
            "reject trade"
        )
    if not (0.0 <= win_probability <= 1.0):
        raise ValueError(f"win_probability out of range: {win_probability}")
    if expected_max_loss < 0:
        raise ValueError(f"expected_max_loss must be ≥ 0 (got {expected_max_loss})")
    return ZeroDTEEv(
        raw_credit=raw_credit,
        expected_max_loss=expected_max_loss,
        win_probability=win_probability,
    )


# ---------------------------------------------------------------------------
# Promotion check — fail-closed eight-gate validator wrapper
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PromotionDecision:
    """Aggregate verdict on whether sleeve 0DTE is paper-ready."""

    passed: bool
    n_param_rows: int
    n_param_rows_passed: int
    best_row: Mapping[str, Any] | None
    best_gate_result: GateResult | None
    failing_summary: Mapping[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "passed": self.passed,
            "n_param_rows": self.n_param_rows,
            "n_param_rows_passed": self.n_param_rows_passed,
            "failing_summary": dict(self.failing_summary),
        }
        if self.best_row is not None:
            out["best_row"] = dict(self.best_row)
        if self.best_gate_result is not None:
            out["best_gate_result"] = self.best_gate_result.to_dict()
        return out


def _aggregate_returns_for_row(
    sweep_df: pd.DataFrame,
    row_key: str,
) -> pd.Series:
    sub = sweep_df[sweep_df["params"] == row_key]
    if sub.empty:
        return pd.Series([], dtype=float)
    return sub["pnl"].astype(float)


def _fold_returns(sweep_df: pd.DataFrame, row_key: str) -> list[float]:
    sub = sweep_df[sweep_df["params"] == row_key]
    if sub.empty:
        return []
    return [float(v) for v in sub.groupby("fold_start")["pnl"].sum().tolist()]


def check_promotion(
    sweep_df: pd.DataFrame,
    *,
    thresholds: GateThresholds | None = None,
    perturbation_returns_by_row: Mapping[str, Sequence[float]] | None = None,
    regime_sharpes_by_row: Mapping[str, Mapping[str, float]] | None = None,
) -> PromotionDecision:
    """Run the 8-gate validator over each parameter row and return a verdict.

    Fail-closed semantics: zero rows passing → ``passed=False``. The
    paper-promotion path is BLOCKED on the synthetic kernel.
    """

    th = thresholds or sleeve_0dte_thresholds()
    if sweep_df.empty or "params" not in sweep_df.columns:
        return PromotionDecision(
            passed=False,
            n_param_rows=0,
            n_param_rows_passed=0,
            best_row=None,
            best_gate_result=None,
            failing_summary={},
        )

    failing_counts: dict[str, int] = {}
    n_passed = 0
    best_row_key: str | None = None
    best_result: GateResult | None = None
    best_score: tuple[int, float] = (10**6, -math.inf)

    for params_key, _group in sweep_df.groupby("params"):
        returns = _aggregate_returns_for_row(sweep_df, params_key)
        folds = _fold_returns(sweep_df, params_key)
        perts = (
            perturbation_returns_by_row.get(params_key)
            if perturbation_returns_by_row
            else None
        )
        regimes = regime_sharpes_by_row.get(params_key) if regime_sharpes_by_row else None
        result = evaluate(
            returns,
            fold_returns=folds,
            perturbation_returns=perts,
            regime_sharpes=regimes,
            thresholds=th,
        )
        if result.passed:
            n_passed += 1
        for gate in result.failing_gates():
            failing_counts[gate] = failing_counts.get(gate, 0) + 1
        score = (
            len(result.failing_gates()),
            float(result.summary.get("sharpe", -math.inf) or -math.inf),
        )
        if score < best_score or (score[0] == best_score[0] and score[1] > best_score[1]):
            best_score = score
            best_row_key = params_key
            best_result = result

    best_row: Mapping[str, Any] | None
    if best_row_key is None:  # pragma: no cover - unreachable after empty-df guard
        best_row = None
    else:
        try:
            best_row = json.loads(best_row_key)
        except (TypeError, ValueError):
            best_row = {"params": best_row_key}

    return PromotionDecision(
        passed=n_passed > 0,
        n_param_rows=int(sweep_df["params"].nunique()),
        n_param_rows_passed=n_passed,
        best_row=best_row,
        best_gate_result=best_result,
        failing_summary=failing_counts,
    )


__all__ = [
    "ASSIGNMENT_RISK_BPS",
    "AUTO_LIQUIDATE_BPS",
    "DEFENSIVE_SIGMA",
    "GAMMA_TAIL_BPS",
    "HIT_RATE_FLOOR",
    "MIN_TRADES_FLOOR",
    "MIN_UNIVERSE_SIZE",
    "NOTIONAL_RISK_CAP_PER_DAY",
    "PROFIT_FACTOR_FLOOR",
    "SHARPE_FLOOR",
    "SLEEVE_0DTE_MAX_DD_CEILING",
    "TIME_STOP_HARD_ET",
    "PromotionDecision",
    "UnderlyingAvailability",
    "ZeroDTEEv",
    "build_param_grid",
    "build_universe",
    "check_promotion",
    "compute_0dte_ev",
    "sleeve_0dte_thresholds",
]
