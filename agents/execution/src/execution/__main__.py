"""Entry point for the Execution Agent.

Usage::

    python -m execution

Or via uvicorn::

    uvicorn execution.__main__:app
"""

from __future__ import annotations

import asyncio

import uvicorn
from optionsr_agent.config import AgentConfig

from execution.agent import ExecutionAgent
from execution.policies import ExecutionSettings


def create_agent() -> ExecutionAgent:
    """Construct an :class:`ExecutionAgent` from environment variables."""
    config = AgentConfig(agent_name="execution", port=8006)
    settings = ExecutionSettings()
    return ExecutionAgent(config=config, exec_settings=settings)


_agent = create_agent()
app = _agent.app


async def _run() -> None:
    """Start the agent main loop alongside the FastAPI ASGI server."""
    server = uvicorn.Server(
        uvicorn.Config(
            app=app,
            host="0.0.0.0",
            port=_agent.config.port,
            log_config=None,
        )
    )
    agent_task = asyncio.create_task(_agent.run_forever(), name="execution_run_forever")
    server_task = asyncio.create_task(server.serve(), name="execution_uvicorn")
    try:
        await asyncio.gather(agent_task, server_task)
    except (KeyboardInterrupt, asyncio.CancelledError):
        server.should_exit = True
        agent_task.cancel()
        await asyncio.gather(agent_task, server_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(_run())
