# optionsr-agent

Shared base library for all OptionsR runtime agents (Orchestrator, Regime, Hypothesis, Signal Research, Risk, Execution, Monitor). Every agent service inherits `BaseAgent`, wires its `AgentConfig` from environment variables, and gets FastAPI `/health`, `/version`, `/metrics` endpoints, structured logging via `structlog`, distributed tracing via OpenTelemetry, Redis heartbeats, and transactional outbox messaging over Postgres — all from this package.

## Usage

```python
from optionsr_agent import BaseAgent, AgentConfig

class MyAgent(BaseAgent):
    async def run_forever(self) -> None:
        async for _ in self._tick(interval_s=60):
            self.log.info("tick", agent=self.config.agent_name)

config = AgentConfig(agent_name="my-agent", postgres_url="postgresql://...", redis_url="redis://...")
agent = MyAgent(config=config)
# In your entrypoint:
# import uvicorn; uvicorn.run(agent.app, host="0.0.0.0", port=config.port)
```
