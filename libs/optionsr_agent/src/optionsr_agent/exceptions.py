"""OptionsR agent exception hierarchy.

All exceptions inherit from AgentError so callers can catch the entire
family with a single except clause while still being able to discriminate
between subcategories.
"""

from __future__ import annotations


class AgentError(Exception):
    """Base class for all optionsr-agent runtime errors.

    Attributes:
        message: Human-readable description of the error.
    """

    def __init__(self, message: str) -> None:
        """Initialise with a descriptive message.

        Args:
            message: Human-readable description of what went wrong.
        """
        super().__init__(message)
        self.message = message


class ContractValidationError(AgentError):
    """Raised when a message payload fails JSON-schema validation.

    Attributes:
        message_type: The message type key that failed validation.
        schema_version: The schema version that was checked.
        detail: Raw jsonschema ValidationError message.
    """

    def __init__(
        self,
        message_type: str,
        schema_version: int,
        detail: str,
    ) -> None:
        """Initialise with contract location and validation detail.

        Args:
            message_type: The message type key (e.g. ``"heartbeat"``).
            schema_version: The schema version integer that was validated.
            detail: Underlying jsonschema error text.
        """
        msg = f"Schema validation failed for {message_type!r} v{schema_version}: {detail}"
        super().__init__(msg)
        self.message_type = message_type
        self.schema_version = schema_version
        self.detail = detail


class BackpressureError(AgentError):
    """Raised when an agent's outbox queue depth exceeds the backpressure limit.

    Attributes:
        agent_to: The destination agent whose inbox is over limit.
        depth: Current unprocessed message count.
        limit: Configured maximum before backpressure kicks in.
    """

    def __init__(self, agent_to: str, depth: int, limit: int) -> None:
        """Initialise with queue depth information.

        Args:
            agent_to: Destination agent name.
            depth: Current unprocessed message count.
            limit: Maximum allowed before backpressure.
        """
        super().__init__(f"Backpressure: {agent_to!r} inbox depth {depth} >= limit {limit}")
        self.agent_to = agent_to
        self.depth = depth
        self.limit = limit


class MoratoriumViolation(AgentError):  # noqa: N818  # 'Violation' is the domain term; not renamed to avoid downstream ripple
    """Raised when retire_signal() is called for a signal currently under moratorium.

    Attributes:
        signal_id: The signal that is already under moratorium.
        existing_entry_date: The retirement date of the existing entry.
        rejected_retirement_date: The retirement date that was rejected.
    """

    def __init__(
        self,
        signal_id: str,
        existing_entry_date: str,
        rejected_retirement_date: str,
    ) -> None:
        """Initialise with signal and date information.

        Args:
            signal_id: Signal ID that is under moratorium.
            existing_entry_date: Retirement date from the existing cemetery entry.
            rejected_retirement_date: The rejected retirement date.
        """
        super().__init__(
            f"Moratorium violation: signal {signal_id!r} is already under moratorium "
            f"(retired {existing_entry_date}, moratorium until after {rejected_retirement_date})"
        )
        self.signal_id = signal_id
        self.existing_entry_date = existing_entry_date
        self.rejected_retirement_date = rejected_retirement_date


class OutboxFullError(AgentError):
    """Raised when a publish is rejected because the outbox has too many
    unprocessed rows and the caller should not proceed with the operation.

    Attributes:
        agent_from: The publishing agent name.
        count: Current unprocessed row count.
    """

    def __init__(self, agent_from: str, count: int) -> None:
        """Initialise with publisher and current row count.

        Args:
            agent_from: Publishing agent name.
            count: Number of unprocessed outbox rows.
        """
        super().__init__(f"OutboxFull: {agent_from!r} has {count} unprocessed rows")
        self.agent_from = agent_from
        self.count = count
