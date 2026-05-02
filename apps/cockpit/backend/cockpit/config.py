"""Application configuration loaded from environment."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="COCKPIT_", extra="ignore")

    aws_region: str = "us-east-1"
    aws_endpoint_url: str | None = None

    dynamodb_positions_table: str = "optionsr-positions"
    dynamodb_orders_table: str = "optionsr-orders"
    dynamodb_hypothesis_runs_table: str = "optionsr-hypothesis-runs"
    dynamodb_sleeves_table: str = "optionsr-sleeves"
    dynamodb_heartbeats_table: str = "optionsr-agent-heartbeats"

    s3_research_bucket: str = "optionsr-research-artifacts"

    cognito_user_pool_id: str = ""
    cognito_app_client_id: str = ""
    cognito_region: str = "us-east-1"

    feature_flag_writes: bool = False
    cloudwatch_cache_seconds: int = 60

    cors_allowed_origins: str = "http://localhost:5173"

    auth_disabled: bool = False  # for local dev / tests only


@lru_cache
def get_settings() -> Settings:
    return Settings()
