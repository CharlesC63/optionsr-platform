"""FastAPI lifespan helper that enforces the parity gate at startup.

Every agent or service that consumes TOS-derived signals (regime,
signal_research, execution, scanner_optionsr) wraps its lifespan with
this helper. The helper:

1. Resolves the run mode from ``OPTIONSR_RUN_MODE``.
2. Calls :func:`enforce_parity_gate_or_die`. Raises if blocked.
3. Logs the decision for the audit trail.
4. Yields control to the wrapped lifespan body.

Usage::

    from optionsr_safety.lifespan import parity_gated_startup

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with parity_gated_startup(
            component_name=AGENT_NAME, component_kind="agent"
        ):
            yield
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog

from optionsr_safety.parity_gate import (
    ParityGateError,
    RunMode,
    enforce_parity_gate_or_die,
    resolve_run_mode,
)

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def parity_gated_startup(*, component_name: str, component_kind: str) -> AsyncIterator[None]:
    """Yield once the parity gate passes; raise :class:`ParityGateError` otherwise."""
    run_mode = resolve_run_mode()
    try:
        decision = enforce_parity_gate_or_die(run_mode)
    except ParityGateError as exc:
        logger.error(
            "parity_gate_blocked_startup",
            **{component_kind: component_name},
            run_mode=run_mode.value,
            reason=str(exc),
        )
        raise

    logger.info(
        "parity_gate_cleared_startup",
        **{component_kind: component_name},
        run_mode=run_mode.value,
        bypassed=run_mode is RunMode.BACKTEST,
        failures=list(decision.failures),
    )
    yield
