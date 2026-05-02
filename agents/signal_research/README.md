# Signal Research Agent

Phase 0 hello-world. Health, version, structured log on startup, OTel trace.

Run locally:

```bash
uv run uvicorn optionsr_agent_signal_research.main:app --port 8004 --reload
curl http://localhost:8004/health
```

Phase 1 responsibilities: see ``PLAN.md`` and ``optionsr_logs/MASTER_LOG.md``.
