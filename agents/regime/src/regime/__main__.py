"""Entry point for the Regime Agent.

Usage:
    python -m regime

Or via uvicorn (the FastAPI app is exposed as ``regime.__main__:app``).

Mirrors :mod:`risk.__main__` so reviewers can diff the boot sequences
side-by-side.
"""

from __future__ import annotations

import asyncio

import uvicorn
from optionsr_agent.config import AgentConfig

from regime.agent import RegimeAgent
from regime.policies import RegimeSettings


def create_agent() -> RegimeAgent:
    """Construct the RegimeAgent from environment variables.

    Returns:
        A fully-initialised :class:`RegimeAgent` (server not yet started).
    """
    config = AgentConfig(agent_name="regime", port=8002)
    settings = RegimeSettings()
    return RegimeAgent(config=config, regime_settings=settings)


_agent = create_agent()
app = _agent.app


async def _run() -> None:
    """Start the agent background task and uvicorn server in parallel."""
    server = uvicorn.Server(
        uvicorn.Config(
            app=app,
            host="0.0.0.0",
            port=_agent.config.port,
            log_config=None,  # structlog owns log formatting
        )
    )
    agent_task = asyncio.create_task(_agent.run_forever(), name="regime_run_forever")
    server_task = asyncio.create_task(server.serve(), name="regime_uvicorn")

    try:
        await asyncio.gather(agent_task, server_task)
    except (KeyboardInterrupt, asyncio.CancelledError):
        server.should_exit = True
        agent_task.cancel()
        await asyncio.gather(agent_task, server_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(_run())
