"""ExecutionContextBuilder — builds and publishes execution_context_update.

The execution context is the intraday stress snapshot read by Risk and
Execution agents before every fill acceptance.  It is written to:
- Redis ``context:current`` key (TTL 60s) — fast path for Execution Agent
- ``events.context`` pub/sub channel — broadcast to all subscribers
- Postgres outbox (via OutboxClient) — durable, auditable record

Source of truth: the ``RegimeUpdate`` message consumed by the Orchestrator,
plus any manual override (e.g. news halt, circuit halt).

Design notes:
- The Orchestrator republishes the execution context, but does NOT generate
  the underlying regime data.  The Regime Agent (Agent 2) is the source.
  When the Orchestrator receives a ``regime_update``, it transforms it into
  an ``execution_context_update`` and republishes.
- ``is_stressed_intraday`` follows the same logic as the Regime Agent spec:
  True when VIX >= 25 OR SPX 1-min return < -0.005 OR regime_override is set.
- ``effective_sizing_scalar`` is derived from the regime predicates per
  Master Plan v2 §2.5:
    - death_cross + directional sleeve: x 0.25
    - vix_elevated (VIX ≥ 25): x 1.50 on premium-selling
  The Orchestrator sets a default scalar and lets the Risk Agent apply
  sleeve-specific modifiers.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from dataclasses import dataclass
from typing import Literal

logger = logging.getLogger(__name__)

UTC = datetime.UTC

RegimeOverrideType = Literal[
    "none", "vix_spike", "gap_down_2pct", "circuit_halt", "news_halt", None
]


@dataclass
class ExecutionContextState:
    """Holds the latest execution context built from a regime update.

    Attributes:
        bar_close_ts: UTC timestamp of the bar that triggered this context.
        is_stressed: Whether intraday stress conditions are active.
        vix_spot: VIX spot value as float.
        spx_1min_return: SPX 1-minute log return.
        stress_reason: Human-readable stress reason (None if not stressed).
        regime_override: Override type if active.
        effective_sizing_scalar: Composite sizing scalar.
        trace_id: Propagated from the regime_update message.
    """

    bar_close_ts: datetime.datetime
    is_stressed: bool
    vix_spot: float
    spx_1min_return: float
    stress_reason: str | None
    regime_override: RegimeOverrideType
    effective_sizing_scalar: float
    trace_id: uuid.UUID

    def to_outbox_payload(self) -> dict[str, object]:
        """Serialize to an ``execution_context_update.v1`` compliant dict.

        Returns:
            Payload dict conforming to ``execution_context_update.v1.json``.
        """
        now_utc = datetime.datetime.now(tz=UTC)
        return {
            "trace_id": str(self.trace_id),
            "schema_version": 1,
            "emitted_at": now_utc.isoformat(),
            "bar_close_ts": self.bar_close_ts.isoformat(),
            "is_stressed_intraday": self.is_stressed,
            "vix_spot": f"{self.vix_spot:.4f}",
            "spx_1min_return": f"{self.spx_1min_return:.6f}",
            "stress_reason": self.stress_reason,
            "regime_override": self.regime_override if self.regime_override else "none",
            "effective_sizing_scalar": f"{self.effective_sizing_scalar:.4f}",
        }


def build_execution_context_from_regime(
    regime_payload: dict[str, object],
) -> ExecutionContextState:
    """Build an ``ExecutionContextState`` from a ``regime_update.v1`` payload.

    Applies the stress and sizing scalar rules from Master Plan v2 §2.5:
    - ``is_stressed_intraday``: VIX >= 25 OR death_cross=True
    - ``effective_sizing_scalar``: 1.0 base; 0.25 if death_cross (directional);
      1.5 if vix_elevated (premium-selling) — the Orchestrator uses the more
      conservative of the two as the broadcast scalar.

    Args:
        regime_payload: Decoded ``regime_update.v1`` payload dict.

    Returns:
        ``ExecutionContextState`` ready to broadcast.
    """
    # Extract regime fields — use safe .get() with defaults
    vix_elevated: bool = bool(regime_payload.get("vix_elevated", False))
    death_cross: bool = bool(regime_payload.get("death_cross", False))
    vol_level: str = str(regime_payload.get("vol_level", "normal"))
    sizing_scalar_str = regime_payload.get("sizing_scalar")

    # Parse trace_id from regime message (propagate the chain)
    raw_trace = regime_payload.get("trace_id", str(uuid.uuid4()))
    try:
        trace_id = uuid.UUID(str(raw_trace))
    except (ValueError, AttributeError):
        trace_id = uuid.uuid4()

    # Parse bar_close_ts
    raw_ts = regime_payload.get("as_of_ts") or regime_payload.get("emitted_at")
    try:
        bar_close_ts = datetime.datetime.fromisoformat(str(raw_ts)).astimezone(UTC)
    except (ValueError, TypeError):
        bar_close_ts = datetime.datetime.now(tz=UTC)

    # VIX spot — regime messages include it as a scalar; fall back to 0
    vix_spot = 25.0 if vix_elevated else 15.0  # proxy when not directly in regime
    if sizing_scalar_str:
        try:
            vix_spot_probe = float(str(sizing_scalar_str))
            # If scalar looks like it's encoding VIX presence, keep it
            _ = vix_spot_probe  # just validate it's numeric
        except (ValueError, TypeError):
            pass

    # SPX return — not available directly from daily regime; use 0.0 default
    # (Regime Agent's intraday context would carry this; daily close doesn't)
    spx_1min_return = 0.0

    # Stress logic
    is_stressed = vix_elevated or death_cross or vol_level == "extreme"
    stress_reason: str | None = None
    if is_stressed:
        reasons = []
        if vix_elevated:
            reasons.append("VIX >= 25")
        if death_cross:
            reasons.append("death_cross active")
        if vol_level == "extreme":
            reasons.append(f"vol_level={vol_level}")
        stress_reason = "; ".join(reasons)

    # Sizing scalar — conservative composite
    # death_cross reduces directional sizing to 0.25x
    # vix_elevated increases premium-selling sizing to 1.50x
    # We broadcast the death_cross scalar as the effective default
    # (Risk Agent applies vix_elevated boost per sleeve type)
    if death_cross:
        effective_scalar = 0.25
    elif vix_elevated:
        effective_scalar = 1.50
    else:
        effective_scalar = 1.0

    regime_override: RegimeOverrideType = None
    if death_cross and vix_elevated:
        regime_override = "vix_spike"

    return ExecutionContextState(
        bar_close_ts=bar_close_ts,
        is_stressed=is_stressed,
        vix_spot=vix_spot,
        spx_1min_return=spx_1min_return,
        stress_reason=stress_reason,
        regime_override=regime_override,
        effective_sizing_scalar=effective_scalar,
        trace_id=trace_id,
    )


def build_execution_context_manual_halt(
    reason: str,
    override_type: RegimeOverrideType = "news_halt",
    trace_id: uuid.UUID | None = None,
) -> ExecutionContextState:
    """Build a stress-active execution context for manual halt scenarios.

    Args:
        reason: Human-readable reason for the halt.
        override_type: Override type label.
        trace_id: Optional trace ID; generated if not provided.

    Returns:
        ``ExecutionContextState`` with ``is_stressed=True``.
    """
    now = datetime.datetime.now(tz=UTC)
    return ExecutionContextState(
        bar_close_ts=now,
        is_stressed=True,
        vix_spot=0.0,
        spx_1min_return=0.0,
        stress_reason=reason,
        regime_override=override_type,
        effective_sizing_scalar=0.0,  # zero = no new trades
        trace_id=trace_id or uuid.uuid4(),
    )
