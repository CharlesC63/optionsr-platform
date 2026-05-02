"""Entry point for the Signal Research Agent.

Usage:
    python -m signal_research

Or via uvicorn:
    uvicorn signal_research.__main__:app
"""

from __future__ import annotations

import asyncio

import uvicorn
from optionsr_agent.config import AgentConfig

from signal_research.agent import SignalResearchAgent
from signal_research.policies import SignalResearchSettings


def create_agent() -> SignalResearchAgent:
    """Construct the SignalResearchAgent from environment variables.

    Returns:
        A fully-initialised :class:`SignalResearchAgent`.
    """
    config = AgentConfig(agent_name="signal_research", port=8006)
    settings = SignalResearchSettings()
    return SignalResearchAgent(config=config, settings=settings)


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
    agent_task = asyncio.create_task(_agent.run_forever(), name="signal_research_run_forever")
    server_task = asyncio.create_task(server.serve(), name="signal_research_uvicorn")

    try:
        await asyncio.gather(agent_task, server_task)
    except (KeyboardInterrupt, asyncio.CancelledError):
        server.should_exit = True
        agent_task.cancel()
        await asyncio.gather(agent_task, server_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(_run())
