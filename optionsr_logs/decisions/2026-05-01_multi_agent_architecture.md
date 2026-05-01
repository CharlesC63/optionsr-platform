# OptionsR Multi-Agent Architecture — Reference

Date: 2026-05-01
Status: Reference (synthesized from `OptionsR_Rebuild_Master_Plan_v2.md` §2-§3)
Owner: Charles Lyding

## TL;DR

Seven specialized agents map to the divisions of a quant prop shop. They communicate
asynchronously via Postgres (durable) + Redis (fast) — never direct RPC. Every decision
is auditable and replayable from logs. No agent can bypass its upstream counterpart.

```
                  ┌─────────────────────────────────┐
                  │     1. Orchestrator (GP/CIO)    │
                  │  capital · circuits · cadence   │
                  └─────────────────┬───────────────┘
                                    │
   ┌───────────┬──────────┬─────────┼──────────┬──────────┬──────────────┐
   ▼           ▼          ▼         ▼          ▼          ▼              ▼
┌──────┐ ┌──────────┐ ┌────────┐ ┌──────┐ ┌────────┐ ┌──────────────┐
│ 2.   │ │ 3.       │ │ 4.     │ │ 5.   │ │ 6.     │ │ 7. Monitor / │
│Regime│ │Hypothesis│ │ Signal │ │ Risk │ │Exec    │ │  Reconcile   │
│      │ │          │ │Research│ │      │ │ (IBKR) │ │   (COO)      │
└──────┘ └──────────┘ └────────┘ └──────┘ └────────┘ └──────────────┘
                                  │
                Shared State: Postgres (durable) + Redis (fast)
                Data Layer: Massive · ThetaData · Unusual Whales · IBKR
                                  ↑ read-only
                  Visualization: cockpit · scanner · research-lab
```

## The Seven Agents

### 1. Orchestrator — General Partner / CIO
- Allocates capital across sleeves quarterly.
- Approves sizing-tier upgrades (Quarter → Half → Three-quarter Kelly).
- Holds the master kill switch. Writes `circuit_breaker_state`.
- Schedules cadences: Regime at 16:20 ET, Signal Research at 09:25 ET, Execution continuous during RTH.
- Heartbeat watchdog: any agent missing its expected cadence by 2× → halt entries + page Charles.
- **Does not** generate signals, size trades, or execute.

### 2. Regime Agent — Macro / Strategy Desk
- Classifies market regime at daily close; updates intraday stress context every 1-min bar.
- Two services: Daily Classifier (HMM-3 on `[daily_log_return, rv_20d_log]` via `pomegranate`, monthly refit, filtered posterior only) + Execution Context.
- Output to Redis: `regime:current` with `{vol_level, term_structure, trajectory, trend, state_hmm, confidence, transitioned}`.
- ZNTH 7-state deterministic classifier shipped in parallel as Gate 4b benchmark + fallback.

### 3. Hypothesis Agent — Alpha Research Desk
- Generates and maintains hypothesis documents; owns the experiment backlog.
- Enforces UW filter-only rule (no UW endpoint as primary generator).
- Enforces multi-lookback mandate (every hypothesis lists its lookback set + ensemble method).
- Routes every hypothesis through the 8-gate validation protocol (IS/OOS/holdout, purged + embargoed CV, CPCV, DSR, PBO, walk-forward).
- Output: validated signal spec OR rejection with documented reason → `signal_library/`.

### 4. Signal Research Agent — Quant Research Desk
- Implements hypotheses as code; runs sweeps, ablations, walk-forwards.
- At each bar: evaluates the signal library against live data + regime state to produce candidates.
- Applies UW endpoints as filters (never primary generators).
- Output: ranked candidate list with expected EV, suggested expression, signal ID.

### 5. Risk Agent — Risk Desk
- Enforces the 6 pre-trade EV gates and book-level caps.
- **Has unilateral authority to refuse any trade.** No bypass — discretionary trades from the cockpit route through the same Risk Agent.
- Sizing tier ladder (current Lock 12 = Quarter-Kelly for first live deployment of A and B3):

| Tier | Kelly fraction | Eligibility |
|---|---|---|
| Research | 0.125× (Eighth) | Unvalidated / candidate |
| Validated | **0.25× (Quarter) — current** | Passed 8 gates + 100+ live trades |
| Proven | 0.50× (Half) — permanent ceiling | 250+ trades, Sharpe > 1.5 rolling 6mo |
| High-conviction | 0.75× | 500+ trades, Sharpe > 2.0, DD < 15% over 12mo |
| Full | Never authorized | EV variance makes full-Kelly suboptimal |

- Book-level caps: per-name 5%, per-sleeve 25%, per-day risk 2%, concurrent vega ≤ 1% bankroll per IV point.
- Regime scalar: `state_semantic` multiplier + ZNTH overlay (death-cross × 0.25 on directional; VIX ≥ 25 × 1.50 on premium-selling).
- No-trade ledger: every rejection logged with `gate_failed`, reviewed quarterly.
- 100% test coverage required.

### 6. Execution Agent — Trading Desk
- Routes orders via IBKR `ib_async`; owns combo (BAG) order discipline.
- Reports fills + slippage back to Risk and Monitor.
- Does not know why a trade exists — receives combo leg spec + limit price + direction.
- Defensive checklist: `qualifyContractsAsync()` per leg, `NonGuaranteed="1"` on every BAG, unique `clientId` per process, exponential backoff reconnect.
- Reads `context:current` at fill-acceptance time; rejects if `is_stressed_intraday` or TTL expired.
- Every state transition written to trade ledger. Slippage logged per fill.
- 100% test coverage required.

### 7. Monitor / Reconcile Agent — Operations Desk / COO
- Watches decay monitors: CUSUM (step change), Page-Hinkley (gradual), SPRT (α=0.10, β=0.20).
- Reconciles broker positions vs. internal state every 5 minutes. Any > $1 divergence → alert.
- Rolling triggers: 63-day Sharpe < 0.3 → decay protocol; 21-day Sharpe < 0 → SPRT short; 40-trade t-test p < 0.10 → flag.
- Signal cemetery: `s3://optionsr-cemetery/{signal_id}/` with 252-trading-day moratorium on re-deployment.
- Daily reconciliation report at 17:00 ET.
- Growth kill triggers: velocity (< 30% annualized 6mo for 2 quarters → retire sleeve), concentration (one sleeve > 60% PnL for 6+ months → diversify), capacity (slippage 50% over model 30+ days → sizing freeze).

## Shared State

| Store | Contents | Access |
|---|---|---|
| Postgres | trade ledger, signal library, hypothesis registry, regime history, agent audit logs, no-trade ledger, circuit breaker state | Durable, WAL |
| Redis | `regime:current` (TTL 26h), `context:current` (60s), `signals:candidates:{date}`, `circuit:status` (120s), rate-limit tokens, viz cache | Fast cache |

## Communication Pattern

- Agents write structured messages, never RPC each other.
- Every signal carries a `trace_id` propagated through all seven agents (OpenTelemetry).
- Each agent exposes `/metrics` (Prometheus) and `/health`.
- Heartbeats to Redis with TTL → Orchestrator detects flatlines.
- Decisions replayable from logs alone — no agent state needed.

## Deployment Posture

- Each agent: own Docker container (multi-stage build).
- Visualization backends: each its own container.
- Frontend: S3 + CloudFront static bundle.
- Distributed tracing: OpenTelemetry.
- Metrics: Prometheus scraping `/metrics` from every agent + viz backend.

## Where We Are Today (Phase 1.1)

What's built:
- 7 TOS indicators + B3-Ensemble + EMA Fib Stack indicators (`optionsr_core`).
- Sleeve A signal engine + decision engine + position sizer + EV gate + kill switch (`optionsr_backtest`).
- Universe builder + spec-target config (`optionsr_universe`).
- Walk-forward harness + runner — Lock 4 live-cutover gate (`optionsr_bt`).
- Sleeve A and Sleeve B3 YAML configs (Quarter-Kelly, $150/name).

What's next on the agent path:
- Phase 2: Wrap Sleeve A logic in a real Signal Research Agent service (containerized, Postgres + Redis, heartbeat).
- Phase 3: Risk Agent extracted from in-process EV gate to its own service.
- Phase 4: Execution Agent against IBKR paper, then live.
- Phase 5: Regime Agent (HMM + ZNTH) feeding everyone.
- Phase 6: Monitor/Reconcile Agent (CUSUM/Page-Hinkley/SPRT).
- Phase 7: Hypothesis Agent (LLM-generated hypotheses → 8-gate validation).
- Phase 8: Orchestrator binding it all together.

## Cross-Reference

Full specs:
- `OptionsR_Rebuild_Master_Plan_v2.md` §2 (full agent architecture + cadences)
- `OptionsR_Rebuild_Master_Plan_v2.md` §3 (deployment, observability, secrets)
- `OptionsR_RegimeAgent_Spec_v1.md` (Regime Agent detailed spec)
- `OptionsR_Sleeve_Research_Plan_v1.md` (sleeve catalog: A, A2, B1, B3, B4, MR, 0DTE, I39, I78, D, QB, M)
