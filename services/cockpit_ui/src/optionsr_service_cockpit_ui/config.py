"""Cockpit UI settings — read once at startup, cached for the process."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Cockpit UI service settings.

    Values are read from environment variables. The Cockpit is a
    read-only operator console: it owns no secrets and only depends on
    the upstream Visualization-SpotGamma + Scanner-OptionsR services.
    """

    model_config = SettingsConfigDict(env_prefix="", env_file=None, extra="ignore")

    visualization_url: str = Field(
        default="http://localhost:8001",
        validation_alias="VISUALIZATION_SPOTGAMMA_URL",
    )
    scanner_url: str = Field(
        default="http://localhost:8003",
        validation_alias="SCANNER_OPTIONSR_URL",
    )
    research_lab_url: str = Field(
        default="http://localhost:8004",
        validation_alias="RESEARCH_LAB_URL",
    )
    risk_agent_url: str = Field(
        default="http://localhost:8085",
        validation_alias="RISK_AGENT_URL",
    )
    paper_submissions_path: str = Field(
        default="data/cockpit/paper_submissions.jsonl",
        validation_alias="COCKPIT_PAPER_SUBMISSIONS_PATH",
    )
    request_timeout_s: float = Field(default=5.0, validation_alias="COCKPIT_HTTP_TIMEOUT_S")
    cache_ttl_s: float = Field(default=5.0, validation_alias="COCKPIT_CACHE_TTL_S")
    scanner_catalog_ttl_s: float = Field(
        default=5.0, validation_alias="COCKPIT_SCANNER_CATALOG_TTL_S"
    )
    cache_max_entries: int = Field(default=256, validation_alias="COCKPIT_CACHE_MAX_ENTRIES")
    default_ticker: str = Field(default="SPY", validation_alias="COCKPIT_DEFAULT_TICKER")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached :class:`Settings` instance."""
    return Settings()
