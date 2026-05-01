# Execution Agent

Phase 0 hello-world. Health, version, structured log on startup, OTel trace.

Run locally:

```bash
uv run uvicorn optionsr_agent_execution.main:app --port 8006 --reload
curl http://localhost:8006/health
```

Phase 1 responsibilities: see ``PLAN.md`` and ``optionsr_logs/MASTER_LOG.md``.
