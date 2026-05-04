"""HTTP ``/evaluate`` endpoint — synchronous, side-effect-free dry-run.

The Risk Agent is normally event-driven: it consumes
``candidate_signal_batch`` from Redis pub/sub, runs the gauntlet, and
emits ``trade_approval``/``trade_rejection`` durably. That works for the
quant pipeline, but the cockpit's *discretionary trade ticket* needs a
synchronous "would this candidate pass?" call so the operator gets
immediate feedback before placing the order.

This module exposes that path:

- :func:`evaluate_candidate` — pure, no side effects. Runs the same six
  pre-trade EV gates (§1.3 / §18.7), book-level caps (§2.5 / §18.8),
  and Quarter-Kelly tier sizing (Lock 12) the agent would run, then
  returns a structured ``EvaluationResult`` dictionary.
- :func:`build_app` — FastAPI app factory exposing ``POST /evaluate``
  plus a minimal ``GET /health``. Run with
  ``uv run python -m risk.http_server`` (port ``8085`` by default).

DoD reference: Master Plan v2 §6 / Job 7 — "Risk Agent /evaluate HTTP
endpoint — Scanner-optionsr trade ticket can call it; returns gate-by-gate
status."

Design properties:

1. **No state mutation.** The endpoint never writes to Postgres, never
   publishes to Redis, never reserves buying power. The portfolio
   snapshot is read from the request body and the result is computed
   in-process.
2. **Same predicates as the live agent.** Imports
   :func:`risk.pre_trade_checks.run_six_gates` and
   :func:`risk.pre_trade_checks.run_book_caps` directly so the dry-run
   can never drift from the production decision.
3. **Decimal-string-friendly.** Accepts the same lax candidate dict the
   ``candidate_signal_batch`` consumer accepts (numbers may arrive as
   decimal strings per the wire schema) and emits stringified
   thresholds for human display.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from risk.kelly_sizing import (
    RegimeSnapshot,
    SizingDecision,
    SleeveAllocation,
    compute_size,
)
from risk.policies import RejectionReason, RiskSettings
from risk.portfolio_state import PortfolioSnapshot
from risk.pre_trade_checks import (
    CheckResult,
    gate_1_ema_stack,
    gate_2_ensemble_score,
    gate_3_tenor,
    gate_4_ev,
    gate_5_p_win_haircut,
    gate_6_spread,
    run_book_caps,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Public API — pure functions
# ---------------------------------------------------------------------------


_SIX_GATE_IDS: tuple[str, ...] = (
    "gate_1_ema_stack",
    "gate_2_ensemble_score",
    "gate_3_tenor",
    "gate_4_ev",
    "gate_5_p_win_haircut",
    "gate_6_spread",
)


def _gate_dict(gate_id: str, result: CheckResult) -> dict[str, Any]:
    """Render one ``CheckResult`` as the wire-friendly gate dict.

    ``passed=False`` results carry a ``reason`` (machine code) and
    ``detail`` (human text); passing results carry only ``detail``.
    """
    out: dict[str, Any] = {
        "gate_id": gate_id,
        "passed": bool(result.ok),
        "value": result.gate_value,
        "threshold": result.gate_threshold,
        "detail": result.detail,
    }
    if not result.ok and result.reason is not None:
        out["reason"] = result.reason.value
    return out


def _coerce_portfolio_snapshot(
    payload: dict[str, Any], settings: RiskSettings
) -> PortfolioSnapshot:
    """Build a :class:`PortfolioSnapshot` from a request payload.

    The cockpit may send a partial snapshot (e.g. just ``aum`` and
    ``bp_remaining_dollars``); missing fields default to safe values
    that do not artificially gate the candidate. This mirrors the
    bootstrap path the live agent takes before its first
    ``allocation_update``.
    """
    aum = float(payload.get("aum", settings.starting_aum) or settings.starting_aum)
    bp_used = float(payload.get("bp_used_dollars", 0.0) or 0.0)
    bp_remaining = float(payload.get("bp_remaining_dollars", aum) or aum)
    per_underlying_raw = payload.get("per_underlying_dollars") or {}
    per_sleeve_raw = payload.get("per_sleeve_dollars") or {}
    per_underlying = {str(k).upper(): float(v or 0.0) for k, v in per_underlying_raw.items()}
    per_sleeve = {str(k): float(v or 0.0) for k, v in per_sleeve_raw.items()}
    return PortfolioSnapshot(
        aum=aum,
        bp_used_dollars=bp_used,
        bp_remaining_dollars=bp_remaining,
        gross_delta=float(payload.get("gross_delta", 0.0) or 0.0),
        net_delta=float(payload.get("net_delta", 0.0) or 0.0),
        gross_vega=float(payload.get("gross_vega", 0.0) or 0.0),
        per_underlying_dollars=per_underlying,
        per_sleeve_dollars=per_sleeve,
        per_day_risk_dollars=float(payload.get("per_day_risk_dollars", 0.0) or 0.0),
        open_positions_count=int(payload.get("open_positions_count", 0) or 0),
    )


def _coerce_sleeve_alloc(payload: dict[str, Any], default_sleeve_id: str) -> SleeveAllocation:
    """Build a :class:`SleeveAllocation` from the request payload.

    If the cockpit doesn't supply an allocation (typical for a one-shot
    discretionary ticket) we synthesize a *validated*-tier allocation
    with the per-sleeve cap from settings — this is the most permissive
    sane default while still honouring the §2.5 ladder ceiling.
    """
    raw = payload.get("sleeve_allocation") or {}
    sleeve_id = str(raw.get("sleeve_id", default_sleeve_id))
    tier = str(raw.get("kelly_tier", "validated"))
    fraction = float(raw.get("kelly_fraction", 0.25) or 0.25)
    max_pct = float(raw.get("max_capital_pct", 0.25) or 0.25)
    status = str(raw.get("status", "active"))
    return SleeveAllocation(
        sleeve_id=sleeve_id,
        kelly_tier=tier,
        kelly_fraction=fraction,
        max_capital_pct=max_pct,
        status=status,
    )


def _coerce_regime(payload: dict[str, Any]) -> RegimeSnapshot:
    """Build a :class:`RegimeSnapshot` from the request payload.

    Falls back to a neutral regime (scalar 1.0, no death-cross, no VIX
    elevation) when the cockpit doesn't supply one.
    """
    raw = payload.get("regime") or {}
    try:
        scalar = float(raw.get("sizing_scalar", 1.0) or 1.0)
    except (TypeError, ValueError):
        scalar = 1.0
    return RegimeSnapshot(
        sizing_scalar=scalar,
        death_cross=bool(raw.get("death_cross", False)),
        vix_elevated=bool(raw.get("vix_elevated", False)),
        is_stressed_intraday=bool(raw.get("is_stressed_intraday", False)),
    )


def _book_remaining(snapshot: PortfolioSnapshot, settings: RiskSettings) -> dict[str, float]:
    """Compute remaining headroom under each book-level cap (informational)."""
    name_cap = snapshot.aum * settings.per_name_cap_pct
    sleeve_cap = snapshot.aum * settings.per_sleeve_cap_pct
    day_cap = snapshot.aum * settings.per_day_risk_cap_pct
    vega_cap = snapshot.aum * settings.max_vega_per_aum
    # We don't know which underlying / sleeve the candidate is for at this
    # point so report the *largest* remaining headroom across slots.
    name_used_max = max(snapshot.per_underlying_dollars.values(), default=0.0)
    sleeve_used_max = max(snapshot.per_sleeve_dollars.values(), default=0.0)
    return {
        "per_name_remaining": max(0.0, name_cap - name_used_max),
        "per_sleeve_remaining": max(0.0, sleeve_cap - sleeve_used_max),
        "per_day_remaining": max(0.0, day_cap - snapshot.per_day_risk_dollars),
        "vega_remaining": max(0.0, vega_cap - snapshot.gross_vega),
    }


def _sizing_dict(sizing: SizingDecision, tier: str) -> dict[str, Any]:
    """Render a :class:`SizingDecision` as a wire-friendly dict."""
    return {
        "tier": tier,
        "contracts": int(sizing.contracts),
        "kelly_fraction": float(sizing.kelly_fraction_used),
        "sizing_scalar_applied": float(sizing.sizing_scalar_applied),
        "notional_dollars": float(sizing.notional_dollars),
        "capped_by": sizing.capped_by or None,
        "rationale": list(sizing.rationale),
    }


def evaluate_candidate(
    *,
    candidate: dict[str, Any],
    portfolio_snapshot: dict[str, Any] | None = None,
    settings: RiskSettings | None = None,
) -> dict[str, Any]:
    """Run the six gates + sizing + book caps against ``candidate``.

    Args:
        candidate: A dict matching ``candidate_signal_batch`` items.
        portfolio_snapshot: Optional dict carrying current book state.
            Missing fields default to the bootstrap state (full BP, no
            existing positions). Keys recognised:
            ``aum``, ``bp_used_dollars``, ``bp_remaining_dollars``,
            ``gross_delta``, ``net_delta``, ``gross_vega``,
            ``per_underlying_dollars``, ``per_sleeve_dollars``,
            ``per_day_risk_dollars``, ``sleeve_allocation``, ``regime``.
        settings: Optional :class:`RiskSettings` override (defaults to
            env-loaded defaults).

    Returns:
        Dict with keys ``overall`` (``"approve"`` / ``"reject"``),
        ``gates`` (list of six gate dicts in canonical order),
        ``sizing`` (tier, contracts, kelly, capped_by, rationale),
        ``book_caps`` (remaining headroom per cap), and
        ``no_trade_record`` (None on approval, else a dict mirroring
        the no-trade ledger row that *would* be persisted).
    """
    snapshot_payload = portfolio_snapshot or {}
    settings = settings or RiskSettings()
    snap = _coerce_portfolio_snapshot(snapshot_payload, settings)
    sleeve_alloc = _coerce_sleeve_alloc(
        snapshot_payload, default_sleeve_id=str(candidate.get("sleeve_id", "A"))
    )
    regime = _coerce_regime(snapshot_payload)
    book_remaining = _book_remaining(snap, settings)

    # Run the six EV gates in canonical order. We always evaluate every
    # gate (rather than short-circuiting on the first failure) because
    # the cockpit wants to show the operator *all* failures, not just
    # the first one.
    six_results: list[CheckResult] = [
        gate_1_ema_stack(candidate),
        gate_2_ensemble_score(candidate, settings),
        gate_3_tenor(candidate),
        gate_4_ev(candidate, settings),
        gate_5_p_win_haircut(candidate, settings),
        gate_6_spread(candidate, settings),
    ]
    gates_payload = [_gate_dict(gid, r) for gid, r in zip(_SIX_GATE_IDS, six_results, strict=True)]
    six_gates_failed = next((r for r in six_results if not r.ok), None)

    # Sizing — done even if a gate failed, so the cockpit can show what
    # the contract count *would* have been. We don't propose a trade
    # when EV is non-positive (compute_size returns 0 contracts).
    try:
        ev = float(candidate.get("expected_ev_per_dollar", "0") or 0)
    except (TypeError, ValueError):
        ev = 0.0
    try:
        p_win = float(candidate.get("p_win_base", "0") or 0)
    except (TypeError, ValueError):
        p_win = 0.0
    try:
        debit = float(candidate.get("debit_per_contract", 1.0) or 1.0)
    except (TypeError, ValueError):
        debit = 1.0
    try:
        multiplier = float(candidate.get("contract_multiplier", 100.0) or 100.0)
    except (TypeError, ValueError):
        multiplier = 100.0

    sleeve_used = snap.per_sleeve_dollars.get(sleeve_alloc.sleeve_id, 0.0)
    underlying = str(candidate.get("underlying", "")).upper()
    name_used = snap.per_underlying_dollars.get(underlying, 0.0)

    sizing = compute_size(
        candidate_ev=ev,
        candidate_p_win=p_win,
        debit_per_contract=debit,
        contract_multiplier=multiplier,
        sleeve_alloc=sleeve_alloc,
        regime=regime,
        aum=snap.aum,
        sleeve_used_dollars=sleeve_used,
        name_used_dollars=name_used,
        bp_remaining_dollars=snap.bp_remaining_dollars,
        settings=settings,
    )

    # Book caps — only meaningful when sizing produced > 0 contracts.
    book_failed: CheckResult | None = None
    if sizing.contracts > 0 and six_gates_failed is None:
        proposed_dollars = sizing.notional_dollars
        proposed_delta = float(candidate.get("delta_per_contract", 0.0) or 0.0) * sizing.contracts
        proposed_vega = float(candidate.get("vega_per_contract", 0.0) or 0.0) * sizing.contracts
        book_result = run_book_caps(
            underlying=underlying or "UNKNOWN",
            sleeve_id=sleeve_alloc.sleeve_id,
            proposed_dollars=proposed_dollars,
            proposed_delta=proposed_delta,
            proposed_vega=proposed_vega,
            snapshot=snap,
            settings=settings,
            sleeve_max_capital_pct=sleeve_alloc.max_capital_pct,
        )
        if not book_result.ok:
            book_failed = book_result

    # Decide overall ----------------------------------------------------
    overall = "approve"
    no_trade_record: dict[str, Any] | None = None
    rejection_reason: RejectionReason | None = None
    rejection_detail = ""
    if six_gates_failed is not None:
        overall = "reject"
        rejection_reason = six_gates_failed.reason
        rejection_detail = six_gates_failed.detail
    elif sizing.contracts <= 0:
        overall = "reject"
        rejection_reason = RejectionReason.SIZING_ZERO_CONTRACTS
        rejection_detail = (
            f"sized to 0 contracts (capped_by={sizing.capped_by or 'n/a'}); "
            f"rationale={sizing.rationale}"
        )
    elif book_failed is not None:
        overall = "reject"
        rejection_reason = book_failed.reason
        rejection_detail = book_failed.detail

    if overall == "reject" and rejection_reason is not None:
        no_trade_record = {
            "signal_id": str(candidate.get("signal_id", "")),
            "sleeve_id": str(candidate.get("sleeve_id", "")),
            "underlying": str(candidate.get("underlying", "")),
            "gate_failed": rejection_reason.to_schema_value(),
            "internal_reason": rejection_reason.value,
            "rejection_reason": rejection_detail,
        }

    return {
        "overall": overall,
        "gates": gates_payload,
        "sizing": _sizing_dict(sizing, sleeve_alloc.kelly_tier),
        "book_caps": book_remaining,
        "no_trade_record": no_trade_record,
    }


# ---------------------------------------------------------------------------
# FastAPI surface
# ---------------------------------------------------------------------------


class EvaluateRequest(BaseModel):
    """Request body for ``POST /evaluate``."""

    candidate: dict[str, Any] = Field(..., description="Candidate signal dict (loose schema).")
    portfolio_snapshot: dict[str, Any] | None = Field(
        default=None,
        description="Optional book snapshot. Missing fields default to bootstrap state.",
    )


def build_app(settings: RiskSettings | None = None) -> FastAPI:
    """Construct a minimal FastAPI app with ``/evaluate`` and ``/health``.

    This app is *separate* from the long-running RiskAgent FastAPI app
    (which carries the Prometheus metrics and lifespan-managed event
    loop). The evaluate sidecar can run on its own port and is safe to
    invoke from the cockpit without touching agent state.

    Args:
        settings: Optional :class:`RiskSettings` injected for tests.

    Returns:
        Configured :class:`fastapi.FastAPI`.
    """
    app = FastAPI(title="OptionsR Risk Agent — /evaluate sidecar", version="1.0.0")
    resolved_settings = settings or RiskSettings()

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Liveness probe."""
        return {"status": "ok", "endpoint": "evaluate"}

    @app.post("/evaluate")
    async def evaluate(req: EvaluateRequest) -> dict[str, Any]:
        """Run the six gates + sizing + book caps and return the verdict."""
        return evaluate_candidate(
            candidate=req.candidate,
            portfolio_snapshot=req.portfolio_snapshot,
            settings=resolved_settings,
        )

    return app


# ---------------------------------------------------------------------------
# Module entry point
# ---------------------------------------------------------------------------


# Module-level app instance for `uvicorn risk.http_server:app` deployments.
app = build_app()


def main() -> None:  # pragma: no cover - thin uvicorn launcher
    """Run the evaluate sidecar with uvicorn on port 8085.

    Usage::

        uv run python -m risk.http_server
    """
    import uvicorn

    uvicorn.run(
        "risk.http_server:app",
        host="0.0.0.0",
        port=8085,
        log_config=None,
    )


if __name__ == "__main__":  # pragma: no cover - module entry point
    main()
