# Scanner Optionsr Service

Phase 0 hello-world. Health, version, structured log on startup, OTel trace.

Run locally:

```bash
uv run uvicorn optionsr_service_scanner_optionsr.main:app --port 9002 --reload
curl http://localhost:9002/health
```
