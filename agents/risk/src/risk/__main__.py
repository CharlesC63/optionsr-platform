"""Entry point for the Risk Agent.

Usage:
    python -m risk

Or via uvicorn:
    uvicorn risk.__main__:app
"""

from __future__ import annotations

import asyncio

import uvicorn
from optionsr_agent.config import AgentConfig

from risk.agent import RiskAgent
from risk.policies import RiskSettings


def create_agent() -> RiskAgent:
    """Construct the RiskAgent from environment variables.

    Returns:
        A fully-initialised :class:`RiskAgent`.
    """
    config = AgentConfig(agent_name="risk", port=8005)
    settings = RiskSettings()
    return RiskAgent(config=config, risk_settings=settings)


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
    agent_task = asyncio.create_task(_agent.run_forever(), name="risk_run_forever")
    server_task = asyncio.create_task(server.serve(), name="risk_uvicorn")

    try:
        await asyncio.gather(agent_task, server_task)
    except (KeyboardInterrupt, asyncio.CancelledError):
        server.should_exit = True
        agent_task.cancel()
        await asyncio.gather(agent_task, server_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(_run())
