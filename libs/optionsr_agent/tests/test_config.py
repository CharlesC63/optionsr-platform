"""Tests for AgentConfig (pydantic-settings model)."""

from __future__ import annotations

import pytest
from optionsr_agent.config import AgentConfig, Environment


class TestAgentConfigDefaults:
    """Verify default values and field types."""

    def test_default_values(self) -> None:
        """AgentConfig with only required field uses expected defaults."""
        cfg = AgentConfig.model_validate({"agent_name": "test-agent"})
        assert cfg.postgres_url == "postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr"
        assert cfg.redis_url == "redis://127.0.0.1:6379/0"
        assert cfg.otel_endpoint == "http://localhost:4318"
        assert cfg.log_level == "INFO"
        assert cfg.port == 8000
        assert cfg.env == Environment.dev
        assert cfg.heartbeat_ttl_s == 30
        assert cfg.heartbeat_interval_s == 10

    def test_agent_name_normalised_to_lowercase(self) -> None:
        """Agent names are normalised to lowercase slugs."""
        cfg = AgentConfig.model_validate({"agent_name": "ORCHESTRATOR"})
        assert cfg.agent_name == "orchestrator"

    def test_agent_name_with_hyphens(self) -> None:
        """Agent names may contain hyphens."""
        cfg = AgentConfig.model_validate({"agent_name": "signal-research"})
        assert cfg.agent_name == "signal-research"

    def test_agent_name_with_underscores(self) -> None:
        """Agent names may contain underscores."""
        cfg = AgentConfig.model_validate({"agent_name": "signal_research"})
        assert cfg.agent_name == "signal_research"


class TestAgentConfigValidation:
    """Verify validation rules and error cases."""

    def test_invalid_agent_name_raises(self) -> None:
        """Empty or invalid agent names raise a ValidationError."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"agent_name": ""})

    def test_invalid_agent_name_special_chars(self) -> None:
        """Agent names with special characters raise ValidationError."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"agent_name": "bad name!"})

    def test_port_lower_bound(self) -> None:
        """Port must be >= 1024."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"agent_name": "x", "port": 80})

    def test_port_upper_bound(self) -> None:
        """Port must be <= 65535."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"agent_name": "x", "port": 99999})

    def test_valid_port_boundary(self) -> None:
        """Port 1024 and 65535 are both valid."""
        cfg_low = AgentConfig.model_validate({"agent_name": "x", "port": 1024})
        cfg_high = AgentConfig.model_validate({"agent_name": "x", "port": 65535})
        assert cfg_low.port == 1024
        assert cfg_high.port == 65535

    def test_heartbeat_ttl_minimum(self) -> None:
        """heartbeat_ttl_s must be >= 5."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"agent_name": "x", "heartbeat_ttl_s": 4})

    def test_heartbeat_interval_minimum(self) -> None:
        """heartbeat_interval_s must be >= 1."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"agent_name": "x", "heartbeat_interval_s": 0})

    def test_invalid_log_level(self) -> None:
        """Unknown log level raises ValidationError."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"agent_name": "x", "log_level": "VERBOSE"})

    def test_all_valid_log_levels(self) -> None:
        """All valid Python log levels are accepted."""
        for level in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            cfg = AgentConfig.model_validate({"agent_name": "x", "log_level": level})
            assert cfg.log_level == level

    def test_environment_enum(self) -> None:
        """Environment enum values are accepted.

        Wave-1 Auditor HIGH-1: non-dev envs must override the dev defaults
        for postgres/redis/otel — we supply explicit values here so the
        validator's prod-defaults-rejection branch does not fire.
        """
        explicit_overrides = {
            "postgres_url": "postgresql://u:p@db.internal:5432/x",
            "redis_url": "redis://cache.internal:6379/0",
            "otel_endpoint": "http://otel.internal:4318",
        }
        for env in ("dev", "staging", "prod"):
            cfg = AgentConfig.model_validate({"agent_name": "x", "env": env, **explicit_overrides})
            assert cfg.env == Environment(env)

    def test_environment_invalid(self) -> None:
        """Unknown environment string raises ValidationError."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentConfig.model_validate({"agent_name": "x", "env": "unknown"})


class TestAgentConfigEnvLoading:
    """Verify env-var loading behaviour."""

    def test_env_var_overrides_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """OPTIONSR_-prefixed env vars override defaults.

        Wave-1 Auditor HIGH-1: any non-dev env must also export
        OPTIONSR_POSTGRES_URL / OPTIONSR_REDIS_URL / OPTIONSR_OTEL_ENDPOINT,
        otherwise the model_validator refuses to construct.
        """
        monkeypatch.setenv("OPTIONSR_AGENT_NAME", "monitor")
        monkeypatch.setenv("OPTIONSR_PORT", "9090")
        monkeypatch.setenv("OPTIONSR_ENV", "staging")
        monkeypatch.setenv(
            "OPTIONSR_POSTGRES_URL",
            "postgresql://u:p@db.internal:5432/x",
        )
        monkeypatch.setenv("OPTIONSR_REDIS_URL", "redis://cache.internal:6379/0")
        monkeypatch.setenv("OPTIONSR_OTEL_ENDPOINT", "http://otel.internal:4318")
        cfg = AgentConfig()
        assert cfg.agent_name == "monitor"
        assert cfg.port == 9090
        assert cfg.env == Environment.staging

    def test_prod_env_with_dev_defaults_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Wave-1 Auditor HIGH-1: prod must NOT silently use dev defaults."""
        from pydantic import ValidationError

        monkeypatch.setenv("OPTIONSR_AGENT_NAME", "monitor")
        monkeypatch.setenv("OPTIONSR_ENV", "prod")
        with pytest.raises(ValidationError, match="insecure dev defaults"):
            AgentConfig()
