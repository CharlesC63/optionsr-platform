# Orchestrator Agent — The GP / CIO

## Role

The Orchestrator is the single source of capital authority in OptionsR.
It does **not** generate signals, size individual trades, or execute orders.
Its remit:

1. **Capital allocation** — quarterly (or ratchet-triggered) `allocation_update` messages define per-sleeve Kelly tier, fraction, and max capital %.
2. **Schedule** — fires `schedule_tick` to each downstream agent at its defined cadence (daily close, pre-market, RTH continuous, EOD reconcile, quarterly review).
3. **Circuit breakers** — monitors daily-loss, weekly-loss, and consecutive-rejection counts; publishes `circuit_breaker_set` immediately on breach.
4. **Execution context** — builds and republishes `execution_context_update` when regime state or stress limits change.
5. **Agent lifecycle** — monitors heartbeats; triggers PagerDuty alert and halts new entries when any agent's last heartbeat exceeds `2 × expected cadence`.

## Message contracts

### Publishes (via `OutboxClient` → Postgres → Redis broadcast)

| Message type | Channel | Trigger |
|---|---|---|
| `schedule_tick` | `events.schedule` | Every 1 min on NYSE clock; each cadence per downstream agent |
| `execution_context_update` | `events.context` | On regime change or intraday stress update |
| `allocation_update` | `events.allocation` | Quarterly OR ratchet threshold crossed |
| `circuit_breaker_set` | `events.circuit` | Immediately on breaker trip or reset |

### Consumes (via `OutboxClient.drain`)

`agent_health_report`, `regime_update`, `hypothesis_proposal`, `candidate_signal_batch`,
`trade_approval`, `trade_rejection`, `fill_report`, `position_delta`, `slippage_report`,
`reconciliation_report`, `signal_library_update`, `cemetery_entry`, `decay_alert`

## Configuration knobs

All knobs live in `OrchestratorSettings` (nested under `AgentConfig` via env vars prefixed `OPTIONSR_ORCH_`).  No magic numbers exist in code — every threshold references `policies.OrchestratorPolicies`.

Key knobs:

| Env var | Default | Meaning |
|---|---|---|
| `OPTIONSR_ORCH_SCHEDULE_TZ` | `America/New_York` | Timezone for NYSE calendar |
| `OPTIONSR_ORCH_REBALANCE_CADENCE` | `quarterly` | `quarterly` or `ratchet_only` |
| `OPTIONSR_ORCH_DAILY_LOSS_HARD_PCT` | `0.02` | Daily loss as % of AUM → halt |
| `OPTIONSR_ORCH_WEEKLY_LOSS_HARD_PCT` | `0.05` | Weekly loss % → halt |
| `OPTIONSR_ORCH_CONSECUTIVE_REJECTS` | `10` | Risk rejects in a row → pause |
| `OPTIONSR_ORCH_RATCHET_EV_THRESHOLD` | `0.15` | EV-per-$ delta triggering mid-quarter realloc |
| `OPTIONSR_ORCH_AGENT_STALE_MULTIPLIER` | `2.0` | Heartbeat age multiplier before alert |

## Postgres tables

Migration `0003_orchestrator_state.py` adds:

- `orchestrator_allocation_history` — every `allocation_update` persisted with trace_id
- `orchestrator_circuit_breaker_history` — every breaker trip/reset with cause + timestamp

## Runbook

### Start locally

```bash
cd optionsr-platform
OPTIONSR_AGENT_NAME=orchestrator \
OPTIONSR_PORT=8001 \
python -m orchestrator
```

### Health check

```bash
curl http://localhost:8001/health
```

### Manual circuit breaker reset

Publish a `circuit_breaker_set` message with `status=closed`, `action=resume`, `triggered_by=charles` directly to the outbox, or set `circuit:status` in Redis.

### Trigger manual allocation review

POST `/admin/trigger-allocation` (dev env only) or publish a `schedule_tick` with `cadence=quarterly_review`.

## Design decisions

See `optionsr_logs/reviews/2026-05-01_quant_d_orchestrator.md` for design decisions, open questions, and the full audit trail.
