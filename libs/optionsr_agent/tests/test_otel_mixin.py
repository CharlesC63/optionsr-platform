"""Tests for OTELMixin — OTEL provider setup and instrumentation."""

from __future__ import annotations

from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.otel_mixin import OTELMixin


class _MinimalAgent(OTELMixin):
    """Minimal concrete class that satisfies OTELMixin's attribute requirements."""

    def __init__(self, name: str = "test-otel", endpoint: str = "http://localhost:4318") -> None:
        self.config = AgentConfig.model_validate(
            {
                "agent_name": name,
                "otel_endpoint": endpoint,
                "env": Environment.dev,
            }
        )
        self._init_otel()


class TestOTELMixinInit:
    """OTELMixin initialises provider attributes to None before setup_otel."""

    def test_tracer_provider_none_before_setup(self) -> None:
        """_tracer_provider is None before setup_otel is called."""
        agent = _MinimalAgent()
        assert agent._tracer_provider is None

    def test_meter_provider_none_before_setup(self) -> None:
        """_meter_provider is None before setup_otel is called."""
        agent = _MinimalAgent()
        assert agent._meter_provider is None

    def test_shutdown_without_setup_is_noop(self) -> None:
        """shutdown_otel() is safe to call when providers are None."""
        agent = _MinimalAgent()
        agent.shutdown_otel()  # should not raise


class TestOTELMixinSetup:
    """OTELMixin.setup_otel() configures providers and instruments the app."""

    def test_setup_otel_sets_tracer_provider(self) -> None:
        """After setup_otel, _tracer_provider is not None."""
        from fastapi import FastAPI

        agent = _MinimalAgent()
        app = FastAPI()
        agent.setup_otel(app)
        assert agent._tracer_provider is not None
        agent.shutdown_otel()

    def test_setup_otel_sets_meter_provider(self) -> None:
        """After setup_otel, _meter_provider is not None."""
        from fastapi import FastAPI

        agent = _MinimalAgent()
        app = FastAPI()
        agent.setup_otel(app)
        assert agent._meter_provider is not None
        agent.shutdown_otel()

    def test_shutdown_otel_cleans_up(self) -> None:
        """shutdown_otel() does not raise after setup_otel."""
        from fastapi import FastAPI

        agent = _MinimalAgent()
        app = FastAPI()
        agent.setup_otel(app)
        agent.shutdown_otel()  # should not raise

    def test_setup_otel_uses_service_name(self) -> None:
        """The tracer provider resource has the correct service.name."""
        from fastapi import FastAPI
        from opentelemetry.sdk.resources import SERVICE_NAME

        agent = _MinimalAgent(name="regime")
        app = FastAPI()
        agent.setup_otel(app)
        assert agent._tracer_provider is not None
        resource = agent._tracer_provider.resource
        assert resource.attributes[SERVICE_NAME] == "optionsr-regime"
        agent.shutdown_otel()

    def test_try_instrument_asyncpg_does_not_raise(self) -> None:
        """_try_instrument_asyncpg is silently resilient."""
        from opentelemetry.sdk.trace import TracerProvider

        agent = _MinimalAgent()
        tp = TracerProvider()
        agent._try_instrument_asyncpg(tp)  # should not raise

    def test_try_instrument_redis_does_not_raise(self) -> None:
        """_try_instrument_redis is silently resilient."""
        from opentelemetry.sdk.trace import TracerProvider

        agent = _MinimalAgent()
        tp = TracerProvider()
        agent._try_instrument_redis(tp)  # should not raise
