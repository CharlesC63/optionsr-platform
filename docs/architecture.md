# OptionsR Architecture

This document captures the system topology established in Phase 0. Every
arrow and box below corresponds to a directory or service that exists in
this repository today, even if many endpoints are still stubs.

## Locked principles encoded in the code

These rules are not aspirational. They are enforced in libraries and in
config schemas. Phase 1+ is built on top of them.

1. **Charts generate trades; Unusual Whales only filters them.** Encoded as
   the `TradeFilterSource` protocol in `libs/optionsr_data/protocols.py` and
   restated in `libs/optionsr_core/README.md`.
2. **Multi-lookback ensembles are mandatory for any signal that goes live.**
   Enforced in `libs/optionsr_bt/ensemble.py::require_ensemble`. Mandatory
   lookback sets per signal class:
   - Trend: `[10, 20, 60, 120, 252]`
   - B3 capitulation: `[10, 20, 40, 60, 120]`
   - Mean reversion: `[2, 5, 10, 20]`
3. **Eighth-Kelly only for the first 100 trades.** Hard caps: $300/name,
   25% of equity per sleeve, 2% of equity per day, 1% IV-vega per name.
   Encoded in `libs/optionsr_safety/position_caps.py` and mirrored in
   `configs/sleeves/schema.py`.
4. **Kill switch is non-negotiable.** Single Python entry point
   `optionsr_safety.kill_switch.activate` plus CLI command
   `optionsr-kill-switch` exposed via `[project.scripts]`.

## Top-level topology

```
                          +-------------------+
                          |  Charles (human)  |
                          +---------+---------+
                                    |
              +---------------------+---------------------+
              |                     |                     |
              v                     v                     v
   +----------+--------+   +--------+---------+   +-------+--------+
   | scanner_optionsr  |   | visualization_   |   | research_lab   |
   |   (port 9002)     |   |   spotgamma      |   |   (port 9003)  |
   |   /cockpit        |   |   (port 9001)    |   |                |
   +---------+---------+   +---------+--------+   +--------+-------+
             |                       |                     |
             +-----------+-----------+---------------------+
                         |
                         v
               +---------+---------+
               |   orchestrator    |
               |   (agent, 8001)   |
               +---------+---------+
                         |
        +--------+-------+-------+--------+--------+--------+
        |        |       |       |        |        |        |
        v        v       v       v        v        v        v
    +-------++------++--------++--------++------++---------++--------+
    |regime ||hypoth||signal_ ||risk    ||exec  ||monitor  ||(future)|
    | 8002  ||8003  ||research||8005    ||8006  ||8007     ||agents  |
    |       ||      || 8004   ||        ||      ||         ||        |
    +---+---++--+---++---+----++---+----++--+---++---+-----++--------+
        |       |        |        |        |       |
        +-------+--------+----+---+--------+-------+
                              |
                +-------------+-------------+
                |             |             |
                v             v             v
          +-----+----+  +-----+----+  +-----+------+
          | Postgres |  |  Redis   |  | Massive /  |
          |  (state) |  | (queues, |  | UW / IBKR  |
          |          |  |  cache)  |  | (external) |
          +----------+  +----------+  +------------+
```

## Agents (autonomous, ports 8001-8007)

| Agent             | Port | Role                                                                 |
| ----------------- | ---- | -------------------------------------------------------------------- |
| orchestrator      | 8001 | Routes requests across agents; owns the daily run loop               |
| regime            | 8002 | Classifies market regime via HMM and ten_x_bars sentinels            |
| hypothesis        | 8003 | Generates new hypotheses, reads experiments/hypotheses               |
| signal_research   | 8004 | Backtests candidate signals; coordinates with optionsr_bt            |
| risk              | 8005 | Enforces position caps, daily halt, kill switch (100% coverage)      |
| execution         | 8006 | Talks to IBKR adapter; manages orders and fills (100% coverage)      |
| monitor           | 8007 | Watches live PnL, drift, and infrastructure health                   |

Every agent is a FastAPI app exposing `/health`, `/version`, and
`/metrics`. They are containerized via multi-stage `python:3.12-slim`
Dockerfiles and deploy to ECS Fargate in staging/prod.

## User-facing services (ports 9001-9003)

| Service                | Port | Purpose                                                  |
| ---------------------- | ---- | -------------------------------------------------------- |
| visualization_spotgamma| 9001 | Replicates SpotGamma-style GEX and gamma flip charts     |
| scanner_optionsr       | 9002 | Cockpit UI at `/cockpit`; trade ideation surface         |
| research_lab           | 9003 | Notebook-style research environment for hypothesis dev   |

## Libraries (`libs/`)

| Lib              | Responsibility                                                   |
| ---------------- | ---------------------------------------------------------------- |
| optionsr_core    | Indicators (10x bars, others), EV with haircut, Kelly tiers      |
| optionsr_data    | Adapter protocols for Massive, UW, IBKR; `TradeFilterSource`     |
| optionsr_bt      | Backtest engine, walk-forward, CPCV, ensemble enforcement        |
| optionsr_ml      | Optuna wrapper, HMM regime, SHAP diagnostics                     |
| optionsr_safety  | Kill switch, daily halt, position caps, shadow logger (real)     |
| optionsr_viz     | Plotting helpers (placeholder in Phase 0)                        |

## Infrastructure

Terraform modules live under `infra/modules/` and are wired together by
`infra/environments/<env>/`. Phase 0 ships:

- `vpc` — three-AZ VPC with public/private subnets
- `ecs_fargate_service` — reusable module instantiated per agent and service
- `rds_postgres` — single-AZ Postgres for dev, multi-AZ for prod
- `elasticache_redis` — Redis for queues and rate-limit caches
- `secrets` — AWS Secrets Manager wiring for API keys
- `observability` — CloudWatch log groups, Prometheus remote write, Grafana

State is held in S3 bucket `optionsr-tfstate-dev` with DynamoDB lock table
`optionsr-tflock-dev`, both created by `infra/bootstrap.sh`.

## Observability

- Metrics: each FastAPI app exposes Prometheus on `/metrics`. Prometheus
  scrapes per `observability/prometheus/prometheus.yml`. Grafana renders
  the dashboard defined in `observability/grafana_dashboards/`.
- Logs: structlog JSON to stdout; Promtail (dev) or Fluent Bit (prod)
  forwards to Loki configured by `observability/loki/loki-config.yaml`.
- Traces: OTel SDK initialized in each agent's `main.py`; OTLP exporter
  pointed at the collector in dev, AWS X-Ray in prod.

## Data flow at a glance

1. `regime` produces a daily regime label.
2. `hypothesis` and `signal_research` propose trades. Charts are the only
   trigger source. Unusual Whales and dark-pool data are pulled by
   `optionsr_data` adapters and used exclusively to filter or veto.
3. `risk` runs every proposed trade through the safety library before it
   reaches the broker. Any cap breach or kill-switch state aborts.
4. `execution` submits orders via IBKR; fills flow back to Postgres.
5. `monitor` watches PnL and infrastructure; can flip the kill switch.
