# Monitor Agent

Owner: @CharlesC63
Status: Phase 7 — closed (M18)

Reference: Master Plan v2 §2.7, §8 Phase 7 DoD, §11.3 risk-kill criteria.

## Responsibilities

The Monitor Agent is the system's continuous-observation surface. It
ingests fills, position deltas, slippage reports, signal-library updates,
circuit-breaker state, and orchestrator schedule ticks; runs decay and
kill criteria; performs broker-vs-internal reconciliation; and writes
death certificates to the cemetery for retired signals.

| Surface | Purpose | Source / Channel |
|---|---|---|
| Decay detection | CUSUM, Page-Hinkley, SPRT (α=0.10, β=0.20), rolling Sharpe (63d<0.3, 21d<0) | `process_trade_outcome()` |
| Growth-fund kills | Velocity, concentration, capacity | `kill_criteria.py` |
| §11.3 risk kills | Live DD>20%, sleeve DD>30%, regime acc<70%/60d, sleeve Sharpe<0.3 over 3 consecutive months | `risk_kills.py` |
| Cemetery | Death certs persisted to S3 plus Redis index | `cemetery.py` |
| Reconciliation | Internal vs broker positions; $1 USD divergence threshold | `reconciliation.py` |
| Heartbeat watcher | Per-agent staleness checks (default 20 s in tests, 30 s in prod) | `heartbeat_watcher.py` |
| EOD reconcile | 17:00 ET trading-day reconciliation tagged `cadence: eod_reconcile` | `events.schedule` subscriber |

## Subscribed Redis channels

| Channel | Handler | Notes |
|---|---|---|
| `events.fill_report` | `_handle_fill_report` | Feeds reconciliation |
| `events.position_delta` | `_handle_position_delta` | Feeds reconciliation |
| `events.slippage_report` | `_handle_slippage_report` | Drives capacity-kill check |
| `events.signal_library_update` | `_handle_signal_library_update` | Spawns / removes decay state |
| `events.circuit_breaker` | `_handle_circuit_breaker` | Tracks active scopes |
| `events.schedule` | `_handle_schedule_tick` | Filters `eod_reconcile`, runs reconcile |

## Published Redis channels

| Channel | Trigger |
|---|---|
| `events.heartbeat` | Periodic `_health_report_loop` |
| `events.reconciliation` | `_run_reconciliation` (interval + `eod_reconcile`) |
| `events.decay` | Decay detector trip; §11.3 risk-kill (terminal severity) |
| `events.circuit_breaker` | Growth-fund kill, §11.3 risk-kill |

## §11.3 risk-kill ingestion API

| Method | Source | Effect |
|---|---|---|
| `ingest_portfolio_equity(equity_usd, as_of=None)` | Daily P&L | Live DD checker |
| `ingest_sleeve_equity(sleeve_id, equity_usd, as_of=None)` | Daily P&L per sleeve | Sleeve DD checker |
| `ingest_regime_accuracy(accuracy_pct, as_of=None)` | Daily regime classifier evaluation | 60-day rolling regime accuracy |
| `ingest_sleeve_monthly_sharpe(sleeve_id, month_label, live_sharpe)` | Monthly close | Three-consecutive-month Sharpe checker |

When any of the four criteria fire, the agent emits both a terminal
`decay_alert` and a `circuit_breaker_set` message:

| Kill type | `circuit_breaker_set.scope` | `circuit_breaker_set.action` | Recommended action |
|---|---|---|---|
| `live_dd_kill` | `global` | `halt` | `halve_sizing` |
| `sleeve_dd_kill` | `monitor` (sleeve in reason) | `halt` | `mute_sleeve` |
| `regime_accuracy_kill` | `regime` | `pause` | `retrain_regime_hold_sizing` |
| `sleeve_sharpe_kill` | `monitor` (sleeve in reason) | `halt` | `full_sleeve_review` |

The `monitor` scope is used for per-sleeve kills because the
`circuit_breaker_set.v1` enum does not have a `sleeve` scope; the
affected `sleeve_id` is preserved in the `reason` field for
orchestrator-side routing.

## Configuration

Settings live in `monitor.policies.MonitorSettings` and load from env:

```text
MONITOR_HEARTBEAT_STALENESS_S=30
MONITOR_RECONCILIATION_INTERVAL_S=300
MONITOR_RECONCILIATION_DIVERGENCE_USD=1.0
MONITOR_LIVE_DD_KILL_PCT=20.0
MONITOR_SLEEVE_DD_KILL_PCT=30.0
MONITOR_REGIME_ACCURACY_MIN_PCT=70.0
MONITOR_REGIME_ACCURACY_WINDOW_DAYS=60
MONITOR_SLEEVE_SHARPE_MIN=0.3
MONITOR_SLEEVE_SHARPE_CONSECUTIVE_MONTHS=3
MONITOR_SPRT_ALPHA=0.10
MONITOR_SPRT_BETA=0.20
```

## Run locally

```bash
uv run uvicorn monitor.main:app --port 8007 --reload
curl http://localhost:8007/health
curl http://localhost:8007/metrics
```

## Tests

```bash
uv run --frozen pytest --no-cov agents/monitor agents/orchestrator/tests/test_schedule.py
```

The orchestrator schedule path is included so the namespace-package
import `from agents.monitor.tests.factories ...` resolves.

## See also

- `docs/phase_7_monitor_agent_audit.md` — Phase 7 DoD audit table.
- `optionsr_logs/MASTER_LOG.md` — milestone log.
- Master Plan v2 §2.7, §8 Phase 7, §11.3.
