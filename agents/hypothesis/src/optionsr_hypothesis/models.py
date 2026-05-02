"""Pydantic schemas for hypotheses, verdicts, and audit records."""

from __future__ import annotations

import datetime
import enum
import hashlib
import json
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

UTC = datetime.UTC


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(tz=UTC)


def utc_now_iso() -> str:
    return utc_now().isoformat()


class Verdict(str, enum.Enum):
    PROMOTE = "PROMOTE"
    HOLD = "HOLD"
    KILL = "KILL"
    SKIPPED = "SKIPPED"


class ProposalSource(str, enum.Enum):
    BAYESIAN = "BAYESIAN_LOCAL"
    GAP = "PERFORMANCE_GAP"
    REGIME = "REGIME_SHIFT"
    LLM = "LLM_FALLBACK"


class Hypothesis(BaseModel):
    """A structured proposal to perturb a sleeve's locked params."""

    model_config = ConfigDict(frozen=True)

    hypothesis_id: str = Field(default_factory=lambda: f"hyp-{uuid.uuid4().hex[:12]}")
    sleeve_id: str
    source: ProposalSource
    param_delta: dict[str, Any]
    rationale: str
    expected_improvement: float = Field(ge=-1.0, le=1.0)
    risk_to_existing_lock: str
    created_at: str = Field(default_factory=utc_now_iso)

    @field_validator("rationale")
    @classmethod
    def _rationale_nonempty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("rationale must not be empty")
        if len(v) > 2000:
            raise ValueError("rationale capped at 2000 chars")
        return v

    @field_validator("param_delta")
    @classmethod
    def _delta_nonempty(cls, v: dict[str, Any]) -> dict[str, Any]:
        if not v:
            raise ValueError("param_delta must not be empty")
        return v

    def fingerprint(self) -> str:
        payload = json.dumps(
            {"sleeve": self.sleeve_id, "delta": self.param_delta},
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]


class HypothesisVerdict(BaseModel):
    """Output of the evaluator for one hypothesis."""

    model_config = ConfigDict(frozen=True)

    hypothesis_id: str
    verdict: Verdict
    new_sharpe: float | None = None
    current_lock_sharpe: float | None = None
    sharpe_uplift_pct: float | None = None
    oos_is_ratio: float | None = None
    gate_passed: bool = False
    gate_failures: list[str] = Field(default_factory=list)
    notes: str = ""
    artifact_uri: str | None = None


class NightlyBudget(BaseModel):
    """Cost ceilings for one nightly run."""

    per_hypothesis_usd: float = 10.0
    per_night_usd: float = 75.0
    spent_usd: float = 0.0

    def remaining(self) -> float:
        return max(0.0, self.per_night_usd - self.spent_usd)

    def can_afford(self, cost: float) -> bool:
        return cost <= self.per_hypothesis_usd and self.spent_usd + cost <= self.per_night_usd


class RunRecord(BaseModel):
    """One row in `optionsr-hypothesis-runs` (PK=run_id, sort=created_at)."""

    run_id: str = Field(default_factory=lambda: f"run-{uuid.uuid4().hex[:12]}")
    created_at: str = Field(default_factory=utc_now_iso)
    sleeve_id: str
    hypothesis_id: str
    verdict: Verdict
    pr_url: str | None = None
    cost_usd: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)
