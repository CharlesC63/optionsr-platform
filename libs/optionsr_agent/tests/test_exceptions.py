"""Tests for the agent exception hierarchy."""

from __future__ import annotations

import pytest
from optionsr_agent.exceptions import (
    AgentError,
    BackpressureError,
    ContractValidationError,
    OutboxFullError,
)


class TestAgentError:
    """Base AgentError."""

    def test_message_attribute(self) -> None:
        """AgentError stores the message in .message."""
        err = AgentError("something failed")
        assert err.message == "something failed"
        assert str(err) == "something failed"

    def test_is_exception(self) -> None:
        """AgentError is a subclass of Exception."""
        assert isinstance(AgentError("x"), Exception)


class TestContractValidationError:
    """ContractValidationError stores message_type, schema_version, detail."""

    def test_attributes(self) -> None:
        err = ContractValidationError(
            message_type="heartbeat",
            schema_version=1,
            detail="Missing 'agent_id'",
        )
        assert err.message_type == "heartbeat"
        assert err.schema_version == 1
        assert err.detail == "Missing 'agent_id'"
        assert "heartbeat" in err.message
        assert "v1" in err.message

    def test_is_agent_error(self) -> None:
        err = ContractValidationError("x", 2, "bad")
        assert isinstance(err, AgentError)

    def test_catchable_as_agent_error(self) -> None:
        with pytest.raises(AgentError):
            raise ContractValidationError("heartbeat", 1, "bad payload")


class TestBackpressureError:
    """BackpressureError stores agent_to, depth, limit."""

    def test_attributes(self) -> None:
        err = BackpressureError(agent_to="regime", depth=1001, limit=1000)
        assert err.agent_to == "regime"
        assert err.depth == 1001
        assert err.limit == 1000
        assert "regime" in err.message
        assert "1001" in err.message

    def test_is_agent_error(self) -> None:
        assert isinstance(BackpressureError("x", 5, 4), AgentError)


class TestOutboxFullError:
    """OutboxFullError stores agent_from, count."""

    def test_attributes(self) -> None:
        err = OutboxFullError(agent_from="orchestrator", count=999)
        assert err.agent_from == "orchestrator"
        assert err.count == 999
        assert "orchestrator" in err.message
        assert "999" in err.message

    def test_is_agent_error(self) -> None:
        assert isinstance(OutboxFullError("x", 0), AgentError)
