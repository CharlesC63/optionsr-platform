# Cockpit UI — Python (M14, Phase 5.5)

This directory hosts **two** cockpits side-by-side:

* `app/`, `lib/`, `__tests__/`, `mocks/` — the original Next.js 14 SPA shipped in M7.
  See [`README.md`](README.md). Targets the Postgres/Redis substrate
  (sleeves / positions / decisions / kill-switch).
* `src/optionsr_service_cockpit_ui/` — the Phase 5.5 Python FastAPI cockpit shipped
  in M14. Consumes the M01-M13 Visualization-SpotGamma panels plus the
  Scanner-OptionsR catalog (deferred placeholder).

## Why a second cockpit?

CI is Python-only (ruff + mypy strict + pytest with an 85 percent floor on
new execution code). The M01-M13 panel surface is HTTP-JSON delivered by
`services/visualization_spotgamma`. A thin server-side Jinja cockpit is the
shortest path to a working operator console without standing up a JS toolchain
in CI.

The Next.js tree is preserved unmodified for M16/M17 hand-off.

## Views

| Route | Purpose | Panels |
| --- | --- | --- |
| `GET /` | Overview | M03 regime, M11 market tide, M04 net premium, M07 walls, M13 hottest chains, M06 flow tape |
| `GET /ticker/{symbol}` | Per-ticker drilldown | M01 GEX surface, M02 net gamma profile, M08 IV smile, M10 term structure, M03 regime, M09 Greeks, M05 dark pool prints |
| `GET /scanner` | Scanner catalog | Phase-0 placeholder until Scanner-OptionsR ships its catalog endpoint |
| `GET /api/panels/{id}` | JSON proxy | Any panel id, cached server-side |
| `GET /api/health` | Composed health | cockpit + upstream viz |

## Configuration

| Env var | Default |
| --- | --- |
| `VISUALIZATION_SPOTGAMMA_URL` | `http://localhost:8001` |
| `SCANNER_OPTIONSR_URL` | `http://localhost:8003` |
| `COCKPIT_HTTP_TIMEOUT_S` | `5.0` |
| `COCKPIT_CACHE_TTL_S` | `5.0` |
| `COCKPIT_CACHE_MAX_ENTRIES` | `256` |
| `COCKPIT_DEFAULT_TICKER` | `SPY` |

## Boot

```bash
uv run uvicorn optionsr_service_cockpit_ui.main:app --port 8002 --reload
```

## Test

```bash
uv run pytest services/cockpit_ui/tests \
  --cov=services/cockpit_ui/src/optionsr_service_cockpit_ui --cov-report=term -q
```

Targets: ≥ 85 percent coverage on new cockpit code; M14 ships at 100 percent.
