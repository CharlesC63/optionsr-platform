"""HypothesisSettings — pydantic-settings sub-model for the Hypothesis Agent.

Extends :class:`optionsr_agent.config.AgentConfig` with Hypothesis-specific
knobs. All fields can be overridden via environment variables prefixed
``OPTIONSR_HYPOTHESIS_``.

Defaults match Master Plan v2 §2.3 (Alpha Research Desk) and the Sleeve
Research Plan §5 (regime-to-sleeve activation table).

Design decision: every numeric / behavioural threshold lives here so
``agent.py``, ``dispatcher.py``, and the sleeve modules carry no magic
numbers — mirrors the Wave-2/3 pattern set by ``OrchestratorSettings`` and
``RiskSettings``.
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class HypothesisSettings(BaseSettings):
    """Tunables for the Hypothesis Agent.

    Attributes:
        scan_interval_s: Cadence between scheduled scan runs during RTH
            (Master Plan v2 §2.3 says every 30s during RTH; lower in tests).
        candidate_batch_size_max: Hard ceiling on candidates per batch
            published to Risk. Beyond this, the agent ranks and truncates.
        per_sleeve_max_candidates: Per-scan ceiling on candidates a single
            sleeve may emit — prevents a runaway scanner from drowning
            Risk.
        regime_required: When True, the agent refuses to scan until it has
            received its first regime_update / regime_context.
        starting_aum: AUM used when no allocation_update has yet arrived
            (mostly for tests + cold-start sizing previews).
        candidate_redis_ttl_s: TTL for the per-day candidate-list Redis key
            ``signals:candidates:{date}`` (Master Plan v2 §2.8 says 26h).
        outbox_publish_required: When False (tests), publish failures don't
            roll back the persistence write — useful for unit-test
            isolation.
        emit_research_requests: When False, sleeve scanners are still
            allowed to *return* SleeveResearchRequest objects, but the
            agent will NOT publish them. Default False until Quant-H ships
            the consumer (Wave-4 coordination flag).
        per_name_cap_pct: Mirror of Risk's per-name cap, used as an
            advisory pre-filter when the regime context provides an
            override. Default 0.05 (5%).
    """

    model_config = SettingsConfigDict(
        env_prefix="OPTIONSR_HYPOTHESIS_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    scan_interval_s: float = Field(default=30.0, gt=0.0)
    candidate_batch_size_max: int = Field(default=200, ge=1)
    per_sleeve_max_candidates: int = Field(default=25, ge=1)
    regime_required: bool = True
    starting_aum: float = Field(default=100_000.0, gt=0.0)
    candidate_redis_ttl_s: int = Field(default=60 * 60 * 26, ge=1)
    outbox_publish_required: bool = True
    emit_research_requests: bool = False
    per_name_cap_pct: float = Field(default=0.05, gt=0.0, le=1.0)


__all__ = ["HypothesisSettings"]
