"""Pydantic models for Hypothesis Agent candidate signals.

These models mirror the v2 fields in
``candidate_signal_batch.v1.json`` (Wave-3 F-F-03) and add a few internal
fields used by the Hypothesis Agent's persistence layer (notably
``trade_id`` which is *not* on the wire — Risk derives its own
``trade_id`` from the candidate at gate-pass time, but the Hypothesis
agent needs a stable replay-safe primary key for its own ledger).

Numeric fields that are *transmitted* as decimal strings on the wire
(``expected_ev_per_dollar``, ``p_win_base``, etc.) are kept as ``str``
in the wire model. The :func:`Candidate.to_wire` method renders the
schema-clean payload Risk expects.
"""

from __future__ import annotations

import datetime
import uuid
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ---------------------------------------------------------------------------
# Strategy types — must stay in lock-step with the candidate_signal_batch
# v2 JSON-Schema enum.
# ---------------------------------------------------------------------------

StrategyType = Literal[
    "debit_spread",
    "credit_spread",
    "iron_condor",
    "iron_butterfly",
    "naked_put",
    "covered_call",
    "calendar_spread",
    "diagonal_spread",
    "long_call",
    "long_put",
    "straddle",
    "strangle",
]

# Decimal-string patterns matching the schema. Validation is enforced
# both here and at outbox.publish time via the SchemaLoader.
_SIGNED_DECIMAL_RE = r"^-?[0-9]+\.[0-9]{2,4}$"
_UNSIGNED_DECIMAL_RE = r"^[0-9]+\.[0-9]{2,4}$"
_PROBABILITY_RE = r"^0\.[0-9]{2,4}$"


def fmt_decimal(value: Decimal | float | str, places: int = 4) -> str:
    """Render *value* as a decimal string with exactly *places* fractional digits."""
    if isinstance(value, str):
        value = Decimal(value)
    elif isinstance(value, float):
        value = Decimal(str(value))
    quantum = Decimal(10) ** -places
    return str(value.quantize(quantum))


class LegHint(BaseModel):
    """One leg of a multi-leg combo, hint-only.

    Risk will refine strikes / contracts with live quotes; this is the
    sleeve scanner's best guess so Risk has a starting point.
    """

    model_config = ConfigDict(extra="forbid")

    right: Literal["C", "P"]
    action: Literal["buy", "sell"]
    strike_hint: str
    ratio: int = 1


class Candidate(BaseModel):
    """One candidate signal proposed by a sleeve scanner.

    The model carries every v1 *and* v2 field the schema accepts. Wire
    payloads emitted by :meth:`to_wire` always render v2-style — Risk
    knows how to read v2 (Wave-3) and falls back gracefully on missing
    optional fields.
    """

    model_config = ConfigDict(extra="forbid")

    # --- Internal identity (NOT on the wire) -------------------------------
    trade_id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        description=(
            "Hypothesis-side unique id for this candidate. Persisted to "
            "candidate_signals.trade_id with UNIQUE+ON CONFLICT DO NOTHING. "
            "Stripped from the wire payload."
        ),
    )

    # --- v1 required fields ------------------------------------------------
    signal_id: str
    sleeve_id: str
    underlying: str
    strategy_type: StrategyType
    expected_ev_per_dollar: str = Field(pattern=_SIGNED_DECIMAL_RE)
    p_win_base: str = Field(pattern=_PROBABILITY_RE)
    ensemble_score: str = Field(pattern=_UNSIGNED_DECIMAL_RE)
    rank: int = Field(ge=1)

    # --- v1 optional ------------------------------------------------------
    expiry_date: datetime.date | None = None
    target_dte: int | None = Field(default=None, ge=0)
    p_win_haircut: str | None = Field(default=None, pattern=_PROBABILITY_RE)
    ema_stack_aligned: bool | None = None
    tenor_matched: bool | None = None
    signal_legs_hint: list[LegHint] | None = None
    uw_filters_passed: bool | None = None
    lookback_scores: dict[str, str] | None = None

    # --- v2 fields (Wave-3 F-F-03) ----------------------------------------
    delta_per_contract: str | None = Field(default=None, pattern=_SIGNED_DECIMAL_RE)
    vega_per_contract: str | None = Field(default=None, pattern=_SIGNED_DECIMAL_RE)
    bid_ask_spread_pct: str | None = Field(default=None, pattern=_UNSIGNED_DECIMAL_RE)
    debit_per_contract: str | None = Field(default=None, pattern=_SIGNED_DECIMAL_RE)
    contract_multiplier: int | None = Field(default=None, ge=1)

    # --- Internal-only metadata used by Risk via downstream sizing helpers ---
    # These are NOT in the v2 wire schema (additionalProperties=false) but
    # are persisted in candidate_signals.candidate_payload for audit and
    # exposed to Risk via separate channels (trade_approval expected_mid
    # etc.). They're also accepted by Pydantic for in-process plumbing.
    kelly_fraction: str | None = Field(default=None, pattern=_UNSIGNED_DECIMAL_RE)
    expected_mid: str | None = Field(default=None, pattern=_SIGNED_DECIMAL_RE)
    n_live_trades: int | None = Field(default=None, ge=0)

    @field_validator("signal_id", "sleeve_id", "underlying")
    @classmethod
    def _non_empty_string(cls, v: str) -> str:
        if not v:
            raise ValueError("must be a non-empty string")
        return v

    # ------------------------------------------------------------------
    # Wire serialization
    # ------------------------------------------------------------------

    def to_wire(self) -> dict[str, Any]:
        """Render the schema-clean v2 candidate payload (no internal fields).

        Returns a dict containing only fields permitted by the
        ``candidate_signal_batch.v1.json`` schema (v2). Internal fields
        (``trade_id``, ``kelly_fraction``, ``expected_mid``,
        ``n_live_trades``) are stripped — they live in
        ``candidate_signals.candidate_payload`` Postgres column for audit
        and are surfaced to Risk on the separate ``trade_approval`` path
        when the time comes.
        """
        wire: dict[str, Any] = {
            "signal_id": self.signal_id,
            "sleeve_id": self.sleeve_id,
            "underlying": self.underlying,
            "strategy_type": self.strategy_type,
            "expected_ev_per_dollar": self.expected_ev_per_dollar,
            "p_win_base": self.p_win_base,
            "ensemble_score": self.ensemble_score,
            "rank": self.rank,
        }
        if self.expiry_date is not None:
            wire["expiry_date"] = self.expiry_date.isoformat()
        if self.target_dte is not None:
            wire["target_dte"] = self.target_dte
        if self.p_win_haircut is not None:
            wire["p_win_haircut"] = self.p_win_haircut
        if self.ema_stack_aligned is not None:
            wire["ema_stack_aligned"] = self.ema_stack_aligned
        if self.tenor_matched is not None:
            wire["tenor_matched"] = self.tenor_matched
        if self.signal_legs_hint is not None:
            wire["signal_legs_hint"] = [
                leg.model_dump(exclude_none=True) for leg in self.signal_legs_hint
            ]
        if self.uw_filters_passed is not None:
            wire["uw_filters_passed"] = self.uw_filters_passed
        if self.lookback_scores is not None:
            wire["lookback_scores"] = dict(self.lookback_scores)
        if self.delta_per_contract is not None:
            wire["delta_per_contract"] = self.delta_per_contract
        if self.vega_per_contract is not None:
            wire["vega_per_contract"] = self.vega_per_contract
        if self.bid_ask_spread_pct is not None:
            wire["bid_ask_spread_pct"] = self.bid_ask_spread_pct
        if self.debit_per_contract is not None:
            wire["debit_per_contract"] = self.debit_per_contract
        if self.contract_multiplier is not None:
            wire["contract_multiplier"] = self.contract_multiplier
        return wire


class RegimeSnapshot(BaseModel):
    """Per-batch regime snapshot — mirrors the schema's regime_snapshot block."""

    model_config = ConfigDict(extra="forbid")

    vol_level: str
    term_structure: str
    trajectory: str
    trend: str
    state_hmm: int = Field(ge=0)
    confidence: float = Field(ge=0.0, le=1.0)
    death_cross: bool | None = None
    vix_elevated: bool | None = None

    def to_wire(self) -> dict[str, Any]:
        out = {
            "vol_level": self.vol_level,
            "term_structure": self.term_structure,
            "trajectory": self.trajectory,
            "trend": self.trend,
            "state_hmm": int(self.state_hmm),
            "confidence": float(self.confidence),
        }
        if self.death_cross is not None:
            out["death_cross"] = bool(self.death_cross)
        if self.vix_elevated is not None:
            out["vix_elevated"] = bool(self.vix_elevated)
        return out


class CandidateBatch(BaseModel):
    """A full ``candidate_signal_batch`` v2 envelope.

    Built by :class:`hypothesis.agent.HypothesisAgent.compose_batch` from
    a list of :class:`Candidate` plus the active regime snapshot.
    """

    model_config = ConfigDict(extra="forbid")

    trace_id: uuid.UUID
    schema_version: Literal[2] = 2
    emitted_at: datetime.datetime
    scan_date: datetime.date
    scan_run_id: uuid.UUID
    regime_snapshot: RegimeSnapshot
    candidates: list[Candidate]
    total_candidates: int | None = None

    def to_wire(self) -> dict[str, Any]:
        emitted_at = self.emitted_at
        if emitted_at.tzinfo is None:
            emitted_at = emitted_at.replace(tzinfo=datetime.UTC)
        wire: dict[str, Any] = {
            "trace_id": str(self.trace_id),
            "schema_version": int(self.schema_version),
            "emitted_at": emitted_at.isoformat(),
            "scan_date": self.scan_date.isoformat(),
            "scan_run_id": str(self.scan_run_id),
            "regime_snapshot": self.regime_snapshot.to_wire(),
            "candidates": [c.to_wire() for c in self.candidates],
        }
        if self.total_candidates is not None:
            wire["total_candidates"] = int(self.total_candidates)
        else:
            wire["total_candidates"] = len(self.candidates)
        return wire


__all__ = [
    "Candidate",
    "CandidateBatch",
    "LegHint",
    "RegimeSnapshot",
    "StrategyType",
    "fmt_decimal",
]
