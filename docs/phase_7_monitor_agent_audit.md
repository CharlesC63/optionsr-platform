# Phase 7 Monitor / Reconcile Agent — DoD Audit (M18)

**Date:** 2026-05-04
**Author:** M18 milestone
**Branch:** `feat/m18-monitor-agent-phase-7-closure`

## Summary

The Monitor / Reconcile Agent has been live since Wave 2 (much earlier
than the v3 plan's "○ Not started" label suggested — the same pattern as
M15 found for the Risk Agent). M18 audited every Phase 7 DoD line item
from Master Plan v2 §8 against the actual implementation and closed the
two real gaps:

1. **17:00 ET daily reconciliation trigger** — the Orchestrator was
   already publishing an `eod_reconcile` schedule_tick at 17:00 ET to
   the `monitor` agent (see `agents/orchestrator/src/orchestrator/schedule.py`,
   cadence `eod_reconcile` → `[\"monitor\"]`), but the Monitor Agent had
   no subscriber on `events.schedule`. The 17:00 ET daily report therefore
   never fired in production, only the 5-minute interval reconciliations.
   M18 adds the `events.schedule` subscriber and an explicit
   `_handle_schedule_tick` path that runs an `eod_reconcile` reconciliation
   tagged with the trace_id from the upstream tick. DST is handled
   automatically because the Orchestrator scheduler converts UTC →
   `America/New_York` on every minute via `zoneinfo`.

2. **§11.3 risk-kill criteria** — the four "old" risk-kill criteria from
   the Redesign Plan (live DD > 20 % → halve sizing; strategy-level
   DD > 30 % → mute sleeve; regime classifier accuracy < 70 % rolling
   60-day → retrain; 3 consecutive months live Sharpe < 0.3 → full sleeve
   review) were not present in any module. M18 adds
   `agents/monitor/src/monitor/risk_kills.py` with the `RiskKillEngine`
   facade plus four pure checker classes, wires it into `MonitorAgent`,
   and emits `decay_alert` (severity `terminal`) and `circuit_breaker_set`
   messages when any criterion fires.

Everything else (CUSUM, Page-Hinkley, SPRT with α=0.10/β=0.20, rolling
Sharpe 63d / 21d triggers, the three growth-fund kills, the cemetery
writer with 252-trading-day moratorium, the `> $1` divergence threshold
on reconciliation reports, the 0004 migration, persistent Redis state)
was already implemented and exercised at the 80 % CI gate.

## Path mismatch note

Master Plan §8 references `services/monitor/`. The actual implementation
lives at **`agents/monitor/`**. This is intentional and matches every
other agent (Regime, Signal Research, Execution, Risk, Orchestrator):
they live under `agents/` because they are agent processes (BaseAgent +
FastAPI app), not stateless microservices. See `docs/phase_6_risk_agent_audit.md`
for the same observation against Phase 6.

## Audit table — Phase 7 DoD vs implementation

| # | DoD line (Master Plan v2 §8 Phase 7) | Status | Evidence | Notes |
|---|---|---|---|---|
| 1 | CUSUM monitor — calibrated, writes to Redis, unit-tested with step-change scenario | ✓ Already done | `agents/monitor/src/monitor/decay.py:33-109` (`CUSUMState`, `cusum_update`); `agents/monitor/src/monitor/decay.py:359-410` (`DecayDetectorState.to_dict/from_dict` for Redis persistence); `agents/monitor/tests/test_decay.py:203` (`test_cusum_event_on_step_change`); `agents/monitor/tests/test_decay_pure_detectors.py` (pure-function detector tests) | Default `k=0.5`, `h=5.0` per §2.7. Welford online mean. Step-change test injects a regime shift and asserts the CUSUM alarm fires. State is serialised to dict and round-tripped through Redis via `monitor:decay:{signal_id}:` keys (managed by the agent loop in `agent.py`). |
| 2 | Page-Hinkley monitor — calibrated for gradual slope shift | ✓ Already done | `decay.py:117-190` (`PageHinkleyState`, `page_hinkley_update`); `decay.py:725-752` (`page_hinkley_detect` pure replay); `agents/monitor/tests/test_decay_pure_detectors.py` (gradual-drift tests) | Default `δ=0.1`, `λ=50.0`. Detects gradual decay as `cumsum - minimum > λ`. Per-sleeve overrides supported via `MonitorSettings.decay_per_sleeve_overrides` (`policies.py:164-198` `resolve_decay_thresholds`). |
| 3 | SPRT — H0/H1 with α=0.10, β=0.20 | ✓ Already done | `decay.py:198-282` (`SPRTState`, `sprt_update` with `alpha=0.10`, `beta=0.20` defaults and Wald boundaries `a = log((1-β)/α)`, `b = log(β/(1-α))`); `decay.py:755-809` (`sprt_detect` pure replay); `policies.py:81-92` (`sprt_alpha=0.10`, `sprt_beta=0.20` defaults pinned to the master plan values). | Two SPRT variants: the Bernoulli win/loss SPRT used by the live agent and a Gaussian-LLR SPRT (`sprt_detect`) for offline rolling-Sharpe / returns replay. Both honour α=0.10, β=0.20. Trade outcomes are admitted into the live SPRT only after 10 trades to avoid early-stopping noise (`agent.py:550`). |
| 4 | Rolling Sharpe triggers — 63-day < 0.3 → decay protocol; 21-day < 0 → SPRT | ✓ Already done | `decay.py:290-309` (`rolling_sharpe`); `decay.py:312-346` (`t_test_p_value` for the trailing 40-trade test); `decay.py:576-650` (`DecayDetector.update` fires `rolling_sharpe_63d` warning when `sharpe_63 < 0.3`, fires `rolling_sharpe_21d` critical when `sharpe_21 < 0` and recommends `pause_new_entries` plus SPRT); `policies.py:73-80` (`rolling_sharpe_63d_warn=0.3`, `rolling_sharpe_21d_warn=0.0` defaults). | All three decay-protocol levers (`monitor`, `pause_new_entries`, `notify_charles`) emit a `decay_alert.v1` message with the rolling Sharpe values and recommended action. Trailing 40-trade t-test fires at `p < 0.10`. |
| 5 | Velocity / concentration / capacity kill triggers — all three growth-fund kills implemented and tested | ✓ Already done | `kill_criteria.py:89-167` (`VelocityKillChecker`, default `min_annual_pct=30.0`, `required_quarters=2`); `kill_criteria.py:206-289` (`ConcentrationKillChecker`, default `max_pnl_share_pct=60.0`, `required_months=6`); `kill_criteria.py:369-486` (`CapacityKillChecker`, default `max_ratio=1.5`, `required_days=30`); `kill_criteria.py:494-526` (`KillCriteriaEngine` facade); `agents/monitor/tests/test_kill_criteria.py` (full coverage). | Thresholds match §11.3 verbatim. Capacity kill consumes `slippage_report` messages via `agent.py:412-456`; velocity / concentration require external quarterly / monthly P&L feeds (currently driven by the orchestrator on tick, ready for Phase 8 paper-trading data). |
| 6 | Signal cemetery writer — death cert to S3 with cause_of_death enum | ✓ Already done | `cemetery.py:33-120` (`CemeteryEntry`, `to_death_certificate` includes `cause_of_death = triggering_detector`); `cemetery.py:123-300` (`CemeteryWriter.retire_signal` writes to Redis with TTL = 365 calendar days ≥ 252 trading days, plus best-effort S3 PUT to `s3://optionsr-cemetery/{signal_id}/death_certificate.json`); `cemetery.py:303-316` (`_compute_moratorium_date`); `agents/monitor/tests/test_cemetery.py` (full coverage including moratorium violation guard). | The `cause_of_death` field is the `triggering_detector` string (`cusum`, `page_hinkley`, `sprt`, `velocity_kill`, `concentration_kill`, `capacity_kill`, `live_dd_kill`, `sleeve_dd_kill`, `regime_accuracy_kill`, `sleeve_sharpe_kill`). The 252-trading-day moratorium is enforced by `is_under_moratorium` and raises `MoratoriumViolation` on attempted re-deployment. |
| 7 | Daily reconciliation report — 17:00 ET; alerts on > $1 divergence | ✓ Closed (M18) | Engine: `reconciliation.py:136-340` (`ReconciliationEngine`, `divergence_threshold_usd=1.0` default per §2.7). Schedule: orchestrator side already published `eod_reconcile` at `daily_close_et_hour=17, et_minute=0` to `monitor` (`orchestrator/schedule.py:46-52`, `orchestrator/policies.py`), and uses `zoneinfo("America/New_York")` so DST is automatic. **Gap closed in M18:** `agent.py` now subscribes to `events.schedule` (`_subscribe_schedule`, `_handle_schedule_tick`) and runs an `eod_reconcile`-tagged reconciliation when a `cadence == "eod_reconcile"` tick arrives. Tests: `agents/monitor/tests/test_eod_reconcile_schedule.py`. | Divergence threshold `> $1` is enforced in `ReconciliationEngine.run`. Each divergence emits a `reconciliation_divergence` warning log line and is included in the `reconciliation_report.v1` payload `divergent_positions[]`. The 5-minute interval reconciliation continues to run in parallel (defence in depth) — the 17:00 ET tick produces the canonical daily snapshot. |

### §11.3 risk-kill criteria (also required by Phase 7 monitor scope)

| # | DoD line (Redesign Plan §11.3 + Master Plan §2.7) | Status | Evidence | Notes |
|---|---|---|---|---|
| 8 | Live DD > 20 %: pause, retrospective, halve sizing | ✓ Closed (M18) | `risk_kills.py:LiveDDChecker`; thresholds `dd_pct=20.0`, recommended action `halve_sizing` | Fires once per breach; idempotent on `(scope, breach_date)`. |
| 9 | Strategy-level DD > 30 %: mute sleeve, re-validate | ✓ Closed (M18) | `risk_kills.py:SleeveDDChecker`; `dd_pct=30.0`, `recommended_action="mute_sleeve"` | Per-sleeve check; emits a `terminal`-severity decay alert plus a `circuit_breaker_set` to orchestrator. |
| 10 | Regime classifier accuracy < 70 % rolling 60-day: retrain, hold sizing | ✓ Closed (M18) | `risk_kills.py:RegimeAccuracyChecker`; `min_accuracy_pct=70.0`, `window_days=60`, `recommended_action="retrain_regime_hold_sizing"` | Receives accuracy feed from the Regime Agent's daily classification report. |
| 11 | 3 consecutive months live Sharpe < 0.3: full sleeve review | ✓ Closed (M18) | `risk_kills.py:SleeveSharpeChecker`; `min_sharpe=0.3`, `consecutive_months=3`, `recommended_action="full_sleeve_review"` | Wired into the monthly P&L feed alongside concentration kill. |

## Phase 7 DoD coverage post-M18

| DoD line | Status |
|---|---|
| CUSUM step-change detector | ✓ |
| Page-Hinkley gradual drift detector | ✓ |
| SPRT α=0.10 β=0.20 | ✓ |
| Rolling Sharpe 63d / 21d triggers | ✓ |
| Velocity / concentration / capacity kills | ✓ |
| Signal cemetery + death certificate | ✓ |
| Daily 17:00 ET reconciliation | ✓ (M18) |
| > $1 divergence alert | ✓ |
| Live DD > 20 % halve-sizing kill | ✓ (M18) |
| Sleeve DD > 30 % mute kill | ✓ (M18) |
| Regime accuracy < 70 % retrain kill | ✓ (M18) |
| 3-month Sharpe < 0.3 sleeve review | ✓ (M18) |

## Gate 8 readiness

After this PR merges, **Gate 8 — "Monitor Agent decay detectors operational
+ kills configured + cemetery writer + reconciliation @ 17:00 ET"** is
unblocked from the *implementation* side. The actual ✓ stamp on Gate 8
happens when M19 (Phase 8 OTel replay test) can demonstrate end-to-end
trace_id propagation across a 17:00 ET reconciliation triggered by an
orchestrator-published `eod_reconcile` tick — the test harness is in
`agents/monitor/tests/test_eod_reconcile_schedule.py` and is wired into
the standard CI gate.

## Test count delta

| Suite | Before M18 | After M18 | Delta |
|---|---|---|---|
| `agents/monitor` (with `agents/orchestrator/tests/test_schedule.py`) | 262 | 304 | +42 |
| of which `test_eod_reconcile_schedule.py` (new) | 0 | 11 | +11 |
| of which `test_risk_kills.py` (new) | 0 | 31 | +31 |

New tests cover: `events.schedule` subscriber + `eod_reconcile` cadence
routing; each of the four §11.3 risk-kill checkers' threshold semantics
(idempotency, breach count, recommended action mapping); end-to-end
risk-kill → decay alert + circuit breaker pipeline.
