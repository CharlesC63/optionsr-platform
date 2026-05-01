# Risk Agent

Phase 0 hello-world. Health, version, structured log on startup, OTel trace.

Run locally:

```bash
uv run uvicorn optionsr_agent_risk.main:app --port 8005 --reload
curl http://localhost:8005/health
```

Phase 1 responsibilities: see ``PLAN.md`` and ``optionsr_logs/MASTER_LOG.md``.
