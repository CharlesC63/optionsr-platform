"""ExecutionSettings — pydantic-settings sub-model for the Execution Agent.

All Execution-specific knobs live here (broker mode, default order type,
midpoint price tolerance, partial-fill retry caps, end-of-day cancel windows).

Loaded from env vars prefixed ``OPTIONSR_EXEC_``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ExecutionSettings(BaseSettings):
    """Execution-specific configuration knobs.

    Attributes:
        broker_mode: ``mock`` (default) or ``ib_async``. The mock implements
            the same :class:`~execution.broker.BrokerProtocol` surface so the
            agent code is identical in tests and against IBKR.
        default_order_type: IBKR order type used for combo orders. ``LMT`` is
            the only safe choice for combos per Master Plan §2.6 (no market
            orders on options).
        midpoint_price_tolerance_pct: Max acceptable deviation between the
            order's limit price and the observed combo midpoint at submission
            time, as a fraction of mid. > tolerance → reject pre-submission.
        max_partial_fill_retries: Maximum number of seconds we let an order
            sit working with partial fills before cancelling the remainder.
        partial_fill_cancel_after_s: Cancel-remainder grace window for partial
            fills in seconds. Defaults to 60s (within RTH).
        order_submission_timeout_s: How long to wait for the broker to
            acknowledge a placeOrder call before declaring a timeout.
        eod_flatten_buffer_s: Cancel all working orders this many seconds
            before the close (4:00 PM ET).
        drain_batch_size: Max outbox rows per drain cycle.
        drain_interval_s: Seconds between drain cycles.
        agent_targets_for_fill: Fan-out targets for ``fill_report``.
        agent_targets_for_slippage: Fan-out targets for ``slippage_report``.
        agent_targets_for_rejection: Fan-out targets for ``order_rejected``.
        agent_targets_for_position_delta: Fan-out targets for ``position_delta``.
        slippage_window_size: Rolling window length used by
            :class:`~execution.slippage.SlippageTracker` for stats.
    """

    model_config = SettingsConfigDict(
        env_prefix="OPTIONSR_EXEC_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    broker_mode: Literal["mock", "ib_async"] = Field(
        default="mock",
        description="Broker backend selector",
    )
    default_order_type: Literal["LMT", "REL", "MKT"] = Field(
        default="LMT",
        description="Default IBKR order type (combo orders should always be LMT)",
    )
    midpoint_price_tolerance_pct: float = Field(
        default=0.15,
        ge=0,
        le=1.0,
        description=(
            "Maximum allowed deviation between submitted limit price and "
            "the observed combo midpoint. >tolerance → pre-submission reject."
        ),
    )
    max_partial_fill_retries: int = Field(
        default=3,
        ge=0,
        description="Max retries on partial fill before cancelling the remainder",
    )
    partial_fill_cancel_after_s: int = Field(
        default=60,
        ge=1,
        description="Seconds to wait on a partial fill before cancelling the remainder",
    )
    order_submission_timeout_s: int = Field(
        default=10,
        ge=1,
        description="placeOrder ack timeout in seconds",
    )
    eod_flatten_buffer_s: int = Field(
        default=60,
        ge=0,
        description="Seconds before market close to cancel all working orders",
    )
    drain_batch_size: int = Field(
        default=50,
        ge=1,
        description="Max outbox rows per drain cycle",
    )
    drain_interval_s: float = Field(
        default=1.0,
        gt=0,
        description="Seconds between drain cycles",
    )
    agent_targets_for_fill: tuple[str, ...] = Field(
        default=("risk", "monitor", "orchestrator"),
        description="Agents that receive durable fill_report fan-out",
    )
    agent_targets_for_slippage: tuple[str, ...] = Field(
        default=("monitor", "orchestrator"),
        description="Agents that receive durable slippage_report fan-out",
    )
    agent_targets_for_rejection: tuple[str, ...] = Field(
        default=("risk", "monitor", "orchestrator"),
        description="Agents that receive durable order_rejected fan-out",
    )
    agent_targets_for_position_delta: tuple[str, ...] = Field(
        default=("monitor", "risk"),
        description="Agents that receive durable position_delta fan-out",
    )
    slippage_window_size: int = Field(
        default=200,
        ge=10,
        description="Rolling window of fills for slippage statistics",
    )

    # ------------------------------------------------------------------
    # IBKR (ib_async) connection settings — only consulted when
    # broker_mode == "ib_async". Kept None/defaulted otherwise so the
    # mock-only path requires zero IBKR configuration.
    # ------------------------------------------------------------------
    ibkr_host: str = Field(
        default="127.0.0.1",
        description="Host running Trader Workstation or IB Gateway",
    )
    ibkr_port: int = Field(
        default=7497,
        ge=1,
        le=65535,
        description="Trader Workstation paper port (7497 paper, 7496 live)",
    )
    ibkr_client_id: int = Field(
        default=7,
        ge=0,
        description="IBKR API client id (must be unique across concurrent connections)",
    )
    ibkr_account: str | None = Field(
        default=None,
        description="Optional account override stamped on every order (None lets IBKR pick the default)",
    )
    ibkr_connect_timeout_s: float = Field(
        default=10.0,
        gt=0,
        description="Seconds to wait for the initial IBKR connect handshake",
    )
    ibkr_order_timeout_s: float = Field(
        default=30.0,
        gt=0,
        description="Seconds to wait for the placeOrder ack from IBKR before emitting TIMEOUT",
    )
    ibkr_is_paper: bool = Field(
        default=True,
        description=(
            "Paper-mode safety flag. When True (default), IBKRBroker refuses "
            "to place orders unless connected to a paper account. When False, "
            "the OPTIONSR_LIVE=true environment variable MUST also be set "
            "(belt-and-suspenders) before any live order is allowed."
        ),
    )
