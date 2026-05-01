# OptionsR

Multi-agent autonomous options hedge fund platform. Aggressive compounding from $6,000 starting capital toward seven figures over 3-7 years, single principal (Charles Lyding), single broker (IBKR via `ib_async`).

## What this is

A monorepo containing seven FastAPI agent services, three visualization services, shared Python libraries, Terraform IaC for AWS ECS Fargate, and the supporting research, sleeve-config, and observability scaffolding to run the system.

OptionsR is built around three locked rules from the underlying research (see `PLAN.md` and `optionsr_logs/MASTER_LOG.md` for the canonical version):

1. **Charts generate trades. Unusual Whales filters them. Never reverse.** The 7 ThinkOrSwim indicators birth signals; UW kills bad ones. UW cannot birth a trade.
2. **Multi-lookback ensembles are mandatory.** No single-lookback signal goes live.
3. **Sizing is conservative by construction.** Eighth-Kelly for the first 100 trades, hard $300 per name, 25% per sleeve, 2% per day, 1% bankroll per IV-vega point. Full-Kelly is never used.

## Repo layout

```
agents/             7 FastAPI agent services (orchestrator, regime, hypothesis,
                    signal_research, risk, execution, monitor)
services/           3 viz services (visualization_spotgamma, scanner_optionsr, research_lab)
libs/               Shared Python libraries
  optionsr_core/    Config schemas, EV math, Kelly sizer, indicators
  optionsr_data/    Adapters for Massive, Unusual Whales, IBKR
  optionsr_bt/      Backtest engine, walk-forward, CPCV
  optionsr_ml/      Optuna, HMM regime, SHAP
  optionsr_safety/  Kill switch, daily halt, position caps, shadow logger
  optionsr_viz/     Chart components
infra/              Terraform modules + dev/staging/prod environments
configs/sleeves/    Per-sleeve YAML specs
experiments/        Hypothesis docs and the failure cemetery
observability/      Prometheus, Grafana, Loki configs
scripts/            Bootstrap and local-run scripts
docs/               Architecture, quickstart, schema specs
```

## Quickstart

```bash
# 1. Install uv (https://docs.astral.sh/uv/) and Python 3.12
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Bootstrap local dev
bash scripts/bootstrap_dev.sh

# 3. Run all 7 agents + 3 services + Postgres + Redis locally
bash scripts/run_local.sh

# 4. Hit any agent's health check
curl http://localhost:8001/health
```

See `docs/quickstart.md` for the full walkthrough.

## Status

Phase 0 (scaffolding). Production deployment is gated on:

- Backtest, walk-forward, and CPCV gates pass
- Multi-lookback ensemble agreement
- 6 EV gates implemented
- OpenTelemetry traces are replayable
- All 7 indicators reach >99% bar-by-bar parity vs ThinkOrSwim CSV exports

For v1, paper trading is intentionally skipped — safety derives from sizing, gates, kill switch, and circuit breakers, not from paper time. All post-v1 strategies require a 4-week paper-trade Sharpe>0.8 before going live.

## Documents

- `PLAN.md` — condensed master plan (canonical: `optionsr_logs/MASTER_LOG.md`)
- `CLAUDE.md` — agent working agreement and anti-compaction protocol
- `ISSUES.md` — open thread tracker
- `CONTRIBUTING.md` — branch policy, CI gates, review rules
- `docs/architecture.md` — system diagram
- `docs/sleeve_yaml_spec.md` — sleeve YAML schema
