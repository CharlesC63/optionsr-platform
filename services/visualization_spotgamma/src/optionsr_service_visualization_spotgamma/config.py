"""Service settings — read once at startup, immutable thereafter."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Visualization-SpotGamma service settings.

    Values are read from environment variables. The UW key is required
    in production but is allowed to be empty during tests where the
    HTTP layer is fully mocked.
    """

    model_config = SettingsConfigDict(
        env_prefix="",
        env_file=None,
        extra="ignore",
    )

    uw_api_key: str = Field(default="", validation_alias="UW_API_KEY")
    uw_base_url: str = Field(
        default="https://api.unusualwhales.com",
        validation_alias="UW_BASE_URL",
    )
    request_timeout_s: float = Field(default=10.0, validation_alias="UW_TIMEOUT_S")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached :class:`Settings` instance."""
    return Settings()
