# OptionsR Master Plan (condensed)

Canonical version: `optionsr_logs/MASTER_LOG.md`. This file is a self-contained synthesis suitable for tab-completion, code review context, and onboarding. If the two disagree, `MASTER_LOG.md` wins.

## Project identity

- **Name:** OptionsR
- **Type:** Multi-agent autonomous options hedge fund
- **Operator:** Charles Lyding, single principal, bus factor 1
- **Capital:** $6,000 starting (revised from $10K)
- **Goal:** Aggressive compounding to seven figures over 3-7 years
- **Repo:** `CharlesC63/optionsr-platform` (private monorepo)

## Decision register (locked)

| # | Decision | Choice | Date |
|---|---|---|---|
| 1 | Starting capital | $6,000 | 2026-04-30 |
| 2 | Broker | IBKR via `ib_async` | 2026-04-30 |
| 3 | Data sources | Massive (research-only) + UW (research+live) + IBKR (live) | 2026-04-30 |
| 4 | Repo structure | Monorepo `optionsr-platform` | 2026-04-30 |
| 5 | IaC | Terraform | 2026-04-30 |
| 6 | Branching | Trunk-based + feature flags | 2026-04-30 |
| 7 | Concurrent sleeve research | All 12 sleeves researched in parallel, gated by 8 quality gates | 2026-04-30 |
| 8 | Aggressive-growth framing | Confirmed | 2026-04-30 |
| 9 | Cockpit | Recommends exact trades AND sole discretionary path | 2026-04-30 |
| 10 | ML scope | Optuna + HMM + SHAP + Phase-3 Thompson sizing. No price prediction, no RL, no AutoML | 2026-04-30 |
| 11 | Indicator inclusion | All 7 TOS indicators reimplemented, >99% bar-by-bar parity required | 2026-04-30 |

## Locked rules

1. Charts generate trades. UW filters them. Never reverse.
2. Six pre-trade EV gates must pass before any trade clears the cockpit submit.
3. EV haircut test (50% of estimated edge) must still be positive.
4. Two-sided self-quote check.
5. Multi-lookback ensembles mandatory. No single-lookback signal goes live.
6. Sizing tiers: Eighth -> Quarter -> Half -> Three-quarter Kelly. Full-Kelly never.
7. Hard caps: $300 per name, 25% per sleeve, 2% per day, 1% bankroll per IV-vega point.
8. Kill switch is non-negotiable: single Python entry point AND CLI.
9. Daily auto-halt at -2% P&L ($120 on $6K).
10. Live shadow mode: every recommendation also writes a "what would have happened" log.
11. v1 launch skips paper trading. All post-v1 strategies require 4-week paper Sharpe>0.8.
12. First week throttle: only 1 sleeve active at a time for the first 5 trading days post-cutover.

## The 7 TOS indicators

Source code and exact math in `charles_tos_indicators_source.md`. Summary:

1. **Quant Pivots** — volatility-adjusted % projections off the period open. H1/H2/L1/L2.
2. **Momentum Continuation** — BB extreme + MACD-histogram + volume confluence.
3. **Reversal Signals** — HOLB/LOHB swing detection at 21-bar extremes.
4. **Ready Aim Fire** — multi-stochastic state machine sequencer with TEMA-state ADX filter and Fisher transform.
5. **10x Bars** — DMI/ADX trend-state candle painter. Parity validation indicator.
6. **Hi/Lo Pro** — multi-threshold StochasticFull with 10 OB / 10 OS levels.
7. **Squeeze Ultra** — graduated TTM squeeze with three tightness levels + Ideal Squeeze composite.

Real workflow: 10x Bars sets regime -> Quant Pivots mark levels -> MC confirms breakout -> RAF sequences trigger -> Hi/Lo Pro confirms -> Reversal catches turns. Confluence trades, not single-signal trades.

## Architecture

### 7 agents (FastAPI)

- **Orchestrator** — GP/CIO, top-level coordinator
- **Regime** — macro and per-bar regime classification (HMM)
- **Hypothesis** — alpha research, hypothesis generation
- **Signal Research** — quant research, multi-lookback ensemble validation
- **Risk** — refusal authority, sizing, vega budget, sleeve cap
- **Execution** — IBKR via `ib_async`
- **Monitor / Reconcile** — operations, position management, fill reconciliation

State: Postgres + Redis.

### 3 visualization services (FastAPI)

- **visualization_spotgamma** — GEX surface, flow tape, walls, IV smile, term structure
- **scanner_optionsr** — OptionsUltra-pattern Cockpit at `/cockpit` (recommendation engine, NOT passive shell)
- **research_lab** — IC heatmap, sleeve heatmap, walk-forward strips, signal cemetery, EV curves, Kelly slider

53 visualizations cataloged across these services.

### 12 sleeves (priority order)

A (Trend Long), B3-Ensemble (capitulation), A2 (Trend Short), MR (mean reversion), 0DTE (SPX same-day), I39/I78 (intraday), B1 (dip-buy uptrend), D (premium collection), QB (quick bearish MR), B4 (bounce-fade), M (macro overlay).

## Cockpit spec

3-column layout at `scanner_optionsr` `/cockpit`:

- **Column 1** — Live Trade Recommendations Feed. Fully-specified cards with EV gates, one-click EXECUTE/SKIP.
- **Column 2** — Active Positions + Greeks Cockpit. Live P&L, per-position and aggregate Greeks, management alerts.
- **Column 3** — Discretionary Construction. Real-time EV grading. Submit blocked if gates fail. FORCE EXECUTE with mandatory override reason.

### Recommendation engine flow

```
Indicator stack on universe (7 TOS indicators)
  -> universe filtered to today's fires
  -> Regime Agent classifies regime
  -> Sleeve activation map
  -> For each candidate x active sleeve:
      - Multi-lookback ensemble agreement check
      - UW filter check (premium dominance, GEX, dark pool)
      - EV computation per option structure
      - EV haircut test (50% of estimated edge must still be positive)
      - Risk Agent: sizing, vega budget, sleeve cap, daily loss
  -> Survivors ranked by confidence x EV x regime fit
  -> Top N pushed to cockpit feed
```

## Phase 0 deliverables

- Repo created, branch `feat/phase-0-scaffold`
- Root meta-docs (this file, `CLAUDE.md`, `ISSUES.md`, `README.md`)
- Python lib skeletons in `libs/`
- 7 agent FastAPI hello-worlds
- 3 service FastAPI hello-worlds
- Terraform skeleton (modules + dev environment)
- CI workflows
- Pre-commit hooks
- Sleeve YAML schema and template
- First filed hypothesis (`001_ema_stack_dominance.md`)
- Observability scaffolding
- Kill switch + daily halt + position caps + shadow logger implemented for real
- 10x Bars implemented for real (parity validation indicator)

## Phases beyond 0

- **Phase 1** — Data ingestion: Massive, UW, IBKR adapters fully wired
- **Phase 2** — Indicator suite: remaining 6 indicators reach >99% TOS parity
- **Phase 3** — Sleeve research: all 12 sleeves through 8 quality gates
- **Phase 4** — Cockpit: 3-column UI live, recommendation engine end-to-end
- **Phase 5** — v1 launch: 1 sleeve live on $6K eighth-Kelly
- **Phase 6** — Sleeve rollout: post-v1 sleeves added with 4-week paper Sharpe>0.8 gate
- **Phase 7** — Sizing escalation: tier transitions as trade count and Sharpe milestones land

## Costs

~$55-75/mo AWS + ~$60/mo UW + ~$80-100/mo Massive (research only, can pause) = ~$140-235/mo operating.

## Build timeline

14-16 weeks to v1.
