# Monitor Agent

Phase 0 hello-world. Health, version, structured log on startup, OTel trace.

Run locally:

```bash
uv run uvicorn optionsr_agent_monitor.main:app --port 8007 --reload
curl http://localhost:8007/health
```

Phase 1 responsibilities: see ``PLAN.md`` and ``optionsr_logs/MASTER_LOG.md``.
