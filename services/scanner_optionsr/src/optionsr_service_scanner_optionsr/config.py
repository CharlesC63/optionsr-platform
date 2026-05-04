"""Service settings — read once at startup, immutable thereafter.

The scanner service depends on two upstream data providers:

* Unusual Whales (read-only) for GEX, flow, IV, dark pool, market tide.
* Massive (Benzinga partner endpoints) for the earnings calendar.

Both keys are *required* in production but are allowed to be empty during
tests where the HTTP layer is fully mocked.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Scanner-OptionsR service settings."""

    model_config = SettingsConfigDict(
        env_prefix="",
        env_file=None,
        extra="ignore",
    )

    # Universe — the deterministic ticker pool the scanners walk over.
    # Kept short on purpose so the MVP boots fast and is easy to reason
    # about; widening the universe is a runtime ``params`` decision.
    default_universe: tuple[str, ...] = (
        "SPY",
        "QQQ",
        "IWM",
        "AAPL",
        "MSFT",
        "NVDA",
        "TSLA",
        "AMZN",
        "META",
        "GOOGL",
        "AMD",
        "NFLX",
    )

    uw_api_key: str = Field(default="", validation_alias="UW_API_KEY")
    uw_base_url: str = Field(
        default="https://api.unusualwhales.com",
        validation_alias="UW_BASE_URL",
    )
    massive_api_key: str = Field(default="", validation_alias="MASSIVE_API_KEY")
    massive_base_url: str = Field(
        default="https://api.massive.com",
        validation_alias="MASSIVE_BASE_URL",
    )
    request_timeout_s: float = Field(default=10.0, validation_alias="SCANNER_TIMEOUT_S")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached :class:`Settings` instance."""
    return Settings()
