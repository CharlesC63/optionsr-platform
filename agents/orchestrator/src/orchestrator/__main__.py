"""Entry point: ``python -m orchestrator``.

Reads all configuration from environment variables (``OPTIONSR_*`` and
``OPTIONSR_ORCH_*`` prefixes) via ``AgentConfig`` and ``OrchestratorSettings``.
Builds the ``OrchestratorAgent``, creates the FastAPI app, and starts the
uvicorn server.  The agent's ``run_forever`` coroutine is launched as a
background asyncio task via the FastAPI lifespan hook.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI
from optionsr_agent.config import AgentConfig

from orchestrator.agent import OrchestratorAgent
from orchestrator.policies import OrchestratorSettings


def create_app() -> tuple[OrchestratorAgent, FastAPI]:
    """Build the OrchestratorAgent and its FastAPI app.

    Returns:
        Tuple of (agent, app).
    """
    config = AgentConfig(agent_name="orchestrator")
    orch_settings = OrchestratorSettings()
    agent = OrchestratorAgent(config=config, orch_settings=orch_settings)

    # Wrap agent.lifespan to also launch run_forever as a task
    base_lifespan = agent.lifespan

    @asynccontextmanager
    async def full_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        async with base_lifespan(app):
            task = asyncio.create_task(
                agent.run_forever(),
                name="orchestrator:run_forever",
            )
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    # Rebuild app with the wrapped lifespan
    from importlib.metadata import version as pkg_version

    try:
        pkg_ver = pkg_version("optionsr-agent-orchestrator")
    except Exception:
        pkg_ver = "0.1.0"

    app = FastAPI(
        title="OptionsR Agent — orchestrator",
        version=pkg_ver,
        lifespan=full_lifespan,
    )
    agent._register_routes(app)
    return agent, app


def main() -> None:
    """CLI entry point."""
    config = AgentConfig(agent_name="orchestrator")
    _, app = create_app()
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=config.port,
        log_level=config.log_level.lower(),
    )


if __name__ == "__main__":
    main()
