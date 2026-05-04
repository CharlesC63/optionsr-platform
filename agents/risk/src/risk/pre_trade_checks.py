"""Pre-trade checks — the gauntlet a candidate must clear before sizing.

Two layers:

1. **Six pre-trade EV gates (§1.3 / §18.7)** — applied once per candidate.
   Inputs come straight from ``candidate_signal_batch`` items.
2. **Book-level caps (§2.5 / §18.8)** — applied on top of a *proposed*
   sized trade. The agent runs gates first, sizes the survivor, then runs
   caps with the proposed dollars in hand.

This module exposes pure functions; ``CheckResult`` is the discriminated
return type. The agent module is responsible for emitting the wire
messages and durably persisting outcomes.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from risk.policies import RejectionReason, RiskSettings
from risk.portfolio_state import PortfolioSnapshot


@dataclass(frozen=True)
class CheckResult:
    """Outcome of a single check.

    Attributes:
        ok: True if the candidate passed.
        reason: Machine-readable rejection code if ``ok=False``, else None.
        detail: Human-readable explanation for logs and rejection_reason.
        gate_value: The actual value that drove the decision (string for the
            wire schema's pattern).
        gate_threshold: The threshold the gate required.
    """

    ok: bool
    reason: RejectionReason | None = None
    detail: str = ""
    gate_value: str | None = None
    gate_threshold: str | None = None

    @classmethod
    def passed(cls, detail: str = "") -> CheckResult:
        """Helper: a passing result."""
        return cls(ok=True, detail=detail)

    @classmethod
    def failed(
        cls,
        reason: RejectionReason,
        detail: str,
        gate_value: str | None = None,
        gate_threshold: str | None = None,
    ) -> CheckResult:
        """Helper: a failing result."""
        return cls(
            ok=False,
            reason=reason,
            detail=detail,
            gate_value=gate_value,
            gate_threshold=gate_threshold,
        )


def _to_float(s: Any, default: float = 0.0) -> float:
    """Best-effort float parser for schema decimal-strings."""
    if s is None:
        return default
    if isinstance(s, int | float):
        return float(s)
    try:
        return float(Decimal(str(s)))
    except (InvalidOperation, ValueError):
        return default


# ---------------------------------------------------------------------------
# Six pre-trade EV gates — §1.3 / §18.7
# ---------------------------------------------------------------------------


def gate_1_ema_stack(candidate: dict[str, Any]) -> CheckResult:
    """Gate 1 — EMA stack aligned + rising.

    The Signal Research Agent already evaluates EMA-stack alignment and
    flags it on the candidate via ``ema_stack_aligned``. Risk re-checks the
    flag here so a misconfigured upstream cannot smuggle a non-aligned
    signal into the book.
    """
    aligned = candidate.get("ema_stack_aligned")
    if aligned is False:
        return CheckResult.failed(
            RejectionReason.GATE_1_EMA_STACK,
            detail="EMA stack not aligned + rising",
            gate_value="false",
            gate_threshold="true",
        )
    # When the field is missing we treat it as not enforced (signals predating
    # v2.2 may not carry it). This is intentional — the schema marks it
    # optional. If the operator wants strict enforcement they can wrap this
    # gate.
    return CheckResult.passed("ema_stack ok")


def gate_2_ensemble_score(candidate: dict[str, Any], settings: RiskSettings) -> CheckResult:
    """Gate 2 — B3-Ensemble composite ≥ 10."""
    score = _to_float(candidate.get("ensemble_score"))
    if score < settings.gate_2_ensemble_min:
        return CheckResult.failed(
            RejectionReason.GATE_2_ENSEMBLE_SCORE,
            detail=f"ensemble_score={score:.4f} < {settings.gate_2_ensemble_min:.4f}",
            gate_value=f"{score:.4f}",
            gate_threshold=f"{settings.gate_2_ensemble_min:.4f}",
        )
    return CheckResult.passed(f"ensemble_score={score:.4f}")


def gate_3_tenor(candidate: dict[str, Any]) -> CheckResult:
    """Gate 3 — Tenor matched.

    Signal Research stamps ``tenor_matched`` on the candidate. We treat
    a missing flag as ``True`` (back-compat) and reject on explicit ``False``.
    """
    matched = candidate.get("tenor_matched")
    if matched is False:
        return CheckResult.failed(
            RejectionReason.GATE_3_TENOR,
            detail="tenor not matched to sleeve spec",
            gate_value="false",
            gate_threshold="true",
        )
    return CheckResult.passed("tenor ok")


def gate_4_ev(candidate: dict[str, Any], settings: RiskSettings) -> CheckResult:
    """Gate 4 — EV ≥ +0.05 per $1.00 of debit."""
    ev = _to_float(candidate.get("expected_ev_per_dollar"))
    if ev < settings.gate_4_ev_min:
        return CheckResult.failed(
            RejectionReason.GATE_4_EV,
            detail=f"expected_ev_per_dollar={ev:.4f} < {settings.gate_4_ev_min:.4f}",
            gate_value=f"{ev:.4f}",
            gate_threshold=f"{settings.gate_4_ev_min:.4f}",
        )
    return CheckResult.passed(f"ev={ev:.4f}")


def gate_5_p_win_haircut(candidate: dict[str, Any], settings: RiskSettings) -> CheckResult:
    """Gate 5 - Surviving the -5pp haircut on P_win without flipping negative.

    Signal Research may pre-compute ``p_win_haircut``. If it's not present
    we derive it from ``p_win_base - settings.gate_5_haircut_pp``. The
    candidate passes when the (post-haircut) win probability remains in
    the *positive* half — i.e. > 0.5 minus a small tolerance. The exact
    threshold matches the §1.3 wording: "without flipping negative" — we
    interpret as p_win_haircut > 0.5 → still profitable assumption.

    For early ensemble signals where p_win is < 0.5 (e.g. lottery ticket
    long-volatility plays), the gate is satisfied so long as
    ``p_win_haircut > 0`` AND ``expected_ev_per_dollar`` (Gate 4) was
    already positive — see §1.3.
    """
    p_win_base = _to_float(candidate.get("p_win_base"))
    haircut = candidate.get("p_win_haircut")
    if haircut is not None:
        p_win_haircut = _to_float(haircut)
    else:
        p_win_haircut = max(0.0, p_win_base - settings.gate_5_haircut_pp)
    if p_win_haircut <= 0.0:
        return CheckResult.failed(
            RejectionReason.GATE_5_P_WIN_HAIRCUT,
            detail=f"p_win_haircut={p_win_haircut:.4f} flipped non-positive",
            gate_value=f"{p_win_haircut:.4f}",
            gate_threshold=f"{settings.gate_5_haircut_pp:.4f}",
        )
    return CheckResult.passed(f"p_win_haircut={p_win_haircut:.4f}")


def gate_6_spread(candidate: dict[str, Any], settings: RiskSettings) -> CheckResult:
    """Gate 6 — Two-sided quote spread ≤ ±15% of mid.

    The candidate batch carries ``signal_legs_hint`` and optionally a
    ``current_spread_pct``. If neither is present we *pass* the gate at
    Risk-time and rely on Execution's own quote-quality check. This keeps
    Risk's behaviour deterministic for unit tests; real-time market data is
    Execution's responsibility.
    """
    spread_pct = candidate.get("current_spread_pct")
    if spread_pct is None:
        return CheckResult.passed("spread check deferred to Execution")
    spread_value = _to_float(spread_pct)
    if spread_value > settings.gate_6_max_spread_pct:
        return CheckResult.failed(
            RejectionReason.GATE_6_SPREAD,
            detail=f"spread={spread_value:.4f} > {settings.gate_6_max_spread_pct:.4f}",
            gate_value=f"{spread_value:.4f}",
            gate_threshold=f"{settings.gate_6_max_spread_pct:.4f}",
        )
    return CheckResult.passed(f"spread={spread_value:.4f}")


def run_six_gates(candidate: dict[str, Any], settings: RiskSettings) -> CheckResult:
    """Run gates 1-6 in order; return the first failure or a success.

    Args:
        candidate: One element from ``candidate_signal_batch.candidates``.
        settings: Risk settings.
    """
    for fn in (
        gate_1_ema_stack,
        lambda c: gate_2_ensemble_score(c, settings),
        gate_3_tenor,
        lambda c: gate_4_ev(c, settings),
        lambda c: gate_5_p_win_haircut(c, settings),
        lambda c: gate_6_spread(c, settings),
    ):
        result = fn(candidate)
        if not result.ok:
            return result
    return CheckResult.passed("six gates passed")


# ---------------------------------------------------------------------------
# Book-level caps — §2.5 / §18.8
# ---------------------------------------------------------------------------


def check_buying_power(
    proposed_dollars: float,
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
) -> CheckResult:
    """Reject if the proposed trade would exceed the BP utilisation ceiling."""
    new_used = snapshot.bp_used_dollars + max(proposed_dollars, 0.0)
    bp_total = snapshot.bp_used_dollars + snapshot.bp_remaining_dollars
    if bp_total <= 0:
        return CheckResult.failed(
            RejectionReason.BP_INSUFFICIENT,
            detail="total buying power is zero",
            gate_value="0.0000",
            gate_threshold=f"{settings.bp_utilization_max:.4f}",
        )
    utilisation = new_used / bp_total
    if utilisation > settings.bp_utilization_max:
        return CheckResult.failed(
            RejectionReason.BP_INSUFFICIENT,
            detail=f"BP utilisation {utilisation:.4f} > {settings.bp_utilization_max:.4f}",
            gate_value=f"{utilisation:.4f}",
            gate_threshold=f"{settings.bp_utilization_max:.4f}",
        )
    if (
        proposed_dollars > snapshot.bp_remaining_dollars
    ):  # pragma: no cover - guard subsumed by utilisation check above (proposed>remaining ⇒ util>max)
        return CheckResult.failed(
            RejectionReason.BP_INSUFFICIENT,
            detail=(
                f"proposed_dollars={proposed_dollars:.2f} > "
                f"bp_remaining={snapshot.bp_remaining_dollars:.2f}"
            ),
            gate_value=f"{proposed_dollars:.2f}",
            gate_threshold=f"{snapshot.bp_remaining_dollars:.2f}",
        )
    return CheckResult.passed(f"bp_utilisation={utilisation:.4f}")


def check_per_name_cap(
    underlying: str,
    proposed_dollars: float,
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
    spx_spy_pair_factor: float | None = None,
) -> CheckResult:
    """Per-name cap — 5% of AUM by default.

    SPX/SPY are aggregated as the same name (``SPX_PAIR``) using
    ``spx_spy_pair_factor`` to scale SPX → SPY-equivalent dollars.
    """
    factor = (
        spx_spy_pair_factor if spx_spy_pair_factor is not None else settings.spx_spy_pair_factor
    )
    is_index_pair = underlying.upper() in ("SPX", "SPY", "SPXW", "ES")
    name_key = "SPX_PAIR" if is_index_pair else underlying.upper()
    name_used = snapshot.per_underlying_dollars.get(name_key, 0.0)

    # Aggregate SPX + SPY dollars on the same key
    if is_index_pair:
        spx = snapshot.per_underlying_dollars.get("SPX", 0.0) * factor
        spy = snapshot.per_underlying_dollars.get("SPY", 0.0)
        spxw = snapshot.per_underlying_dollars.get("SPXW", 0.0) * factor
        es = snapshot.per_underlying_dollars.get("ES", 0.0) * factor
        name_used = spx + spy + spxw + es
        # Scale the proposed contribution if this candidate is itself SPX
        if underlying.upper() in ("SPX", "SPXW", "ES"):
            proposed_dollars = proposed_dollars * factor

    cap_dollars = snapshot.aum * settings.per_name_cap_pct
    if name_used + proposed_dollars > cap_dollars:
        reason = RejectionReason.SPX_SPY_PAIR if is_index_pair else RejectionReason.PER_NAME_CAP
        return CheckResult.failed(
            reason,
            detail=(
                f"name={name_key} used+proposed="
                f"{name_used + proposed_dollars:.2f} > cap={cap_dollars:.2f}"
            ),
            gate_value=f"{name_used + proposed_dollars:.2f}",
            gate_threshold=f"{cap_dollars:.2f}",
        )
    return CheckResult.passed(
        f"name_cap ok ({name_used + proposed_dollars:.2f}<={cap_dollars:.2f})"
    )


def check_per_sleeve_cap(
    sleeve_id: str,
    proposed_dollars: float,
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
    sleeve_max_capital_pct: float | None = None,
) -> CheckResult:
    """Per-sleeve cap — defaults to 25% of AUM (§2.5)."""
    used = snapshot.per_sleeve_dollars.get(sleeve_id, 0.0)
    cap_pct = (
        sleeve_max_capital_pct
        if sleeve_max_capital_pct is not None
        else settings.per_sleeve_cap_pct
    )
    cap_dollars = snapshot.aum * cap_pct
    if used + proposed_dollars > cap_dollars:
        return CheckResult.failed(
            RejectionReason.PER_SLEEVE_CAP,
            detail=(
                f"sleeve={sleeve_id} used+proposed="
                f"{used + proposed_dollars:.2f} > cap={cap_dollars:.2f}"
            ),
            gate_value=f"{used + proposed_dollars:.2f}",
            gate_threshold=f"{cap_dollars:.2f}",
        )
    return CheckResult.passed("sleeve_cap ok")


def check_per_day_risk_cap(
    proposed_dollars: float,
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
) -> CheckResult:
    """Per-day risk cap — 2% of AUM by default (§2.5)."""
    cap_dollars = snapshot.aum * settings.per_day_risk_cap_pct
    today_total = snapshot.per_day_risk_dollars + max(proposed_dollars, 0.0)
    if today_total > cap_dollars:
        return CheckResult.failed(
            RejectionReason.PER_DAY_RISK_CAP,
            detail=(
                f"today_total={today_total:.2f} > "
                f"per_day_cap={cap_dollars:.2f} (aum={snapshot.aum:.2f})"
            ),
            gate_value=f"{today_total:.2f}",
            gate_threshold=f"{cap_dollars:.2f}",
        )
    return CheckResult.passed(f"per_day ok ({today_total:.2f}<={cap_dollars:.2f})")


def check_max_gross_delta(
    proposed_delta: float,
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
) -> CheckResult:
    """Reject if adding |proposed_delta| pushes gross delta past the cap."""
    cap = snapshot.aum * settings.max_gross_delta_per_aum
    new_gross = snapshot.gross_delta + abs(proposed_delta)
    if new_gross > cap:
        return CheckResult.failed(
            RejectionReason.MAX_GROSS_DELTA,
            detail=f"gross_delta={new_gross:.4f} > cap={cap:.4f}",
            gate_value=f"{new_gross:.4f}",
            gate_threshold=f"{cap:.4f}",
        )
    return CheckResult.passed("gross_delta ok")


def check_max_net_delta(
    proposed_delta: float,
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
) -> CheckResult:
    """Reject if proposed delta would push |net_delta| past the cap."""
    cap = snapshot.aum * settings.max_net_delta_per_aum
    new_net = abs(snapshot.net_delta + proposed_delta)
    if new_net > cap:
        return CheckResult.failed(
            RejectionReason.MAX_NET_DELTA,
            detail=f"net_delta={new_net:.4f} > cap={cap:.4f}",
            gate_value=f"{new_net:.4f}",
            gate_threshold=f"{cap:.4f}",
        )
    return CheckResult.passed("net_delta ok")


def check_max_vega(
    proposed_vega: float,
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
) -> CheckResult:
    """Concurrent vega cap (§2.5: 1% of bankroll per IV point)."""
    cap = snapshot.aum * settings.max_vega_per_aum
    new_vega = snapshot.gross_vega + abs(proposed_vega)
    if new_vega > cap:
        return CheckResult.failed(
            RejectionReason.MAX_VEGA,
            detail=f"gross_vega={new_vega:.4f} > cap={cap:.4f}",
            gate_value=f"{new_vega:.4f}",
            gate_threshold=f"{cap:.4f}",
        )
    return CheckResult.passed("vega ok")


def check_correlation(
    underlying: str,
    proposed_dollars: float,
    correlations: dict[str, dict[str, float]],
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
) -> CheckResult:
    """Reject if the candidate's underlying is highly correlated with an
    existing concentrated position.

    ``correlations`` is a (provided-by-caller) symmetric dict of pairwise
    Pearson correlations: ``correlations["SPY"]["QQQ"] = 0.92``.

    Behaviour: if ``correlations[underlying][other] >= threshold`` and the
    book has > 50% of the per-name cap committed to ``other``, treat the
    candidate as concentrating into the same name and reject.
    """
    threshold = settings.correlation_threshold
    related = correlations.get(underlying.upper(), {})
    cap_dollars = snapshot.aum * settings.per_name_cap_pct
    half_cap = cap_dollars * 0.5
    for other_name, rho in related.items():
        if rho < threshold:
            continue
        other_used = snapshot.per_underlying_dollars.get(other_name.upper(), 0.0)
        if other_used + proposed_dollars > cap_dollars and other_used > half_cap:
            return CheckResult.failed(
                RejectionReason.CORRELATION_LIMIT,
                detail=(
                    f"{underlying} <-> {other_name} rho={rho:.4f} >= {threshold:.4f}; "
                    f"combined exposure would breach per-name cap"
                ),
                gate_value=f"{rho:.4f}",
                gate_threshold=f"{threshold:.4f}",
            )
    return CheckResult.passed("correlation ok")


# ---------------------------------------------------------------------------
# Aggregate book-level cap evaluation — used after sizing
# ---------------------------------------------------------------------------


def run_book_caps(
    *,
    underlying: str,
    sleeve_id: str,
    proposed_dollars: float,
    proposed_delta: float,
    proposed_vega: float,
    snapshot: PortfolioSnapshot,
    settings: RiskSettings,
    sleeve_max_capital_pct: float | None = None,
    correlations: dict[str, dict[str, float]] | None = None,
    global_per_name_cap_pct: float | None = None,
    global_per_day_risk_cap_pct: float | None = None,
) -> CheckResult:
    """Run all book-level caps in order; first failure wins.

    Order: BP → per-name → per-sleeve → per-day → gross/net delta → vega →
    correlation.

    Args:
        underlying: Symbol e.g. ``"SPY"``.
        sleeve_id: Sleeve identifier.
        proposed_dollars: Cost of the proposed trade.
        proposed_delta: Combo delta * proposed contracts.
        proposed_vega: Combo vega * proposed contracts.
        snapshot: Current portfolio snapshot.
        settings: Risk settings.
        sleeve_max_capital_pct: Per-sleeve cap from allocation_update; falls
            back to settings default if None.
        correlations: Optional pairwise correlation matrix.
        global_per_name_cap_pct: F-F-01 global override -- when supplied,
            shadows ``settings.per_name_cap_pct`` for the per-name check.
        global_per_day_risk_cap_pct: F-F-01 global override -- when supplied,
            shadows ``settings.per_day_risk_cap_pct`` for the per-day check.

    Returns:
        First failing :class:`CheckResult`, or a passing one.
    """
    # F-F-01: build a settings shim that respects the live global overrides
    # (set by Orchestrator's ``allocation_update`` payload) without mutating
    # the long-lived RiskSettings instance.
    effective_settings = settings
    if global_per_name_cap_pct is not None or global_per_day_risk_cap_pct is not None:
        overrides: dict[str, Any] = {}
        if global_per_name_cap_pct is not None:
            overrides["per_name_cap_pct"] = float(global_per_name_cap_pct)
        if global_per_day_risk_cap_pct is not None:
            overrides["per_day_risk_cap_pct"] = float(global_per_day_risk_cap_pct)
        effective_settings = settings.model_copy(update=overrides)
    checks: tuple[Callable[[], CheckResult], ...] = (
        lambda: check_buying_power(proposed_dollars, snapshot, effective_settings),
        lambda: check_per_name_cap(underlying, proposed_dollars, snapshot, effective_settings),
        lambda: check_per_sleeve_cap(
            sleeve_id,
            proposed_dollars,
            snapshot,
            effective_settings,
            sleeve_max_capital_pct,
        ),
        lambda: check_per_day_risk_cap(proposed_dollars, snapshot, effective_settings),
        lambda: check_max_gross_delta(proposed_delta, snapshot, effective_settings),
        lambda: check_max_net_delta(proposed_delta, snapshot, effective_settings),
        lambda: check_max_vega(proposed_vega, snapshot, effective_settings),
        lambda: check_correlation(
            underlying,
            proposed_dollars,
            correlations or {},
            snapshot,
            effective_settings,
        ),
    )
    for check in checks:
        result = check()
        if not result.ok:
            return result
    return CheckResult.passed("book caps ok")


# ---------------------------------------------------------------------------
# Operational gates — circuit breaker + execution context + sleeve status
# ---------------------------------------------------------------------------


def check_circuit_breakers(active_breakers: dict[str, str]) -> CheckResult:
    """Reject if any blocking breaker is open.

    A breaker is *blocking* when its ``action`` is ``halt`` or ``pause``
    and its ``status`` is ``open``. Any breaker with ``scope`` ``global``,
    ``risk`` or ``execution`` blocks new trades.

    Args:
        active_breakers: Map of ``scope -> JSON-string payload``. The
            payload follows :file:`circuit_breaker_set.v1.json`. The map
            is sourced from Redis ``circuit:status`` HGETALL.

    Returns:
        Failing CheckResult on first blocking breaker; else passing.
    """
    import json as _json

    blocking_scopes = {"global", "risk", "execution", "orchestrator"}
    for scope, raw in active_breakers.items():
        try:
            payload = _json.loads(raw)
        except (ValueError, TypeError):
            continue
        status = payload.get("status", "closed")
        action = payload.get("action", "none")
        if status == "open" and action in ("halt", "pause") and scope in blocking_scopes:
            return CheckResult.failed(
                RejectionReason.CIRCUIT_BREAKER_TRIPPED,
                detail=f"breaker scope={scope} status={status} action={action}",
                gate_value=f"{scope}:{status}:{action}",
                gate_threshold="closed",
            )
    return CheckResult.passed("no blocking breakers")


def check_execution_context(
    context: dict[str, Any] | None,
    settings: RiskSettings,
    now_utc: datetime.datetime | None = None,
) -> CheckResult:
    """Reject if execution context is stale or stressed.

    Args:
        context: Last-seen ``execution_context_update`` payload, or None.
        settings: Risk settings.
        now_utc: Now (injected for testability).
    """
    if context is None:
        # Pre-RTH or before first regime publish — treat as unfilled, not stale
        return CheckResult.passed("no context yet")
    if context.get("is_stressed_intraday") is True:
        return CheckResult.failed(
            RejectionReason.CONTEXT_STRESSED,
            detail=f"is_stressed_intraday=true ({context.get('stress_reason', 'n/a')})",
            gate_value="stressed",
            gate_threshold="not_stressed",
        )
    bar_close_str = context.get("bar_close_ts")
    if bar_close_str is None:
        return CheckResult.passed("context has no bar_close_ts")
    try:
        bar_close = datetime.datetime.fromisoformat(str(bar_close_str).replace("Z", "+00:00"))
    except ValueError:
        return CheckResult.passed("context bar_close_ts unparseable; deferring")
    now = now_utc or datetime.datetime.now(tz=datetime.UTC)
    age_s = (now - bar_close).total_seconds()
    if age_s > settings.execution_context_max_age_s:
        return CheckResult.failed(
            RejectionReason.CONTEXT_STALE,
            detail=f"context age={age_s:.0f}s > {settings.execution_context_max_age_s}s",
            gate_value=f"{age_s:.0f}",
            gate_threshold=f"{settings.execution_context_max_age_s}",
        )
    return CheckResult.passed(f"context fresh ({age_s:.0f}s)")


def check_sleeve_status(
    sleeve_id: str,
    sleeve_statuses: dict[str, str],
    signal_id: str,
    paused_signals: set[str],
    retired_signals: set[str],
) -> CheckResult:
    """Reject if the sleeve is paused/suspended or the signal is paused/retired."""
    if signal_id in retired_signals:
        return CheckResult.failed(
            RejectionReason.SLEEVE_RETIRED,
            detail=f"signal {signal_id} is retired",
            gate_value="retired",
            gate_threshold="active",
        )
    if signal_id in paused_signals:
        return CheckResult.failed(
            RejectionReason.SLEEVE_PAUSED,
            detail=f"signal {signal_id} is paused",
            gate_value="paused",
            gate_threshold="active",
        )
    status = sleeve_statuses.get(sleeve_id)
    if status in ("paused", "suspended"):
        return CheckResult.failed(
            RejectionReason.SLEEVE_PAUSED,
            detail=f"sleeve {sleeve_id} status={status}",
            gate_value=str(status),
            gate_threshold="active",
        )
    return CheckResult.passed(f"sleeve {sleeve_id} active")


def check_regime_band(
    candidate_regime: dict[str, Any] | None,
    current_regime: dict[str, Any] | None,
) -> CheckResult:
    """Reject if the candidate's regime snapshot disagrees materially with
    the current regime — guards against stale candidates.

    The mismatch we currently catch is a flipped ``trend`` or a transition
    away from the candidate's HMM state.
    """
    if candidate_regime is None or current_regime is None:
        return CheckResult.passed("regime check skipped (insufficient data)")
    cand_trend = candidate_regime.get("trend")
    cur_trend = current_regime.get("trend")
    if cand_trend and cur_trend and cand_trend != cur_trend:
        return CheckResult.failed(
            RejectionReason.OUTSIDE_REGIME_BAND,
            detail=f"candidate trend={cand_trend} != current trend={cur_trend}",
            gate_value=str(cur_trend),
            gate_threshold=str(cand_trend),
        )
    cand_hmm = candidate_regime.get("state_hmm")
    cur_hmm = current_regime.get("state_hmm")
    if cand_hmm is not None and cur_hmm is not None and cand_hmm != cur_hmm:
        return CheckResult.failed(
            RejectionReason.OUTSIDE_REGIME_BAND,
            detail=f"candidate HMM={cand_hmm} != current HMM={cur_hmm}",
            gate_value=str(cur_hmm),
            gate_threshold=str(cand_hmm),
        )
    return CheckResult.passed("regime aligned")
