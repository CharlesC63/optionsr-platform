# Visualization Spotgamma Service

Phase 0 hello-world. Health, version, structured log on startup, OTel trace.

Run locally:

```bash
uv run uvicorn optionsr_service_visualization_spotgamma.main:app --port 9001 --reload
curl http://localhost:9001/health
```
