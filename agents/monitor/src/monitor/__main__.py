"""Entry point for the Monitor Agent.

Usage:
    python -m monitor

Or via uvicorn:
    uvicorn monitor.__main__:app
"""

from __future__ import annotations

import asyncio

import uvicorn
from optionsr_agent.config import AgentConfig

from monitor.agent import MonitorAgent
from monitor.policies import MonitorSettings


def create_agent() -> MonitorAgent:
    """Construct the MonitorAgent from environment variables.

    Returns:
        A fully initialised MonitorAgent.
    """
    config = AgentConfig(agent_name="monitor", port=8007)
    settings = MonitorSettings()
    return MonitorAgent(config=config, monitor_settings=settings)


_agent = create_agent()
app = _agent.app


async def _run() -> None:
    """Start the agent background task and uvicorn server."""
    # Wire run_forever as a background task alongside the ASGI server
    server = uvicorn.Server(
        uvicorn.Config(
            app=app,
            host="0.0.0.0",
            port=_agent.config.port,
            log_config=None,  # structlog owns log formatting
        )
    )
    agent_task = asyncio.create_task(_agent.run_forever(), name="monitor_run_forever")
    server_task = asyncio.create_task(server.serve(), name="monitor_uvicorn")

    try:
        await asyncio.gather(agent_task, server_task)
    except (KeyboardInterrupt, asyncio.CancelledError):
        server.should_exit = True
        agent_task.cancel()
        await asyncio.gather(agent_task, server_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(_run())
