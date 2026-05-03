"""Entry point for the Hypothesis Agent.

Usage:
    python -m hypothesis

Or via uvicorn:
    uvicorn hypothesis.__main__:app
"""

from __future__ import annotations

import asyncio

import uvicorn
from optionsr_agent.config import AgentConfig

from optionsr_hypothesis.agent import HypothesisAgent
from optionsr_hypothesis.policies import HypothesisSettings


def create_agent() -> HypothesisAgent:
    """Construct the HypothesisAgent from environment variables.

    Returns:
        A fully-initialised :class:`HypothesisAgent`.
    """
    config = AgentConfig(agent_name="hypothesis", port=8003)
    settings = HypothesisSettings()
    return HypothesisAgent(config=config, hypothesis_settings=settings)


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
    agent_task = asyncio.create_task(_agent.run_forever(), name="hypothesis_run_forever")
    server_task = asyncio.create_task(server.serve(), name="hypothesis_uvicorn")

    try:
        await asyncio.gather(agent_task, server_task)
    except (KeyboardInterrupt, asyncio.CancelledError):
        server.should_exit = True
        agent_task.cancel()
        await asyncio.gather(agent_task, server_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(_run())
