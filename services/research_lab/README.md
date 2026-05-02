# Research Lab Service

Phase 0 hello-world. Health, version, structured log on startup, OTel trace.

Run locally:

```bash
uv run uvicorn optionsr_service_research_lab.main:app --port 9003 --reload
curl http://localhost:9003/health
```
